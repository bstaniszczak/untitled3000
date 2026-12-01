/*
 * Untitled 3000 Markdown preview — the host API (window.U3K) and page behaviour.
 * Plain JS, no build step. Contract: docs/dev/markdown-preview.md.
 *
 * Host → page (WebView.RunScript):  U3K.setTheme(vars), U3K.setDocument(doc),
 *                                    U3K.scrollToLine(line), U3K.lineAtTop()
 * Page → host (window.wx.postMessage(JSON)):  ready, rendered, scroll, link, toggle_task, error
 *
 * The pure helpers at the top (line <-> offset interpolation, signatures, the resource URL
 * policy) are exported for a node test; everything touching the DOM runs only in a browser.
 */
(function (root) {
  "use strict";

  // ---------------------------------------------------------------- pure helpers

  // entries: [{line, end, top, height}] in document order (lines 0-based, end exclusive,
  // top/height in document pixels). Lines are non-decreasing; nested blocks follow their
  // parent (same or later line, same or lower top).

  /** Index of the last entry with entry.line <= line, or -1. */
  function lastAtOrBeforeLine(entries, line) {
    var lo = 0, hi = entries.length - 1, found = -1;
    while (lo <= hi) {
      var mid = (lo + hi) >> 1;
      if (entries[mid].line <= line) { found = mid; lo = mid + 1; } else { hi = mid - 1; }
    }
    return found;
  }

  /** Index of the last entry with entry.top <= y, or -1. */
  function lastAtOrAboveOffset(entries, y) {
    var lo = 0, hi = entries.length - 1, found = -1;
    while (lo <= hi) {
      var mid = (lo + hi) >> 1;
      if (entries[mid].top <= y) { found = mid; lo = mid + 1; } else { hi = mid - 1; }
    }
    return found;
  }

  /** Document y offset where (fractional) source `line` starts. */
  function offsetForLine(entries, line, lineCount, docHeight) {
    if (!entries.length || line <= 0) return 0;
    var i = lastAtOrBeforeLine(entries, line);
    if (i < 0) {
      var first = entries[0];
      return first.line > 0 ? Math.max(0, (line / first.line) * first.top) : 0;
    }
    var e = entries[i];
    if (line < e.end) {
      var span = Math.max(1, e.end - e.line);
      return e.top + ((line - e.line) / span) * e.height;
    }
    var bottom = e.top + e.height;
    var next = entries[i + 1];
    if (next) {
      var gapLines = next.line - e.end;
      var gapPx = Math.max(0, next.top - bottom);
      return gapLines > 0 ? bottom + ((line - e.end) / gapLines) * gapPx : bottom;
    }
    var restLines = Math.max(1, (lineCount || e.end) - e.end);
    var restPx = Math.max(0, (docHeight || bottom) - bottom);
    return bottom + Math.min(1, (line - e.end) / restLines) * restPx;
  }

  /** Fractional source line shown at document offset `y`. */
  function lineAtOffset(entries, y, lineCount, docHeight) {
    if (!entries.length) return 0;
    var i = lastAtOrAboveOffset(entries, y);
    if (i < 0) {
      var first = entries[0];
      return first.top > 0 ? (y / first.top) * first.line : first.line;
    }
    // Several entries can start at the same top (a list and its first item): the deepest
    // one (last in document order) wins, which lastAtOrAboveOffset already returns.
    var e = entries[i];
    var bottom = e.top + e.height;
    if (y < bottom && e.height > 0) {
      return e.line + ((y - e.top) / e.height) * Math.max(0, e.end - e.line);
    }
    var next = entries[i + 1];
    if (next) {
      var gapPx = next.top - bottom;
      return gapPx > 0 ? e.end + ((y - bottom) / gapPx) * Math.max(0, next.line - e.end) : e.end;
    }
    var restPx = (docHeight || bottom) - bottom;
    var restLines = Math.max(0, (lineCount || e.end) - e.end);
    return restPx > 0 ? e.end + Math.min(1, (y - bottom) / restPx) * restLines : e.end;
  }

  /** HTML without source-line attributes: equal signatures = same rendered block. */
  function stripLineAttrs(html) {
    return html.replace(/ data-line(?:-end)?="\d+"/g, "");
  }

  // ---------------------------------------------------------------- URL policy (pure)
  //
  // Rendered Markdown may carry raw HTML from someone else's repository. Nothing in it may
  // make the preview load from another machine: on Windows a file://host/… or \\host\…
  // resource is an SMB connection that hands over the user's credentials, without a click.
  // The host's Python filter is the first line; this policy runs on the parsed DOM (what
  // the engine will actually load: entities decoded, `<img/src=…>`, backslashes turned into
  // slashes by the URL parser) before anything is inserted. The CSP cannot tell file:///x
  // from file://host/x (scheme sources only), so this is where host-less is enforced.

  /** May a resource URL (`src`, `poster`…) load? Only `data:` and host-less `file:`. */
  function resourceAllowed(value, base) {
    var url;
    try { url = new URL(String(value).trim(), base); } catch (e) { return false; }
    if (url.protocol === "data:") return true;
    return url.protocol === "file:" && url.host === "";
  }

  /** A `srcset` value whose every candidate is allowed (one bad candidate drops it all). */
  function srcsetAllowed(value, base) {
    var parts = String(value).split(/,(?=\s|$)/);
    for (var i = 0; i < parts.length; i++) {
      var candidate = parts[i].trim().split(/\s+/)[0];
      if (candidate && !resourceAllowed(candidate, base)) return false;
    }
    return true;
  }

  /** `style` text without resource references: `url(…)`, `image-set(…)`, `@import`; a CSS
   * escape (`\75 rl(`) could spell them in disguise, so styles with backslashes go too. */
  function cleanStyle(style) {
    var s = String(style);
    if (s.indexOf("\\") >= 0) return "";
    return s.replace(/url\s*\([^)]*\)?/gi, "none")
      .replace(/(?:-webkit-)?image-set\s*\([^)]*\)?/gi, "none")
      .replace(/@import/gi, "");
  }

  // attributes that load something (any element); `href` / `xlink:href` load on SVG
  // `image`, `use`, `feImage`… and navigate on `a` / `area` (clicks go to the host instead)
  var RESOURCE_ATTRS = ["src", "poster", "background", "data", "lowsrc", "dynsrc", "action",
    "formaction", "ping", "codebase", "archive", "longdesc", "manifest", "icon"];
  var SRCSET_ATTRS = ["srcset", "imagesrcset"];
  var LINK_TAGS = { a: true, area: true };

  // elements that load, run or navigate by themselves (the host filter escapes most of them
  // already); SVG `set` / `animate` could rewrite an `href` after this check
  var DROP = "script, iframe, frame, frameset, object, embed, applet, base, meta, link, " +
    "style, form, portal, set, animate";

  /** Apply the policy to every element under `rootNode` (a template's content — inert,
   * nothing has loaded yet). */
  function sanitizeTree(rootNode, base) {
    var drop = rootNode.querySelectorAll(DROP);
    for (var d = 0; d < drop.length; d++) drop[d].remove();
    var els = rootNode.querySelectorAll("*");
    for (var i = 0; i < els.length; i++) sanitizeElement(els[i], base);
  }

  function block(el, name) {
    var v = el.getAttribute(name);
    el.removeAttribute(name);
    if (v !== null) el.setAttribute("data-u3k-blocked-" + name.replace(":", "-"), v);
  }

  function sanitizeElement(el, base) {
    var tag = el.localName.toLowerCase();
    var attrs = Array.prototype.slice.call(el.attributes);
    for (var i = 0; i < attrs.length; i++) {
      var name = attrs[i].name.toLowerCase();
      var value = attrs[i].value;
      if (name.slice(0, 2) === "on") { el.removeAttribute(attrs[i].name); continue; }
      if (name === "style") {
        var clean = cleanStyle(value);
        if (clean !== value) el.setAttribute("style", clean);
        continue;
      }
      if (SRCSET_ATTRS.indexOf(name) >= 0) {
        if (!srcsetAllowed(value, base)) block(el, attrs[i].name);
        continue;
      }
      var isHref = name === "href" || name === "xlink:href";
      if (isHref && LINK_TAGS[tag]) continue; // a link: a click goes to the host
      if (isHref || RESOURCE_ATTRS.indexOf(name) >= 0) {
        if (!resourceAllowed(value, base)) block(el, attrs[i].name);
        continue;
      }
      // SVG presentation attributes (fill, filter, mask, clip-path, marker-*…) may name
      // an external document with url(…); only in-page references (#id) stay
      if (/url\s*\(/i.test(value) && !/^\s*url\s*\(\s*['"]?#/i.test(value)) {
        block(el, attrs[i].name);
      }
    }
  }

  var pure = {
    offsetForLine: offsetForLine,
    lineAtOffset: lineAtOffset,
    stripLineAttrs: stripLineAttrs,
    resourceAllowed: resourceAllowed,
    srcsetAllowed: srcsetAllowed,
    cleanStyle: cleanStyle,
  };

  if (typeof module !== "undefined" && module.exports) module.exports = pure;
  if (typeof document === "undefined") return;

  // ---------------------------------------------------------------- page state

  var SCRIPT_URL = document.currentScript ? document.currentScript.src : location.href;
  var SHELL_DIR = new URL(".", SCRIPT_URL).href;
  var MERMAID_URL = new URL("vendor/mermaid/mermaid.min.js", SCRIPT_URL).href;
  var SCROLL_THROTTLE_MS = 50;
  var ECHO_GUARD_MS = 150;

  var content = document.getElementById("u3k-content");
  var baseEl = document.getElementById("u3k-base");
  var state = {
    key: null,
    lineCount: 1,
    entries: null, // cached geometry, null = dirty
    suppressScrollUntil: 0,
    lastPostAt: 0,
    postTimer: 0,
    dark: true,
  };

  function post(msg) {
    var text = JSON.stringify(msg);
    if (root.wx && typeof root.wx.postMessage === "function") root.wx.postMessage(text);
    else if (root.console) root.console.log("[u3k]", text);
  }

  function now() {
    return root.performance ? root.performance.now() : Date.now();
  }

  // ---------------------------------------------------------------- geometry

  function invalidate() {
    state.entries = null;
  }

  function entries() {
    if (state.entries) return state.entries;
    var list = [];
    var nodes = content.querySelectorAll("[data-line]");
    var scrollY = root.scrollY;
    var lastLine = -1;
    for (var i = 0; i < nodes.length; i++) {
      var el = nodes[i];
      var line = +el.getAttribute("data-line");
      if (line < lastLine) continue; // defensive: keep lines monotonic
      var rects = el.getClientRects();
      if (!rects.length) continue; // display:none (closed <details> …)
      var r = el.getBoundingClientRect();
      lastLine = line;
      list.push({
        line: line,
        end: +(el.getAttribute("data-line-end") || line + 1),
        top: r.top + scrollY,
        height: r.height,
      });
    }
    state.entries = list;
    return list;
  }

  function docHeight() {
    return document.documentElement.scrollHeight;
  }

  // ---------------------------------------------------------------- scroll sync

  function scrollToLine(line) {
    var y = offsetForLine(entries(), +line || 0, state.lineCount, docHeight());
    state.suppressScrollUntil = now() + ECHO_GUARD_MS;
    root.scrollTo(0, Math.round(y));
  }

  function lineAtTop() {
    return lineAtOffset(entries(), root.scrollY, state.lineCount, docHeight());
  }

  function postScroll() {
    state.postTimer = 0;
    state.lastPostAt = now();
    post({ type: "scroll", line: lineAtTop() });
  }

  function onScroll() {
    if (now() < state.suppressScrollUntil) return; // caused by scrollToLine / setDocument
    if (state.postTimer) return;
    var wait = Math.max(0, SCROLL_THROTTLE_MS - (now() - state.lastPostAt));
    state.postTimer = root.setTimeout(postScroll, wait);
  }

  // ---------------------------------------------------------------- theme

  function setTheme(vars) {
    vars = vars || {};
    var style = document.documentElement.style;
    for (var name in vars) {
      if (!Object.prototype.hasOwnProperty.call(vars, name) || name.slice(0, 2) !== "--") continue;
      var value = vars[name];
      if (value === null || value === undefined || value === "") style.removeProperty(name);
      else style.setProperty(name, String(value));
    }
    var dark = vars.dark === undefined ? state.dark : !!vars.dark;
    var changed = dark !== state.dark;
    state.dark = dark;
    document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
    invalidate();
    if (changed && mmd.api) {
      mmd.cache.clear();
      mmd.configured = false;
      var done = content.querySelectorAll("pre.mermaid[data-u3k-mermaid]");
      for (var i = 0; i < done.length; i++) resetMermaid(done[i]);
      renderMermaid();
    }
  }

  // ---------------------------------------------------------------- document

  function signatureOf(node) {
    return node.nodeType === 1 ? stripLineAttrs(node.outerHTML) : "#" + node.nodeValue;
  }

  function parseNodes(html) {
    var tpl = document.createElement("template");
    tpl.innerHTML = html; // inert: nothing loads before sanitizeTree has run
    sanitizeTree(tpl.content, baseEl.href || SHELL_DIR);
    var nodes = Array.prototype.slice.call(tpl.content.childNodes);
    for (var i = 0; i < nodes.length; i++) nodes[i]._u3kSig = signatureOf(nodes[i]);
    return nodes;
  }

  function copyLineAttrs(from, to) {
    if (from.nodeType !== 1) return;
    var src = [from].concat(Array.prototype.slice.call(from.querySelectorAll("[data-line]")));
    var dst = [to].concat(Array.prototype.slice.call(to.querySelectorAll("[data-line]")));
    for (var i = 0; i < src.length && i < dst.length; i++) {
      if (!src[i].hasAttribute("data-line")) continue;
      dst[i].setAttribute("data-line", src[i].getAttribute("data-line"));
      dst[i].setAttribute("data-line-end", src[i].getAttribute("data-line-end"));
    }
  }

  /** Replace only the top-level blocks that changed (keeps images, rendered diagrams). */
  function patchContent(newNodes) {
    var old = Array.prototype.slice.call(content.childNodes);
    var start = 0;
    while (start < old.length && start < newNodes.length &&
           old[start]._u3kSig === newNodes[start]._u3kSig) {
      copyLineAttrs(newNodes[start], old[start]);
      start++;
    }
    var oldEnd = old.length, newEnd = newNodes.length;
    while (oldEnd > start && newEnd > start &&
           old[oldEnd - 1]._u3kSig === newNodes[newEnd - 1]._u3kSig) {
      copyLineAttrs(newNodes[newEnd - 1], old[oldEnd - 1]);
      oldEnd--; newEnd--;
    }
    var anchor = oldEnd < old.length ? old[oldEnd] : null;
    for (var i = start; i < oldEnd; i++) content.removeChild(old[i]);
    for (var j = start; j < newEnd; j++) content.insertBefore(newNodes[j], anchor);
    return newEnd - start;
  }

  function setDocument(doc) {
    doc = doc || {};
    var html = doc.html || "";
    var key = doc.key !== undefined && doc.key !== null ? String(doc.key) : (doc.baseUrl || "");
    baseEl.setAttribute("href", doc.baseUrl || SHELL_DIR);
    document.title = doc.title || "Preview";
    state.lineCount = Math.max(1, +doc.lineCount || 1);
    var nodes = parseNodes(html);
    var same = key === state.key && state.key !== null;
    var changed;
    var y = root.scrollY;
    state.suppressScrollUntil = now() + ECHO_GUARD_MS;
    if (same) {
      changed = patchContent(nodes);
      if (root.scrollY !== y) root.scrollTo(0, y);
    } else {
      state.key = key;
      content.textContent = "";
      for (var i = 0; i < nodes.length; i++) content.appendChild(nodes[i]);
      changed = nodes.length;
      root.scrollTo(0, 0);
    }
    invalidate();
    if (doc.hasMermaid || content.querySelector("pre.mermaid")) renderMermaid();
    post({ type: "rendered", chars: content.textContent.length });
    return changed;
  }

  // ---------------------------------------------------------------- mermaid (lazy)

  var mmd = { api: null, loading: null, configured: false, cache: new Map(), seq: 0, busy: false, again: false };

  function loadMermaid() {
    if (mmd.loading) return mmd.loading;
    mmd.loading = new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      s.src = MERMAID_URL;
      s.onload = function () {
        mmd.api = root.mermaid || null;
        if (mmd.api) resolve(mmd.api);
        else reject(new Error("mermaid.min.js loaded but window.mermaid is missing"));
      };
      s.onerror = function () { reject(new Error("cannot load " + MERMAID_URL)); };
      document.head.appendChild(s);
    });
    return mmd.loading;
  }

  function configureMermaid(api) {
    if (mmd.configured) return;
    var css = getComputedStyle(document.documentElement);
    api.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      suppressErrorRendering: true,
      theme: state.dark ? "dark" : "default",
      fontFamily: css.getPropertyValue("--u3k-font-family").trim() || "sans-serif",
    });
    mmd.configured = true;
  }

  function resetMermaid(el) {
    if (el._u3kSrc === undefined) return;
    el.textContent = el._u3kSrc;
    el.removeAttribute("data-u3k-mermaid");
  }

  function renderMermaid() {
    if (mmd.busy) { mmd.again = true; return; }
    var pending = content.querySelectorAll("pre.mermaid:not([data-u3k-mermaid])");
    if (!pending.length) return;
    mmd.busy = true;
    loadMermaid().then(function (api) {
      configureMermaid(api);
      var list = Array.prototype.slice.call(content.querySelectorAll("pre.mermaid:not([data-u3k-mermaid])"));
      return list.reduce(function (chain, el) {
        return chain.then(function () { return renderOne(api, el); });
      }, Promise.resolve());
    }).catch(function (err) {
      post({ type: "error", kind: "mermaid", message: String(err && err.message || err) });
    }).then(function () {
      mmd.busy = false;
      invalidate();
      if (mmd.again) { mmd.again = false; renderMermaid(); }
    });
  }

  function renderOne(api, el) {
    if (!el.isConnected || el.hasAttribute("data-u3k-mermaid")) return Promise.resolve();
    var src = el._u3kSrc !== undefined ? el._u3kSrc : el.textContent;
    el._u3kSrc = src;
    var cached = mmd.cache.get(src);
    if (cached !== undefined) {
      el.innerHTML = cached;
      el.setAttribute("data-u3k-mermaid", "done");
      return Promise.resolve();
    }
    var id = "u3k-mermaid-" + (++mmd.seq);
    return api.render(id, src).then(function (out) {
      if (mmd.cache.size > 200) mmd.cache.delete(mmd.cache.keys().next().value);
      mmd.cache.set(src, out.svg);
      if (!el.isConnected) return;
      el.innerHTML = out.svg;
      el.setAttribute("data-u3k-mermaid", "done");
    }, function (err) {
      var leftover = document.getElementById("d" + id);
      if (leftover) leftover.remove();
      if (!el.isConnected) return;
      el.textContent = "";
      var msg = document.createElement("span");
      msg.className = "u3k-mermaid-error";
      msg.textContent = "Mermaid: " + String(err && err.message || err);
      el.appendChild(msg);
      el.appendChild(document.createTextNode(src));
      el.setAttribute("data-u3k-mermaid", "error");
    });
  }

  // ---------------------------------------------------------------- links, tasks

  function scrollToAnchor(fragment) {
    var id;
    try { id = decodeURIComponent(fragment); } catch (e) { id = fragment; }
    if (!id) { root.scrollTo(0, 0); return true; }
    var target = document.getElementById(id) || document.getElementsByName(id)[0];
    if (!target) return false;
    target.scrollIntoView({ block: "start" });
    return true;
  }

  function onClick(ev) {
    var t = ev.target;
    if (t && t.classList && t.classList.contains("task-list-item-checkbox")) {
      ev.preventDefault(); // the host edits the source and re-renders
      var li = t.closest("li[data-line]");
      if (li && !t.disabled) post({ type: "toggle_task", line: +li.getAttribute("data-line") });
      return;
    }
    // every link element — HTML a / area, SVG a with href or xlink:href — never navigates
    // the shell itself: the host decides (a map's area or an SVG link would otherwise slip
    // past an "a[href]"-only check)
    var a = t && t.closest ? t.closest("a, area") : null;
    if (!a) return;
    ev.preventDefault();
    var raw = linkHref(a);
    if (raw === null) return;
    if (raw.charAt(0) === "#") {
      if (!scrollToAnchor(raw.slice(1))) post({ type: "link", href: absolute(raw), raw: raw });
      return;
    }
    post({ type: "link", href: absolute(raw), raw: raw });
  }

  var XLINK = "http://www.w3.org/1999/xlink";

  function linkHref(el) {
    var v = el.getAttribute("href");
    if (v === null) v = el.getAttributeNS(XLINK, "href");
    if (v === null) v = el.getAttribute("xlink:href");
    return v;
  }

  function absolute(raw) {
    try { return new URL(raw, document.baseURI).href; } catch (e) { return ""; }
  }

  // ---------------------------------------------------------------- wiring

  root.U3K = {
    setTheme: setTheme,
    setDocument: setDocument,
    scrollToLine: scrollToLine,
    lineAtTop: lineAtTop,
    _pure: pure,
  };

  root.addEventListener("scroll", onScroll, { passive: true });
  root.addEventListener("resize", invalidate);
  document.addEventListener("click", onClick, true);
  document.addEventListener("auxclick", function (ev) {
    if (ev.target && ev.target.closest && ev.target.closest("a, area")) ev.preventDefault();
  }, true);
  document.addEventListener("toggle", invalidate, true); // <details>
  document.addEventListener("load", invalidate, true); // images (load does not bubble)
  if (root.ResizeObserver) new root.ResizeObserver(invalidate).observe(content);

  root.addEventListener("error", function (ev) {
    post({
      type: "error",
      kind: "script",
      message: String(ev.message || ev.error || "error"),
      source: ev.filename || "",
      line: ev.lineno || 0,
      column: ev.colno || 0,
    });
  });
  root.addEventListener("unhandledrejection", function (ev) {
    post({ type: "error", kind: "promise", message: String(ev.reason && ev.reason.message || ev.reason) });
  });
  document.addEventListener("securitypolicyviolation", function (ev) {
    post({
      type: "error",
      kind: "csp",
      message: "blocked " + (ev.blockedURI || "inline") + " by " + ev.effectiveDirective,
      directive: ev.effectiveDirective,
      blocked: ev.blockedURI || "",
      sample: ev.sample || "",
      source: ev.sourceFile || "",
      line: ev.lineNumber || 0,
    });
  });

  post({ type: "ready" });
})(typeof globalThis !== "undefined" ? globalThis : this);
