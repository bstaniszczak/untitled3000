"""The integrated terminal's processes (no wx): pseudo-terminals (ConPTY on Windows,
``openpty`` elsewhere — :mod:`.pty`), one process with its reader / writer threads and
batched output (:mod:`.session`), the key routing policy (:mod:`.keys`), the theme mapping
(:mod:`.theme`) and the "idle at its prompt" heuristic for typing into Claude Code
(:mod:`.prompt`). The profiles live in ``core/terminal_profiles.py``; the window side in
``ui/terminal/`` (docs/dev/terminal.md)."""
