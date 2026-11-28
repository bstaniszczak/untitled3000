"""The Claude Code IDE bridge (wx-free): the MCP-over-WebSocket server Claude Code looks
for, its lock files and the protocol shapes (``docs/dev/claude-bridge.md``).

* :mod:`.protocol` — every message shape (JSON-RPC, MCP, tools, notifications): the one
  module to patch when Claude Code changes the protocol;
* :mod:`.server` — :class:`~.server.Bridge` (one per workspace, one endpoint per target
  environment, auth token, tool calls handed to the GUI thread);
* :mod:`.placement` — where an endpoint listens and announces itself (loopback / WSL);
* :mod:`.lockfile` — writing, removing and cleaning up ``~/.claude/ide/<port>.lock``.

The editor side (tools answered from the editor, diff tabs, notifications, status) lives in
``ui/bridge/``. Nothing here is imported before the first Claude Code terminal starts.
"""
