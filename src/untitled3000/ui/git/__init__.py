"""Git UI: repository hub (app level), per-window bridge, Changes pane, commands.

Built on the wx-free service ``untitled3000.services.git`` (``docs/dev/git.md``). Modules
are imported lazily (startup budget): the window creates a :class:`~.bridge.GitBridge`, which
imports the service only when a file or project is checked for a repository.
"""
