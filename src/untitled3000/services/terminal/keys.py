"""Which keys belong to the terminal and which stay editor shortcuts (no wx).

While a terminal has the focus it gets the keys a shell or a TUI needs — typing, Enter,
Escape (Claude Code: interrupt), arrows, Tab, Backspace, Ctrl+letters (Ctrl+C, Ctrl+D,
Ctrl+R, Ctrl+L …), Alt+letters (readline), Ctrl+arrows / Ctrl+Backspace — and every other
*bound* key stays a global shortcut (Ctrl+Shift+P, Ctrl+Tab, F-keys, Ctrl+`, Alt+1 …), like
the MicroPython REPL pane (``ui/micropython/model.repl_owns_key``).

On Windows the web view runs in its own process and the frame's key hook never sees its keys,
so the page itself forwards the editor's keys (:func:`editor_keys`, sent to the page); on
Linux / macOS the frame's hook asks :func:`terminal_owns_key` first.
"""

from __future__ import annotations

from collections.abc import Iterable

#: Named keys that belong to the terminal with any of Ctrl / Alt / Shift (editing keys).
EDIT_KEYS = frozenset(
    {
        "left",
        "right",
        "up",
        "down",
        "home",
        "end",
        "backspace",
        "delete",
        "enter",
        "space",
        "escape",
        "insert",
    }
)
#: Ctrl + these characters are control codes the terminal needs (Ctrl+[ = Esc, Ctrl+] …).
CTRL_PUNCT = frozenset({"[", "]", "\\", "/", "@", "^", "_"})


def split_key(key: str) -> tuple[frozenset[str], str]:
    """``"ctrl+shift+c"`` → ({"ctrl", "shift"}, "c"); handles the ``+`` key itself."""
    if key == "+":
        return frozenset(), "+"
    if key.endswith("++"):
        return frozenset(key[:-2].split("+")), "+"
    *mods, main = key.split("+")
    return frozenset(mods), main


def _fkey(main: str) -> bool:
    return len(main) > 1 and main[0] == "f" and main[1:].isdigit()


def terminal_owns_key(key: str) -> bool:
    """True when ``key`` (normalised, ``core.keymap`` spelling) goes to the terminal."""
    mods, main = split_key(key)
    if "super" in mods:
        return False
    if _fkey(main) or (main in ("pageup", "pagedown", "tab") and "ctrl" in mods):
        return False
    if mods <= {"shift"}:
        return True  # typing, Enter, Escape, arrows, Tab, Shift+Tab, Page Up / Down …
    if main in EDIT_KEYS:
        return True  # Ctrl+arrows, Alt+Backspace, Ctrl+Space …
    if "shift" in mods and "ctrl" in mods:
        return False  # Ctrl+Shift+P … (copy / paste are handled by the view itself)
    if mods == {"ctrl"}:
        return (len(main) == 1 and main.isalpha()) or main in CTRL_PUNCT
    if mods == {"alt"} or mods == {"alt", "shift"}:
        return len(main) == 1 and not main.isdigit()  # Meta+letter; Alt+1 … stay global
    return False  # Ctrl+Alt+… (AltGr characters never get here: they are text)


def editor_keys(bound_first_keys: Iterable[str], *, always: Iterable[str] = ()) -> list[str]:
    """The keys the terminal hands back to the editor: the first keys of the key bindings
    it does not own, plus ``always`` (setting ``terminal.editor_keys``)."""
    out = {k for k in bound_first_keys if not terminal_owns_key(k)}
    out.update(always)
    return sorted(out)
