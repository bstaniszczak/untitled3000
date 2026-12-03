/*
 * Untitled 3000 — the Pinout page (docs/dev/micropython.md, "Pinout pane").
 * Host -> page: u3k.onMessage({type: "model", board, source, problem, setting, boards,
 * filters, file, rows, unmapped, counts}) — built by core/mpy_pinout.py.
 * Page -> host: u3k.post({type: "jump", use: <index into the analysis>}) and
 * u3k.post({type: "board", board: <id | "">}).
 * Everything from the model (board data, file text such as pin names) goes into the DOM
 * through textContent only, never innerHTML. Filtering is client-side (filter.js).
 */
(function () {
  "use strict";

  var SOURCES = {
    comment: "from the # board: comment of the file",
    setting: "from the micropython.board setting",
    device: "detected from the connected board",
    default: "default: nothing says which board - pick one or connect a board",
  };
  var CAP_LABELS = { adc: "ADC", touch: "Touch", dac: "DAC", pwm: "PWM-safe" };

  var model = null;
  var lastJson = "";
  var capsOn = {};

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

  function currentFilter() {
    var caps = [];
    for (var k in capsOn) if (capsOn[k]) caps.push(k);
    return {
      text: $("text").value,
      used: $("f-used").checked,
      free: $("f-free").checked,
      caps: caps,
    };
  }

  // -- header ------------------------------------------------------------------------------
  function renderHeader(m) {
    $("board-name").textContent = m.board.name;
    $("board-source").textContent = SOURCES[m.source] || m.source;
    var picker = $("picker");
    picker.textContent = "";
    var auto = el("option", null, "Detect from device / default");
    auto.value = "";
    picker.appendChild(auto);
    var known = false;
    m.boards.forEach(function (b) {
      var o = el("option", null, b.name);
      o.value = b.id;
      picker.appendChild(o);
      if (b.id === m.setting) known = true;
    });
    picker.value = known ? m.setting : "";
    var problem = $("problem");
    problem.textContent = m.problem || "";
    problem.hidden = !m.problem;
    var hint = $("hint");
    hint.textContent = m.file.hint || "";
    hint.hidden = !m.file.hint;
    renderCapButtons(m);
  }

  function renderCapButtons(m) {
    var box = $("caps");
    box.textContent = "";
    m.filters.forEach(function (k) {
      var b = el("button", "chip cap-toggle" + (capsOn[k] ? " on" : ""), CAP_LABELS[k] || k);
      b.type = "button";
      b.setAttribute("aria-pressed", capsOn[k] ? "true" : "false");
      if (k === "pwm") b.title = "An output-capable pin without an error note";
      b.addEventListener("click", function () {
        capsOn[k] = !capsOn[k];
        renderCapButtons(model);
        renderRows();
      });
      box.appendChild(b);
    });
  }

  // -- rows --------------------------------------------------------------------------------
  function badge(cls, text, title) {
    var b = el("span", "badge " + cls, text);
    if (title) b.title = title;
    return b;
  }

  function rowEl(r) {
    var row = el("div", "row" + (r.mark ? " mark-" + r.mark : "") + (r.used ? " used" : ""));
    row.setAttribute("role", "row");
    row.tabIndex = 0;
    var main = el("div", "main");
    var name = el("span", "gpio", "GPIO " + r.gpio);
    main.appendChild(name);
    r.names.forEach(function (n) {
      main.appendChild(badge("name", n, "Board name: Pin(" + JSON.stringify(n) + ")"));
    });
    r.caps.forEach(function (c) {
      main.appendChild(badge("cap cap-" + c.k, c.t));
    });
    r.notes.forEach(function (n) {
      main.appendChild(badge("note sev-" + n.sev, n.tag, n.text));
    });
    var uses = el("span", "uses");
    r.uses.forEach(function (u) {
      var label = u.role + " :" + u.line;
      var b = el("button", "chip use", label);
      b.type = "button";
      b.title = "Go to line " + u.line + " (" + u.pin + ")";
      b.addEventListener("click", function () {
        post({ type: "jump", use: u.i });
      });
      uses.appendChild(b);
    });
    main.appendChild(uses);
    row.appendChild(main);
    r.notes.forEach(function (n) {
      row.appendChild(el("div", "note-text sev-" + n.sev, n.tag + ": " + n.text)).title = n.text;
    });
    r.diags.forEach(function (d) {
      row.appendChild(el("div", "note-text diag sev-" + d.sev, "line " + d.line + ": " + d.message));
    });
    return row;
  }

  function renderRows() {
    if (!model) return;
    var rows = PinoutFilter.filterRows(model.rows, currentFilter());
    var box = $("rows");
    box.textContent = "";
    rows.forEach(function (r) {
      box.appendChild(rowEl(r));
    });
    if (!rows.length) box.appendChild(el("div", "empty muted", "No pin matches the filter."));
    var c = model.counts;
    var parts = [rows.length + " of " + c.total + " pins"];
    if (model.file.analysed) {
      parts.push(c.used + " used");
      if (c.errors) parts.push(c.errors + " with errors");
      if (c.warnings) parts.push(c.warnings + " with warnings");
    }
    $("summary").textContent = parts.join(" · ");
    var un = $("unmapped");
    un.textContent = "";
    un.hidden = !model.unmapped.length;
    if (model.unmapped.length) {
      un.appendChild(el("div", "muted", "Not a GPIO of this board:"));
      model.unmapped.forEach(function (u) {
        if (u.i == null) {
          un.appendChild(el("div", "note-text sev-" + u.sev, "line " + u.line + ": " + u.message));
          return;
        }
        var b = el("button", "chip use", u.pin + " " + u.role + " :" + u.line);
        b.type = "button";
        b.addEventListener("click", function () {
          post({ type: "jump", use: u.i });
        });
        un.appendChild(b);
      });
    }
  }

  function setModel(m) {
    var json = JSON.stringify(m);
    if (json === lastJson) return; // nothing changed: keep the focus where it is
    lastJson = json;
    model = m;
    renderHeader(m);
    renderRows();
  }

  function init() {
    $("text").addEventListener("input", renderRows);
    $("text").addEventListener("keydown", function (e) {
      if (e.key === "Escape" && this.value) {
        this.value = "";
        renderRows();
        e.preventDefault();
        e.stopPropagation();
      }
    });
    $("f-used").addEventListener("change", renderRows);
    $("f-free").addEventListener("change", renderRows);
    $("picker").addEventListener("change", function () {
      post({ type: "board", board: this.value });
    });
    u3k.onMessage(function (msg) {
      if (msg && msg.type === "model") setModel(msg);
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
