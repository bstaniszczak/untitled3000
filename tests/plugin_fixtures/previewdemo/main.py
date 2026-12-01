"""Preview providers demo (test fixture, Plugin API 1.2.0) — the stdlib and untitled3000.api
only.

* ``previewdemo.outline`` — ``*.demo`` files, ``placement="side"``, ``mode="toggle"``: the
  page ``web/index.html`` gets the text (``{"text": …}``) on every (debounced) change and
  answers each message with an ``echo``.
* ``previewdemo.panel`` — ``*.demob`` files, ``placement="bottom"``, ``mode="always"``,
  ``debounce_ms=50``.
* ``previewdemo.cad`` (API 1.3.0 content conditions) — ``*.py`` files that import
  ``democad`` near the top (``content``) and do not say ``nocad`` in their first line
  (``applies``).
* ``previewdemo.wave`` (API 1.3.0 preview-only tabs) — ``*.wave`` files open as its
  preview alone; the session reads the file itself and hears ``file_changed``.
* the tab toolbar ``previewdemo.bar`` on both: a label, a choice, a Run button (enabled while
  the context key ``previewdemo.ready`` is true) and a toggle.

What the sessions hear goes to :data:`CALLS` (the tests read it)."""

from __future__ import annotations

from typing import Any

from untitled3000 import api

CALLS: list[tuple[str, Any]] = []  # (provider.event, detail)
MESSAGES: list[Any] = []  # messages from the pages
RUNS: list[int] = []  # view ids the Run button ran for
FLAGS: dict[int, bool] = {}  # view id -> the toggle's state
CHOSEN: list[tuple[int, str]] = []  # (view id, connection)
SURFACES: dict[str, Any] = {}
BAR: dict[str, Any] = {}
PROVIDERS: dict[str, Any] = {}  # name -> the api.PreviewProvider handle (API 1.3.0)


class Session(api.PreviewSession):
    def __init__(self, name: str, view: api.View, surface: api.WebSurface) -> None:
        self.name = name
        self.surface = surface
        SURFACES[f"{name}:{view.id}"] = surface
        CALLS.append((f"{name}.factory", view.id))

        def got(msg: Any) -> None:
            MESSAGES.append(msg)
            surface.post({"kind": "echo", "data": msg})

        surface.on_message(got)
        surface.post({"kind": "text", "text": view.text()})

    def text_changed(self, view: api.View) -> None:
        CALLS.append((f"{self.name}.text_changed", len(view.text())))
        self.surface.post({"kind": "text", "text": view.text()})

    def saved(self, view: api.View) -> None:
        CALLS.append((f"{self.name}.saved", view.id))

    def caret_moved(self, view: api.View, pos: int) -> None:
        CALLS.append((f"{self.name}.caret_moved", pos))

    def shown(self) -> None:
        CALLS.append((f"{self.name}.shown", None))

    def hidden(self) -> None:
        CALLS.append((f"{self.name}.hidden", None))

    def layout_changed(self, state: api.PreviewLayoutState) -> None:
        CALLS.append((f"{self.name}.layout_changed", state))

    def file_changed(self, view: api.View) -> None:
        path = view.path
        CALLS.append((f"{self.name}.file_changed", path.read_text() if path else None))

    def dispose(self) -> None:
        CALLS.append((f"{self.name}.dispose", None))


def activate(ctx: api.PluginContext) -> None:
    PROVIDERS["outline"] = ctx.preview_provider(
        "outline",
        title="Outline",
        globs=["*.demo"],
        placement="side",
        mode="toggle",
        factory=lambda view, surface: Session("outline", view, surface),
    )
    PROVIDERS["panel"] = ctx.preview_provider(
        "panel",
        title="Panel",
        globs=["*.demob"],
        placement="bottom",
        mode="always",
        debounce_ms=50,
        factory=lambda view, surface: Session("panel", view, surface),
    )

    def not_opted_out(view: api.View) -> bool:
        first = view.substr(api.Region(0, min(view.length(), 200))).split("\n", 1)[0]
        return "nocad" not in first

    PROVIDERS["cad"] = ctx.preview_provider(
        "cad",
        title="Model",
        globs=["*.py"],
        content=r"^\s*(import|from)\s+democad\b",
        applies=not_opted_out,
        factory=lambda view, surface: Session("cad", view, surface),
    )

    def wave(view: api.View, surface: api.WebSurface) -> Session:
        session = Session("wave", view, surface)
        path = view.path
        CALLS.append(("wave.read", path.read_text() if path else None))
        return session

    PROVIDERS["wave"] = ctx.preview_provider(
        "wave", title="Waves", preview_only=["*.wave"], factory=wave
    )

    def connections(view: api.View) -> list[str]:
        return ["local", "staging", f"view-{view.id}"]

    def chosen(view: api.View, value: str) -> None:
        CHOSEN.append((view.id, value))

    bar = ctx.tab_toolbar(
        "bar",
        globs=["*.demo", "*.demob"],
        items=[
            api.ToolbarLabel("status", "idle"),
            api.ToolbarChoice("conn", choices=connections, on_change=chosen, tooltip="Connection"),
            api.ToolbarButton(
                "run",
                "Run",
                command="previewdemo.run",
                icon="web/run.svg",
                tooltip="Run",
                when="previewdemo.ready",
            ),
            api.ToolbarToggle(
                "flag",
                "Flag",
                command="previewdemo.toggle_flag",
                checked=lambda view: FLAGS.get(view.id, False),
            ),
        ],
    )
    BAR["bar"] = bar

    @ctx.command("previewdemo.run", title="Preview Demo: Run", kind="text")
    def run(c: api.CommandContext) -> None:
        """Count a run of the tab (the toolbar's Run button)."""
        assert c.view is not None
        RUNS.append(c.view.id)
        bar.set_value(c.view, "status", f"ran {RUNS.count(c.view.id)}")

    @ctx.command("previewdemo.toggle_flag", title="Preview Demo: Toggle Flag", kind="text")
    def toggle_flag(c: api.CommandContext) -> None:
        """Flip the tab's flag (the toolbar's toggle)."""
        assert c.view is not None
        FLAGS[c.view.id] = not FLAGS.get(c.view.id, False)
