"""A sample third-party plugin (test fixture) — uses only the stdlib and untitled3000.api."""

from __future__ import annotations

from untitled3000 import api

from . import helpers

EVENTS: list[tuple[str, str]] = []  # what the event handlers saw (read by the tests)
STOPPED: list[str] = []


def activate(ctx: api.PluginContext) -> None:
    @ctx.command("sample_tools.insert_greeting", kind="text")
    def insert_greeting(c: api.CommandContext, name: str = "world") -> None:
        assert c.view is not None
        greeting = ctx.settings.get_own("greeting", "?")
        # replace from the end of the text: earlier offsets stay valid
        for r in sorted(c.view.selections(), key=lambda r: r.begin, reverse=True):
            c.view.replace(r, helpers.greet(str(greeting), name))

    @ctx.command("sample_tools.count_words")
    def count_words(c: api.CommandContext) -> None:
        assert c.window is not None
        view = c.window.active_view()
        text = view.text() if view is not None else ""
        window = c.window

        def done(n: int) -> None:
            window.status_message(f"{n} words")
            ctx.log.info(f"counted {n} words")

        ctx.run_async(lambda: len(text.split()), on_done=done)

    # not in the manifest: registered at activation only
    @ctx.command("sample_tools.mark_todo", title="Sample: Mark TODO", kind="text")
    def mark_todo(c: api.CommandContext) -> None:
        """Highlight every TODO and annotate the first one."""
        assert c.view is not None
        text = c.view.text()
        regions = []
        start = text.find("TODO")
        while start >= 0:
            regions.append(api.Region(start, start + 4))
            start = text.find("TODO", start + 4)
        c.view.highlight("todo", regions, style="box")
        c.view.mark_lines("todo-lines", sorted({c.view.line_of(r.begin) for r in regions}))
        if regions:
            c.view.annotate("note", c.view.line_of(regions[0].begin), f"{len(regions)} TODOs")

    @ctx.command("sample_tools.fail", title="Sample: Fail")
    def fail(c: api.CommandContext) -> None:
        raise ValueError("this command always fails")

    def seen(ev: api.Event) -> None:
        EVENTS.append((ev.name, ev.path.name if ev.path else ""))

    ctx.events.on("file_saved", seen)
    ctx.events.on("file_opened", seen)
    ctx.events.on(
        "settings_changed", lambda ev: EVENTS.append((ev.name, ",".join(sorted(ev.keys))))
    )
    ctx.on_dispose(lambda: STOPPED.append("disposed"))


def deactivate() -> None:
    STOPPED.append("deactivate")
