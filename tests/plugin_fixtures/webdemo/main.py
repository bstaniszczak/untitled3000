"""Web views demo (test fixture, Plugin API 1.2.0) — the stdlib and untitled3000.api only.

The pane ``webdemo.demo`` (``web/index.html``) answers every message with an ``echo`` and
reports what its page found (module import, local JSON, wasm) in :data:`SEEN`. The command
``webdemo.ask`` opens ``web/dialog.html`` with data and shows the answer."""

from __future__ import annotations

from typing import Any

from untitled3000 import api

SEEN: list[Any] = []  # messages from the pages (the tests read them)
RESULTS: list[Any] = []  # dialog results
SURFACES: dict[str, Any] = {}


def activate(ctx: api.PluginContext) -> None:
    pane = ctx.web_pane("demo", title="Web Demo", entry="web/index.html", placement="bottom")
    SURFACES["pane"] = pane

    def got(msg: Any) -> None:
        SEEN.append(msg)
        if isinstance(msg, dict) and msg.get("kind") == "ping":
            pane.post({"kind": "echo", "text": msg.get("text")})

    pane.on_message(got)

    @ctx.command("webdemo.ask", title="Web Demo: Ask")
    def ask(c: api.CommandContext, question: str = "Name?") -> None:
        """Open the demo dialog; the answer goes to the status bar."""
        assert c.window is not None
        window = c.window
        dialog = window.web_dialog(
            "web/dialog.html", title="Web Demo", size=(420, 240), data={"question": question}
        )
        SURFACES["dialog"] = dialog
        dialog.on_message(SEEN.append)

        def answered(result: Any) -> None:
            RESULTS.append(result)
            window.status_message(f"Web Demo: {result!r}")

        dialog.then(answered)
