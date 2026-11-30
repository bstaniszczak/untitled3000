"""A tiny modal editor (test fixture) — uses only the stdlib and untitled3000.api.

Normal mode: ``i`` insert, ``R`` replace (overtype), ``x`` deletes the character at the
caret; characters no key binding took are swallowed (and kept in :data:`TYPED`, like Vim's
``r`` / ``f`` waiting for a character). Insert / replace mode: typing goes in, ``Escape``
back to normal — one undo step per session. The mode is a per-view context key
(``modal.mode``) that gates the key bindings, shows in a status bar field and decides the
caret (block in normal mode)."""

from __future__ import annotations

from untitled3000 import api

LABELS = {"normal": "NORMAL", "insert": "-- INSERT --", "replace": "-- REPLACE --"}
TYPED: list[str] = []  # characters the normal mode took (the tests read them)


def activate(ctx: api.PluginContext) -> None:
    modes: dict[int, str] = {}
    groups: dict[int, api.Disposable] = {}
    field = ctx.status_field("mode", width=120, order=5)
    ctx.set_context("modal.on", True)

    def set_mode(view: api.View, mode: str) -> None:
        modes[view.id] = mode
        ctx.set_context("modal.mode", mode, view=view)
        view.set_caret("line" if mode == "insert" else "block", overtype=mode == "replace")
        if mode == "normal":
            group = groups.pop(view.id, None)
            if group is not None:
                group.dispose()
        elif view.id not in groups:
            groups[view.id] = view.begin_undo_group()
        field.set(LABELS[mode])

    def mode_of(view: api.View) -> str:
        if view.id not in modes:
            set_mode(view, "normal")
        return modes[view.id]

    @ctx.command("modal.feed")
    def feed(c: api.CommandContext, key: str) -> None:
        view = c.view
        assert view is not None
        mode = mode_of(view)
        if key == "escape":
            set_mode(view, "normal")
        elif mode == "normal" and key == "i":
            set_mode(view, "insert")
        elif mode == "normal" and key == "R":
            set_mode(view, "replace")
        elif mode == "normal" and key == "x":
            caret = view.selections()[0].b
            if caret < view.length():
                view.replace(api.Region(caret, caret + 1), "")

    def typed(inp: api.TextInput) -> bool:
        TYPED.append(inp.text)
        return True  # normal mode: nothing typed goes into the text

    ctx.on_text_input(typed, when="modal.on && modal.mode == 'normal'")

    def shown(e: api.Event) -> None:
        if e.view is not None:
            field.set(LABELS[mode_of(e.view)])

    ctx.events.on("file_opened", shown)
    ctx.events.on("view_activated", shown)
    window = ctx.window
    for view in window.views() if window is not None else []:
        mode_of(view)
