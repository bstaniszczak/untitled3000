"""Keyboard hand-back: editor shortcuts pressed inside a web page.

A focused page gets typing, Tab, Enter, Escape, arrows and the text fields' own Ctrl+A / C /
V / X / Z / Y (``core.webview.page_owns_key``); every other key the editor binds —
Ctrl+Shift+P, the first key of a chord (Ctrl+K …), Ctrl+W, Ctrl+Tab, F-keys — is the
editor's, as in the terminal.

* **Windows**: WebView2 runs in its own process, the window's key hook never sees the page's
  keys. ``u3k.js`` gets the list (:func:`editor_keys_for`) and posts a ``key`` message for
  each; :func:`page_key` feeds it to the window's key resolver. After a chord's first key
  the page is told to *capture* (forward every key) until the chord is complete.
* **Linux / macOS**: the window's key hook (``MainFrame._on_char_hook``) sees the keys
  first and asks the web view's ``owns_key`` (set to ``page_owns_key``).

A page that wants one of these keys itself calls ``event.preventDefault()`` in its own
``keydown`` handler (Windows; the bridge then leaves the key alone).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from untitled3000.core.webview import editor_keys

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame


def editor_keys_for(app: Any) -> list[str]:
    """The keys a focused page hands back: first keys of the bindings it does not own."""
    return editor_keys(b.keys[0] for b in app.keymap.bindings() if b.keys)


def page_key(frame: MainFrame, key: str, capture: Callable[[bool], None]) -> None:
    """An editor shortcut pressed inside a page (the page forwarded it): run its command,
    or wait for the chord's next key (``capture(True)``: the page forwards every key)."""
    from untitled3000.core.keymap import format_keys

    if not key or not frame:
        return
    res = frame.resolver.feed(key, frame.context_keys())
    if res.kind == "pending":
        frame.set_status_message(
            f"{format_keys(res.sequence)} was pressed. Waiting for second key...", timeout=0
        )
        capture(True)
        return
    capture(False)
    if res.kind == "command" and res.binding is not None:
        b = res.binding
        frame.set_status_message("")
        cmd, args = b.command, dict(b.args)

        def run() -> None:
            if frame:
                frame.run_command(cmd, args, "key")

        frame.app.dispatcher.post(run)  # after the message handler unwinds (modal dialogs)
    elif res.kind == "cancelled":
        frame.set_status_message("")
