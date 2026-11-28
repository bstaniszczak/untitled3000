"""Debugger UI: gutter breakpoints, debug panes, launch configurations (docs/dev/debugger.md).

Light on purpose (imported at startup by the commands): the pane names only.
"""

# AUI pane names (stable: perspectives refer to them) → title
PANES: dict[str, str] = {
    "debug_variables": "Variables",
    "debug_watch": "Watch",
    "debug_stack": "Call Stack",
    "debug_breakpoints": "Breakpoints",
    "debug_console": "Debug Console",
}
