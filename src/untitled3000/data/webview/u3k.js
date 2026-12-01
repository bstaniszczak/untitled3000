/*
 * Untitled 3000 — the bridge between a plugin's web page and the editor (Plugin API 1.2.0).
 * Plain JS, no build step. Contract: docs/dev/webviews.md, docs/dev/plugins.md.
 *
 * The editor serves this file as /__u3k/u3k.js, right after `window.__u3kBoot = {...};`
 * (data, state, theme, dialog, editorKeys, forwardKeys), and injects it as the first
 * script of every HTML page of the plugin — before the page's own scripts, so `window.u3k`
 * is there for classic scripts and ES modules alike.
 *
 * Page side:
 *   u3k.post(msg)              JSON-able value → the plugin's on_message handlers
 *   u3k.onMessage(fn)          fn(msg) for every surface.post(msg); returns an unsubscribe
 *                              function (messages that arrive before the first handler wait)
 *   u3k.state / u3k.setState(obj)   the saved state (panes: kept in the session)
 *   u3k.data                   dialogs: the `data` given to web_dialog (else null)
 *   u3k.close(result)          dialogs: close with a result (Escape → close(null))
 *   u3k.theme                  {name, dark, vars}; CSS variables --u3k-* are set on <html>,
 *                              <html data-theme="dark|light">
 *   u3k.onTheme(fn)            fn(theme) after the editor's theme changed
 *   u3k.postBlob(name, blob)   binary data (Blob / ArrayBuffer / typed array, up to 64 MiB)
 *                              → the plugin's on_blob handlers; a Promise, resolved once
 *                              every chunk is sent (API 1.3.0)
 * Editor side (RunScript): u3k._receive(msg), u3k._theme(theme), u3k._capture(on)
 * To the editor: window.wx.postMessage(JSON.stringify({u3k: 1, type, data | key}))
 *   types: ready, message, state, close, key, focus, error, blob
 *   blob: data {id, name, seq, count, size, chunk} — chunks of 1 MiB, base64, in order
 *   (core/webview.py BlobAssembler)
 */
(function (root) {
  "use strict";

  var boot = root.__u3kBoot || {};
  try {
    delete root.__u3kBoot;
  } catch (e) {
    root.__u3kBoot = undefined;
  }

  var listeners = [];
  var inbox = [];
  var themeListeners = [];
  var editorKeys = {};
  (boot.editorKeys || []).forEach(function (k) {
    editorKeys[k] = true;
  });
  var capture = false;
  var closed = false;
  var errors = 0;

  // -- blobs (API 1.3.0): limits as in core/webview.py ------------------------------------------
  var BLOB_CHUNK = 1024 * 1024;
  var MAX_BLOB = 64 * 1024 * 1024;
  var MAX_BLOB_NAME = 256;
  var blobIds = Math.floor(Math.random() * 1e9) * 1e3; // ids differ between pages of a surface

  function asBlob(data) {
    if (typeof Blob !== "undefined" && data instanceof Blob) return data;
    if (data instanceof ArrayBuffer || ArrayBuffer.isView(data)) return new Blob([data]);
    return null;
  }

  function base64Of(part) {
    if (typeof FileReader !== "undefined") {
      return new Promise(function (resolve, reject) {
        var reader = new FileReader();
        reader.onload = function () {
          var url = String(reader.result);
          resolve(url.slice(url.indexOf(",") + 1));
        };
        reader.onerror = function () {
          reject(reader.error || new Error("u3k.postBlob: the blob could not be read"));
        };
        reader.readAsDataURL(part);
      });
    }
    return part.arrayBuffer().then(function (buffer) {
      var bytes = new Uint8Array(buffer);
      var text = "";
      for (var i = 0; i < bytes.length; i += 0x8000) {
        text += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
      }
      return btoa(text);
    });
  }

  function send(type, fields) {
    var msg = { u3k: 1, type: type };
    for (var k in fields) if (Object.prototype.hasOwnProperty.call(fields, k)) msg[k] = fields[k];
    var text = JSON.stringify(msg);
    if (root.wx && typeof root.wx.postMessage === "function") root.wx.postMessage(text);
    else if (root.console) root.console.log("[u3k]", text);
  }

  function clone(value) {
    return value === undefined ? null : JSON.parse(JSON.stringify(value));
  }

  // -- theme ----------------------------------------------------------------------------------
  function applyTheme(theme) {
    var el = document.documentElement;
    var vars = (theme && theme.vars) || {};
    for (var name in vars) {
      if (Object.prototype.hasOwnProperty.call(vars, name)) el.style.setProperty(name, vars[name]);
    }
    var dark = !!(theme && theme.dark);
    el.setAttribute("data-theme", dark ? "dark" : "light");
    el.style.colorScheme = dark ? "dark" : "light";
  }

  // -- keys (Windows: the editor's shortcuts go back to it) -------------------------------------
  var NAMED = {
    Escape: "escape", Enter: "enter", NumpadEnter: "enter", Tab: "tab", Space: "space",
    Backspace: "backspace", Delete: "delete", Insert: "insert", Home: "home", End: "end",
    PageUp: "pageup", PageDown: "pagedown", ArrowUp: "up", ArrowDown: "down",
    ArrowLeft: "left", ArrowRight: "right", Backquote: "`", Minus: "-", Equal: "=",
    BracketLeft: "[", BracketRight: "]", Backslash: "\\", Semicolon: ";", Quote: "'",
    Comma: ",", Period: ".", Slash: "/", NumpadAdd: "+", NumpadSubtract: "-",
  };

  function keyName(e) {
    var code = e.code || "";
    var main = null;
    if (/^Key[A-Z]$/.test(code)) main = code.slice(3).toLowerCase();
    else if (/^Digit[0-9]$/.test(code)) main = code.slice(5);
    else if (/^F[0-9]{1,2}$/.test(code)) main = code.toLowerCase();
    else if (Object.prototype.hasOwnProperty.call(NAMED, code)) main = NAMED[code];
    if (main === null) return null; // a modifier or a key without a name
    if (e.getModifierState && e.getModifierState("AltGraph")) return null; // text (ą, @ …)
    var mods = [];
    if (e.ctrlKey) mods.push("ctrl");
    if (e.altKey) mods.push("alt");
    if (e.shiftKey) mods.push("shift");
    if (e.metaKey) mods.push("super");
    mods.push(main);
    return mods.join("+");
  }

  function onKeyDown(e) {
    if (e.defaultPrevented || e.isComposing) return;
    var k = keyName(e);
    if (!k) return;
    if (capture || (boot.forwardKeys && editorKeys[k])) {
      e.preventDefault();
      e.stopPropagation();
      send("key", { key: k });
      return;
    }
    if (boot.dialog && k === "escape") {
      e.preventDefault();
      u3k.close(null);
    }
  }

  // -- the API --------------------------------------------------------------------------------
  var u3k = {
    data: boot.data === undefined ? null : boot.data,
    state: boot.state === undefined ? null : boot.state,
    theme: boot.theme || { name: "", dark: true, vars: {} },
    isDialog: !!boot.dialog,

    post: function (msg) {
      send("message", { data: clone(msg) });
    },

    onMessage: function (fn) {
      if (typeof fn !== "function") throw new TypeError("u3k.onMessage needs a function");
      listeners.push(fn);
      if (listeners.length === 1 && inbox.length) {
        var waiting = inbox;
        inbox = [];
        waiting.forEach(deliver);
      }
      return function () {
        var i = listeners.indexOf(fn);
        if (i >= 0) listeners.splice(i, 1);
      };
    },

    setState: function (obj) {
      u3k.state = clone(obj);
      send("state", { data: u3k.state });
    },

    close: function (result) {
      if (closed) return;
      closed = true;
      send("close", { data: clone(result) });
    },

    postBlob: function (name, data) {
      if (typeof name !== "string" || !name || name.length > MAX_BLOB_NAME) {
        return Promise.reject(new TypeError("u3k.postBlob: name: a string of 1 to 256 characters"));
      }
      var blob = asBlob(data);
      if (!blob) {
        return Promise.reject(new TypeError("u3k.postBlob: a Blob, an ArrayBuffer or a typed array"));
      }
      if (blob.size > MAX_BLOB) {
        return Promise.reject(new RangeError("u3k.postBlob: larger than 64 MiB"));
      }
      var id = ++blobIds;
      var size = blob.size;
      var count = Math.max(1, Math.ceil(size / BLOB_CHUNK));
      var seq = 0;
      function next() {
        if (seq >= count) return Promise.resolve();
        var part = blob.slice(seq * BLOB_CHUNK, Math.min(size, (seq + 1) * BLOB_CHUNK));
        return base64Of(part).then(function (chunk) {
          var fields = { id: id, name: name, seq: seq, count: count, size: size, chunk: chunk };
          send("blob", { data: fields });
          seq += 1;
          return next();
        });
      }
      return next();
    },

    onTheme: function (fn) {
      if (typeof fn !== "function") throw new TypeError("u3k.onTheme needs a function");
      themeListeners.push(fn);
      return function () {
        var i = themeListeners.indexOf(fn);
        if (i >= 0) themeListeners.splice(i, 1);
      };
    },

    // -- called by the editor --
    _receive: function (msg) {
      if (!listeners.length) inbox.push(msg);
      else deliver(msg);
    },
    _theme: function (theme) {
      u3k.theme = theme;
      applyTheme(theme);
      themeListeners.slice().forEach(function (fn) {
        try {
          fn(theme);
        } catch (e) {
          report("theme handler: " + e);
        }
      });
    },
    _capture: function (on) {
      capture = !!on;
    },
  };

  function deliver(msg) {
    listeners.slice().forEach(function (fn) {
      try {
        fn(msg);
      } catch (e) {
        report("message handler: " + (e && e.stack ? e.stack : e));
      }
    });
  }

  function report(message, source, line) {
    if (errors++ >= 20) return; // a broken page must not flood the log
    send("error", { data: { message: String(message), source: source || "", line: line || 0 } });
  }

  Object.defineProperty(root, "u3k", { value: u3k, writable: false, configurable: false });
  applyTheme(u3k.theme);
  root.addEventListener("keydown", onKeyDown, false); // bubble phase: page handlers first
  root.addEventListener("error", function (e) {
    report(e.message, e.filename, e.lineno);
  });
  root.addEventListener("unhandledrejection", function (e) {
    report("unhandled rejection: " + (e.reason && e.reason.stack ? e.reason.stack : e.reason));
  });
  // a click on a web link opens a new window: the engine marks it as the user's (the
  // editor refuses navigation away and windows opened by script without a click)
  document.addEventListener(
    "click",
    function (e) {
      var a = e.target && e.target.closest ? e.target.closest("a[href]") : null;
      if (!a || e.defaultPrevented) return;
      var url;
      try { url = new URL(a.getAttribute("href"), document.baseURI); } catch (err) { return; }
      if (url.origin === location.origin) return;
      if (/^(https?|mailto):$/.test(url.protocol)) a.setAttribute("target", "_blank");
      else e.preventDefault();
    },
    true
  );
  root.addEventListener("focus", function () {
    send("focus", { data: true });
  });
  root.addEventListener("blur", function () {
    send("focus", { data: false });
  });
  document.addEventListener("securitypolicyviolation", function (e) {
    report("CSP: " + e.violatedDirective + " blocked " + e.blockedURI, e.sourceFile, e.lineNumber);
  });
  send("ready", {});
})(window);
