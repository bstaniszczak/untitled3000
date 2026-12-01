/*
 * The integrated terminal page: one xterm.js instance per terminal of the window (all
 * projects — a parked project's terminals keep running and keep their screen, only the
 * shown project's are visible). docs/dev/terminal.md.
 *
 * Host → page (RunScriptAsync):
 *   U3KT.configure({editorKeys, forwardKeys, quietMs, emptyText})
 *   U3KT.setTheme({theme, fontFamily, fontSize, cursorBlink, cursorStyle, scrollback, lineHeight})
 *   U3KT.create(id, {watch})        U3KT.dispose(id)        U3KT.show(id | null, focus)
 *   U3KT.write({id: [data, seq]})   U3KT.paste(id, text)    U3KT.clear(id)
 *   U3KT.focus(id)  U3KT.copy(id)   U3KT.selectAll(id)      U3KT.report(id)  U3KT.capture(on)
 *   U3KT.links(id, req, [{start, end, path, line, col}])   (answer to a "links" request)
 * Page → host (window.wx.postMessage(JSON)):
 *   ready, created {id, cols, rows}, data {id, d}, resize {id, cols, rows}, title {id, title},
 *   key {key}, copy {text}, paste {id[, text]}, menu {id, sel}, focus {id, on},
 *   screen {id, lines, solid, cursor, seen}, links {id, req, text}, open {path, line, col},
 *   error {message}
 *
 * Links: xterm.js asks for the links of a row when the mouse is over it; the page sends the
 * row's logical line (wrapped rows joined), the host answers with the existing files in it;
 * Ctrl+click (Cmd+click) opens one in the editor ("open").
 *
 * Keys: the terminal keeps what a shell / TUI needs; the editor's shortcuts it does not own
 * (``editorKeys``, computed by services/terminal/keys.py) go back to the host as "key"
 * messages (Windows: the web view's own process never shows them to the window's key hook).
 */
(function (root) {
  "use strict";

  var state = {
    terms: {},
    active: null,
    editorKeys: {},
    forwardKeys: true,
    capture: false,
    quietMs: 700,
    options: {
      fontFamily: 'Consolas, "Cascadia Mono", "DejaVu Sans Mono", monospace',
      fontSize: 14,
      cursorBlink: true,
      cursorStyle: "block",
      scrollback: 10000,
      lineHeight: 1.0,
      theme: {},
    },
  };

  function post(msg) {
    var text = JSON.stringify(msg);
    if (root.wx && typeof root.wx.postMessage === "function") root.wx.postMessage(text);
    else if (root.console) root.console.log("[u3kt]", text);
  }

  // -- keys ----------------------------------------------------------------------------------
  var NAMED = {
    Escape: "escape",
    Enter: "enter",
    NumpadEnter: "enter",
    Tab: "tab",
    Space: "space",
    Backspace: "backspace",
    Delete: "delete",
    Insert: "insert",
    Home: "home",
    End: "end",
    PageUp: "pageup",
    PageDown: "pagedown",
    ArrowUp: "up",
    ArrowDown: "down",
    ArrowLeft: "left",
    ArrowRight: "right",
    Backquote: "`",
    Minus: "-",
    Equal: "=",
    BracketLeft: "[",
    BracketRight: "]",
    Backslash: "\\",
    Semicolon: ";",
    Quote: "'",
    Comma: ",",
    Period: ".",
    Slash: "/",
    NumpadAdd: "+",
    NumpadSubtract: "-",
    NumpadMultiply: "*",
    NumpadDivide: "/",
    NumpadDecimal: ".",
    ContextMenu: "contextmenu",
    Pause: "pause",
    PrintScreen: "printscreen",
  };

  // keyCode → name, for events without a physical ``code`` (synthetic input)
  var BY_KEYCODE = {
    27: "escape",
    13: "enter",
    9: "tab",
    32: "space",
    8: "backspace",
    46: "delete",
    45: "insert",
    36: "home",
    35: "end",
    33: "pageup",
    34: "pagedown",
    38: "up",
    40: "down",
    37: "left",
    39: "right",
    192: "`",
    189: "-",
    187: "=",
    219: "[",
    221: "]",
    220: "\\",
    186: ";",
    222: "'",
    188: ",",
    190: ".",
    191: "/",
    93: "contextmenu",
  };

  function mainKey(e) {
    var code = e.code || "";
    if (/^Key[A-Z]$/.test(code)) return code.slice(3).toLowerCase();
    if (/^Digit[0-9]$/.test(code)) return code.slice(5);
    if (/^Numpad[0-9]$/.test(code)) return code.slice(6);
    if (/^F[0-9]{1,2}$/.test(code)) return code.toLowerCase();
    if (Object.prototype.hasOwnProperty.call(NAMED, code)) return NAMED[code];
    if (code) return null; // a modifier or a key we have no name for
    var kc = e.keyCode || 0;
    if (kc >= 65 && kc <= 90) return String.fromCharCode(kc).toLowerCase();
    if (kc >= 48 && kc <= 57) return String.fromCharCode(kc);
    if (kc >= 112 && kc <= 135) return "f" + (kc - 111);
    return Object.prototype.hasOwnProperty.call(BY_KEYCODE, kc) ? BY_KEYCODE[kc] : null;
  }

  /** The key in core/keymap spelling ("ctrl+shift+p"), or null (modifier, AltGr text). */
  function keyName(e) {
    var main = mainKey(e);
    if (main === null) return null;
    if (e.getModifierState && e.getModifierState("AltGraph")) return null; // text (ą, ę, @ …)
    var mods = [];
    if (e.ctrlKey) mods.push("ctrl");
    if (e.altKey) mods.push("alt");
    if (e.shiftKey) mods.push("shift");
    if (e.metaKey) mods.push("super");
    mods.push(main);
    return mods.join("+");
  }

  function onKey(id, e) {
    var t = state.terms[id];
    if (!t) return true;
    if (e.type !== "keydown") return !t.swallow;
    t.swallow = false;
    var k = keyName(e);
    if (!k) return true;
    var block = function () {
      e.preventDefault();
      e.stopPropagation();
      t.swallow = true;
      return false;
    };
    if (state.capture || (state.forwardKeys && state.editorKeys[k])) {
      post({ type: "key", key: k });
      return block();
    }
    if ((k === "ctrl+c" && t.term.hasSelection()) || k === "ctrl+shift+c" || k === "ctrl+insert") {
      copy(id);
      return block();
    }
    if (k === "ctrl+v" || k === "ctrl+shift+v" || k === "shift+insert") {
      post({ type: "paste", id: id });
      return block();
    }
    return true;
  }

  // -- terminals -----------------------------------------------------------------------------
  function container() {
    return document.getElementById("terms");
  }

  /** opts: watch (send screen reports), cols / rows (start at once at this size, for a
   * terminal that is not shown yet — else "created" follows its first show). */
  function create(id, opts) {
    opts = opts || {};
    if (state.terms[id]) {
      state.terms[id].watch = !!opts.watch;
      return;
    }
    var el = document.createElement("div");
    el.className = "u3k-term";
    el.hidden = true;
    container().appendChild(el);
    var term = new root.Terminal(
      Object.assign({}, state.options, { allowProposedApi: false, convertEol: false })
    );
    var fit = new root.FitAddon.FitAddon();
    term.loadAddon(fit);
    var t = {
      id: id,
      term: term,
      fit: fit,
      el: el,
      watch: !!opts.watch,
      seq: 0,
      timer: 0,
      swallow: false,
      created: false,
    };
    state.terms[id] = t;
    term.open(el);
    term.onData(function (d) {
      post({ type: "data", id: id, d: d });
    });
    term.onBinary(function (d) {
      post({ type: "data", id: id, d: d });
    });
    term.onResize(function (s) {
      post({ type: "resize", id: id, cols: s.cols, rows: s.rows });
    });
    term.onTitleChange(function (title) {
      post({ type: "title", id: id, title: title });
    });
    term.attachCustomKeyEventHandler(function (e) {
      return onKey(id, e);
    });
    // a paste the browser starts itself (middle click, a menu) goes through the host too:
    // xterm.js would write it unfiltered (only wrapped in ESC[200~ … ESC[201~)
    el.addEventListener(
      "paste",
      function (e) {
        e.preventDefault();
        e.stopPropagation();
        var text = e.clipboardData ? e.clipboardData.getData("text/plain") : "";
        if (text) post({ type: "paste", id: id, text: text });
      },
      true
    );
    if (term.textarea) {
      term.textarea.addEventListener("focus", function () {
        post({ type: "focus", id: id, on: true });
      });
      term.textarea.addEventListener("blur", function () {
        post({ type: "focus", id: id, on: false });
      });
    }
    el.addEventListener("contextmenu", function (e) {
      e.preventDefault();
      post({ type: "menu", id: id, sel: term.hasSelection() });
    });
    if (typeof term.registerLinkProvider === "function") {
      term.registerLinkProvider({
        provideLinks: function (y, callback) {
          provideLinks(t, y, callback);
        },
      });
    }
    if (opts.cols && opts.rows) {
      term.resize(opts.cols, opts.rows);
      announce(t);
    }
  }

  function announce(t) {
    if (t.created) return;
    t.created = true;
    post({ type: "created", id: t.id, cols: t.term.cols, rows: t.term.rows });
  }

  function fitNow(t) {
    if (!t || t.el.hidden) return;
    try {
      t.fit.fit();
    } catch (err) {
      post({ type: "error", message: "fit: " + err });
    }
  }

  function show(id, focus) {
    state.active = id;
    var empty = document.getElementById("empty");
    Object.keys(state.terms).forEach(function (k) {
      state.terms[k].el.hidden = k !== id;
    });
    empty.hidden = !!(id && state.terms[id]);
    var t = id ? state.terms[id] : null;
    if (!t) return;
    fitNow(t);
    t.term.refresh(0, t.term.rows - 1);
    announce(t);
    if (focus) t.term.focus();
  }

  function dispose(id) {
    var t = state.terms[id];
    if (!t) return;
    clearTimeout(t.timer);
    t.term.dispose();
    t.el.remove();
    delete state.terms[id];
    if (state.active === id) show(null, false);
  }

  function write(batch) {
    Object.keys(batch).forEach(function (id) {
      var t = state.terms[id];
      if (!t) return;
      var item = batch[id];
      var seq = item[1];
      t.term.write(item[0], function () {
        t.seq = Math.max(t.seq, seq);
        if (t.watch) scheduleReport(t);
      });
    });
  }

  // -- the screen report (Claude Code's idle heuristic, services/terminal/prompt.py) ---------
  function scheduleReport(t) {
    clearTimeout(t.timer);
    t.timer = setTimeout(function () {
      report(t.id);
    }, state.quietMs);
  }

  function greyish(cell) {
    if (cell.isDim()) return true;
    if (cell.isFgPalette()) {
      // bright black, the greys of the 6x6x6 cube and the middle of the grey ramp
      // (Claude Code draws its placeholder in 256-colour grey 246)
      var p = cell.getFgColor();
      return p === 8 || p === 59 || p === 102 || p === 145 || (p >= 239 && p <= 251);
    }
    if (cell.isFgRGB()) {
      var c = cell.getFgColor();
      var r = (c >> 16) & 255,
        g = (c >> 8) & 255,
        b = c & 255;
      var spread = Math.max(r, g, b) - Math.min(r, g, b);
      return spread < 24 && r >= 0x60 && r <= 0xb0;
    }
    return false;
  }

  function report(id) {
    var t = state.terms[id];
    if (!t) return;
    var buf = t.term.buffer.active;
    var cell = buf.getNullCell();
    var lines = [],
      solid = [];
    for (var y = 0; y < t.term.rows; y++) {
      var line = buf.getLine(buf.viewportY + y);
      var text = "",
        sol = "";
      if (line) {
        for (var x = 0; x < line.length; x++) {
          line.getCell(x, cell);
          if (cell.getWidth() === 0) continue;
          var ch = cell.getChars() || " ";
          text += ch;
          sol += greyish(cell) ? " ".repeat(ch.length) : ch;
        }
      }
      lines.push(text.replace(/\s+$/, ""));
      solid.push(sol.replace(/\s+$/, ""));
    }
    post({
      type: "screen",
      id: id,
      lines: lines,
      solid: solid,
      cursor: buf.cursorY,
      seen: t.seq,
    });
  }

  // -- file links (Ctrl+click; services/terminal/links.py finds them, the host checks them) --
  var links = { seq: 0, pending: {} };
  var LINK_TIMEOUT_MS = 3000;

  /** The logical line around buffer row ``y`` (1-based; wrapped rows joined): its text and,
   * per character, the cell it starts in ({x, y}, 1-based like xterm's link ranges). */
  function logicalLine(t, y) {
    var buf = t.term.buffer.active;
    var first = y - 1;
    while (first > 0) {
      var ln = buf.getLine(first);
      if (!ln || !ln.isWrapped) break;
      first--;
    }
    var cell = buf.getNullCell();
    var text = "",
      cells = [];
    for (var row = first; row < buf.length; row++) {
      var line = buf.getLine(row);
      if (!line || (row > first && !line.isWrapped)) break;
      for (var x = 0; x < line.length; x++) {
        line.getCell(x, cell);
        if (cell.getWidth() === 0) continue;
        var ch = cell.getChars() || " ";
        for (var k = 0; k < ch.length; k++) cells.push({ x: x + 1, y: row + 1 });
        text += ch;
      }
      if (text.length > 4096) break;
    }
    return { text: text.replace(/\s+$/, ""), cells: cells };
  }

  function provideLinks(t, y, callback) {
    var info = logicalLine(t, y);
    if (!/[\\/.]/.test(info.text)) {
      callback(undefined);
      return;
    }
    var req = ++links.seq;
    var timer = setTimeout(function () {
      if (links.pending[req]) {
        delete links.pending[req];
        callback(undefined);
      }
    }, LINK_TIMEOUT_MS);
    links.pending[req] = { t: t, y: y, info: info, callback: callback, timer: timer };
    post({ type: "links", id: t.id, req: req, text: info.text });
  }

  function answerLinks(id, req, items) {
    var p = links.pending[req];
    if (!p) return;
    delete links.pending[req];
    clearTimeout(p.timer);
    var cells = p.info.cells;
    var out = [];
    (items || []).forEach(function (it) {
      var a = cells[it.start],
        b = cells[Math.max(it.start, it.end - 1)];
      if (!a || !b) return;
      if (a.y !== p.y && b.y !== p.y && !(a.y < p.y && b.y > p.y)) return; // another row's
      out.push({
        range: { start: { x: a.x, y: a.y }, end: { x: b.x, y: b.y } },
        text: p.info.text.slice(it.start, it.end),
        decorations: { pointerCursor: true, underline: true },
        activate: function (e) {
          if (e && (e.ctrlKey || e.metaKey)) {
            post({ type: "open", path: it.path, line: it.line || 0, col: it.col || 0 });
          }
        },
      });
    });
    p.callback(out.length ? out : undefined);
  }

  function copy(id) {
    var t = state.terms[id];
    if (!t || !t.term.hasSelection()) return;
    post({ type: "copy", text: t.term.getSelection() });
    t.term.clearSelection();
  }

  // -- the API -------------------------------------------------------------------------------
  var api = {
    configure: function (o) {
      if (o.editorKeys) {
        state.editorKeys = {};
        o.editorKeys.forEach(function (k) {
          state.editorKeys[k] = true;
        });
      }
      if (typeof o.forwardKeys === "boolean") state.forwardKeys = o.forwardKeys;
      if (o.quietMs) state.quietMs = o.quietMs;
      if (typeof o.emptyText === "string") document.getElementById("empty").textContent = o.emptyText;
    },
    setTheme: function (o) {
      var opts = state.options;
      ["fontFamily", "fontSize", "cursorBlink", "cursorStyle", "scrollback", "lineHeight"].forEach(
        function (k) {
          if (o[k] !== undefined && o[k] !== null) opts[k] = o[k];
        }
      );
      if (o.theme) opts.theme = o.theme;
      var style = document.documentElement.style;
      if (opts.theme.background) {
        style.setProperty("--u3k-bg", opts.theme.background);
        document.body.style.background = opts.theme.background;
      }
      if (opts.theme.foreground) style.setProperty("--u3k-fg", opts.theme.foreground);
      Object.keys(state.terms).forEach(function (k) {
        var term = state.terms[k].term;
        term.options.theme = opts.theme;
        term.options.fontFamily = opts.fontFamily;
        term.options.fontSize = opts.fontSize;
        term.options.cursorBlink = opts.cursorBlink;
        term.options.cursorStyle = opts.cursorStyle;
        term.options.scrollback = opts.scrollback;
        term.options.lineHeight = opts.lineHeight;
      });
      fitNow(state.terms[state.active]);
    },
    create: create,
    dispose: dispose,
    show: show,
    write: write,
    paste: function (id, text) {
      var t = state.terms[id];
      if (t) t.term.paste(text);
    },
    clear: function (id) {
      var t = state.terms[id];
      if (t) t.term.clear();
    },
    focus: function (id) {
      var t = state.terms[id];
      if (t) t.term.focus();
    },
    copy: copy,
    selectAll: function (id) {
      var t = state.terms[id];
      if (t) t.term.selectAll();
    },
    report: report,
    links: answerLinks,
    capture: function (on) {
      state.capture = !!on;
    },
    fit: function () {
      fitNow(state.terms[state.active]);
    },
  };
  root.U3KT = api;

  var pending = 0;
  if (root.ResizeObserver) {
    new root.ResizeObserver(function () {
      clearTimeout(pending);
      pending = setTimeout(function () {
        fitNow(state.terms[state.active]);
      }, 30);
    }).observe(container());
  }
  root.addEventListener("error", function (e) {
    post({ type: "error", message: String(e.message || e) });
  });
  post({ type: "ready" });
})(window);
