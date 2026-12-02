/*
 * Untitled 3000 — the Edit Preview page (docs/dev/lsp.md, "Edit preview").
 * Host → page: u3k.onMessage({type: "state", title, summary, files, checked, warning, stale,
 * canApply, canRefresh, busy}); page → host: u3k.post({type: toggle | expand | select | open |
 * apply | cancel | refresh, …}) — validated by core/edit_preview_session.py.
 * File text goes into the DOM only through textContent / text nodes, never innerHTML.
 * Row layout of the diff view (diff.css classes); word spans are UTF-16 offsets, which is
 * what JavaScript string indexes are.
 */
(function () {
  "use strict";

  var MAX_TEXT = 2000; // characters of one line put into the DOM
  var state = null;

  function $(id) {
    return document.getElementById(id);
  }

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function post(msg) {
    u3k.post(msg);
  }

  // -- code text with word spans -----------------------------------------------------------
  function codeEl(text, spans, notes) {
    var code = el("span", "code");
    var tx = el("span", "tx");
    var s = String(text == null ? "" : text);
    var cut = s.length > MAX_TEXT;
    if (cut) s = s.slice(0, MAX_TEXT);
    var pos = 0;
    var list = (spans || []).slice().sort(function (a, b) {
      return a[0] - b[0];
    });
    for (var i = 0; i < list.length; i++) {
      var a = Math.max(pos, Math.min(s.length, list[i][0] | 0));
      var b = Math.min(s.length, a + Math.max(0, list[i][1] | 0));
      if (b <= a) continue;
      if (a > pos) tx.appendChild(document.createTextNode(s.slice(pos, a)));
      tx.appendChild(el("span", "w", s.slice(a, b)));
      pos = b;
    }
    if (pos < s.length) tx.appendChild(document.createTextNode(s.slice(pos)));
    if (cut) tx.appendChild(el("span", "cut", "…"));
    (notes || []).forEach(function (n) {
      tx.appendChild(el("span", "note", n));
    });
    code.appendChild(tx);
    return code;
  }

  function lineEl(kind, oldNo, newNo, text, spans, notes, target) {
    var ln = el("div", "ln uni " + (kind === "+" ? "add" : kind === "-" ? "del" : "ctx"));
    ln.appendChild(el("span", "g go", oldNo == null ? "" : String(oldNo)));
    ln.appendChild(el("span", "g gn", newNo == null ? "" : String(newNo)));
    ln.appendChild(el("span", "gp"));
    ln.appendChild(el("span", "mk", kind === "+" ? "+" : kind === "-" ? "-" : " "));
    ln.appendChild(codeEl(text, spans, notes));
    if (target) {
      ln.title = "Double-click to open the file here";
      ln.addEventListener("dblclick", function () {
        post({ type: "open", key: target.key, side: target.side, line: target.line });
      });
    }
    return ln;
  }

  function gapEl(row) {
    var counts = row[6] || [];
    var o = counts[0] | 0;
    var n = counts[1] | 0;
    var text = o === n || !n ? o + (o === 1 ? " line" : " lines") : o + " old / " + n + " new lines";
    var g = el("div", "ln gap");
    g.appendChild(el("span", null, "⋯ " + text + " ⋯"));
    return g;
  }

  // -- one file ---------------------------------------------------------------------------
  function firstLines(f) {
    var box = el("div", "lines");
    var c = f.first;
    if (!c) {
      box.appendChild(el("div", "notice small", "No change in this file."));
      return box;
    }
    var notes = c.eolChanged ? ["line ending changed"] : c.noEol ? ["no newline"] : [];
    if (c.old) {
      box.appendChild(
        lineEl("-", c.old.line, null, c.old.text, c.old.spans, null, { key: f.key, side: "old", line: c.old.line })
      );
    }
    if (c.new) {
      box.appendChild(
        lineEl("+", null, c.new.line, c.new.text, c.new.spans, notes, {
          key: f.key,
          side: c.old ? "old" : "new",
          line: c.old ? c.old.line : c.new.line,
        })
      );
    }
    return box;
  }

  function wholeDiff(f) {
    var box = el("div", "lines");
    var d = f.diff;
    var rows = d.rows || [];
    var hunks = d.hunks || [];
    for (var i = 0; i < rows.length; i++) {
      var r = rows[i];
      if (r[0] === "gap") {
        box.appendChild(gapEl(r));
        continue;
      }
      var h = r[3];
      if (h != null && hunks[h] && hunks[h].first === i) {
        var hb = el("div", "blk hunk");
        hb.appendChild(el("span", "hh", hunks[h].header || ""));
        box.appendChild(hb);
      }
      var notes = [];
      if (r[4] & 2) notes.push("line ending changed");
      if (r[4] & 1) notes.push("no newline");
      var side = r[1] != null ? "old" : "new";
      box.appendChild(
        lineEl(r[0], r[1], r[2], r[5], r[7], notes, { key: f.key, side: side, line: r[1] != null ? r[1] : r[2] })
      );
    }
    return box;
  }

  function fileEl(f, checked, busy) {
    var sec = el("section", "file" + (checked ? "" : " off"));
    var head = el("div", "fhead");
    var box = el("input");
    box.type = "checkbox";
    box.checked = checked;
    box.disabled = !!busy;
    box.addEventListener("click", function (e) {
      e.stopPropagation();
    });
    box.addEventListener("change", function () {
      post({ type: "toggle", key: f.key, checked: box.checked });
    });
    head.appendChild(box);
    head.appendChild(el("span", "fpath", f.path));
    var open = !!f.diff;
    if (f.expandable) {
      var more = el("span", "fmore", (open ? "▾ " : "▸ ") + (open ? "collapse" : "+" + (f.count - 1) + " more"));
      head.appendChild(more);
      head.addEventListener("click", function () {
        post({ type: "expand", key: f.key, open: !open });
      });
    } else {
      head.appendChild(el("span", "muted", f.count === 1 ? "1 change" : f.count + " changes"));
      head.addEventListener("click", function () {
        box.click();
      });
    }
    sec.appendChild(head);
    sec.appendChild(open ? wholeDiff(f) : firstLines(f));
    return sec;
  }

  // -- the page ---------------------------------------------------------------------------
  function render(s) {
    state = s;
    $("title").textContent = s.title || "Language server edit";
    $("summary").textContent = s.summary || "";
    $("warn").textContent = s.warning || "";
    $("warn").hidden = !s.warning;
    $("notes").textContent = (s.notes || []).join("; ");
    $("notes").hidden = !(s.notes && s.notes.length);
    $("stale-text").textContent = s.stale || "";
    $("stale").hidden = !s.stale;
    $("refresh").hidden = !s.canRefresh;
    $("apply").disabled = !s.canApply;
    $("all").disabled = !!s.busy;
    $("none").disabled = !!s.busy;
    var list = $("list");
    var top = list.scrollTop;
    var checked = {};
    (s.checked || []).forEach(function (k) {
      checked[k] = true;
    });
    var frag = document.createDocumentFragment();
    (s.files || []).forEach(function (f) {
      frag.appendChild(fileEl(f, !!checked[f.key], s.busy));
    });
    list.textContent = "";
    list.appendChild(frag);
    list.scrollTop = top;
  }

  $("apply").addEventListener("click", function () {
    post({ type: "apply" });
  });
  $("cancel").addEventListener("click", function () {
    post({ type: "cancel" });
  });
  $("all").addEventListener("click", function () {
    post({ type: "select", all: true });
  });
  $("none").addEventListener("click", function () {
    post({ type: "select", all: false });
  });
  $("refresh").addEventListener("click", function () {
    post({ type: "refresh" });
  });

  document.addEventListener("keydown", function (e) {
    if (e.defaultPrevented || e.isComposing || e.ctrlKey || e.altKey || e.metaKey) return;
    if (e.key === "Escape") {
      e.preventDefault();
      post({ type: "cancel" });
    } else if (e.key === "Enter") {
      var t = e.target;
      if (t && t.tagName === "BUTTON") return; // Enter on a button presses it
      e.preventDefault();
      if (state && state.canApply) post({ type: "apply" });
    }
  });

  function clear() {
    state = null;
    $("title").textContent = "";
    $("summary").textContent = "";
    $("warn").hidden = true;
    $("notes").hidden = true;
    $("stale").hidden = true;
    $("apply").disabled = true;
    var list = $("list");
    list.textContent = "";
    list.appendChild(el("div", "notice", "No edit to preview."));
  }

  clear();
  u3k.onMessage(function (msg) {
    if (!msg) return;
    if (msg.type === "state") render(msg);
    else if (msg.type === "clear") clear();
  });
})();
