"""Context keys available in ``when`` clauses (keymap entries and commands).

This dict is the documentation source (tools/gen_docs.py) and a test checks that
``MainFrame.context_keys()`` provides exactly these keys.
"""

from __future__ import annotations

CONTEXT_KEYS: dict[str, str] = {
    "editor_focus": "true when the keyboard focus is in an editor",
    "has_open_views": "true when at least one tab is open",
    "syntax": "syntax id of the active tab, e.g. `syntax == 'python'` (absent without a tab)",
    "has_selection": "true when any selection in the active tab is non-empty",
    "has_multiple_selections": "true when the active tab has more than one selection/caret",
    "palette_visible": "true while the command palette / quick panel is open",
    "find_panel_visible": "true while the find panel is shown",
    "find_panel_focus": "true when the focus is in the find panel",
    "sidebar_focus": "true when the focus is in the side bar file tree",
    "sidebar_visible": "true when a project is open and the side bar is shown",
    "has_project": "true when a folder/project is open",
    "docs_active": "true when the active tab is the documentation viewer (Help → Documentation)",
    "completion_visible": "true while the completion list (language server) is shown",
    # debugger
    "debug_active": "true while a debug session is starting or running (paused or not)",
    "debug_stopped": "true while the debugged program is paused (breakpoint, step, pause)",
    "debug_running": "true while the debugged program runs (not paused)",
    # micropython
    "repl_focus": "true when the focus is in the MicroPython REPL pane (it keeps typing, "
    "arrows, Tab, Ctrl+C / Ctrl+D / Ctrl+E …; other shortcuts stay global)",
    "micropython_connected": "true while this window is connected to a MicroPython board",
}
