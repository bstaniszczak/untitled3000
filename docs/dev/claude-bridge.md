# Claude Code IDE bridge

The bridge is what Claude Code already looks for in an IDE: an MCP server on a local
WebSocket, announced by a lock file in `~/.claude/ide/`, exactly like the VS Code and
JetBrains integrations — not a generic MCP server of our own. User side:
[Claude Code](../user/claude-code.md). The seam with the terminal is `core/claude_target.py`
([extension points](extensions.md#the-terminal--claude-code-seam-coreclaude_targetpy)).

## Layers

```
services/claude_bridge/        wx-free (guard test), on the AsyncRuntime loop
  protocol.py                  every message shape — the ONE module to patch
  server.py                    Bridge (per workspace) → Endpoint (per environment) → connections
  placement.py                 where an endpoint listens / announces itself (loopback, WSL)
  lockfile.py                  ~/.claude/ide/<port>.lock: atomic write, removal, stale cleanup
ui/bridge/                     GUI thread
  subsystem.py                 install(frame): services, context keys, Claude menu, hooks
  commands.py                  claude.* commands (light: imported at startup)
  service.py                   ClaudeBridgeService: lifecycle, notifications, status, at_mention
  tools.py                     EditorTools: the tools answered from the editor
  diff.py                      openDiff: DiffController + DiffPage (Accept / Reject)
```

Only `ui/bridge/subsystem.py`, `commands.py` and the light top of `service.py` are imported
at startup; the server, `websockets` and the diff tab load with the first Claude Code
target (startup budget).

## Lifecycle

1. The terminal creates a `ClaudeTarget` (`make_target`) and adds it to the window's
   `TargetRegistry` (`frame.ext.get("claude_targets")` — provided by whichever subsystem is
   installed first; both check `ext.has` before `provide`).
2. `ClaudeBridgeService` listens (`on_change`). A new target without a bridge is *placed*
   (`Placer.place_now`): Windows / Linux / macOS — loopback and `~/.claude/ide`
   (`$CLAUDE_CONFIG_DIR/ide` when set), synchronously; WSL — `Placer.place` probes the
   distribution once (`$HOME`, `wslinfo --networking-mode`, the default gateway), then
   cached → synchronous for later targets of that distribution.
3. The project's `Bridge` is created on its first target (one per workspace, shared by its
   terminals), with a session token (`secrets.token_hex(16)`). `open_endpoint(placement,
   target)` returns the environment's endpoint, binding the listening socket **now** (port
   known synchronously) and serving + writing the lock file in the background.
4. The service completes the target: `registry.update(target.with_bridge(endpoint,
   lock_path))` — inside the terminal's `add` call when the placement was synchronous. The
   terminal spawns `claude` once `registry.get(id).bridge` is set, with
   `launch_spec(target, …)` / `bridge_env(target)` (`CLAUDE_CODE_SSE_PORT`,
   `ENABLE_IDE_INTEGRATION=true`; the token only in the lock file). Listeners should read
   `registry.get(id)` for the current target (the update happens inside `add`'s
   notification).
5. `registry.remove(id)` → `bridge.release(id)` closes endpoints nobody uses (connections,
   socket, lock file); the last endpoint gone → the bridge stops. Window close
   (`ext.on_close`) stops every bridge; lock files still tracked at interpreter exit are
   removed by an `atexit` hook; one left by a crash is removed by the next bridge starting
   in that directory (`lockfile.remove_stale`: only `ideName == "Untitled 3000"` whose
   `pid` is not running — `platform.pid_alive`).

**Endpoints** are keyed by environment (`windows`, `posix`, `wsl:<distro>`): each has its
own bind address, port, lock file, `PathMapper` and workspace folders (Linux paths for
WSL). A connection belongs to the endpoint it arrived on, which decides how its paths are
mapped. All endpoints of a bridge share the token. Bind addresses come from
`choose_transport` — never `0.0.0.0` / `::` (`_listen` refuses them too).

## The protocol (`protocol.py`)

Followed: coder/claudecode.nvim `PROTOCOL.md` and its `lua/claudecode/tools/*.lua` at
commit `c9fcdcd973571e6c53e5b44346da91dc4c954963` (2026-11-10) — `REFERENCE_COMMIT`;
checked against Claude Code `CHECKED_CLI_VERSION`.

- Handshake: WebSocket upgrade with `x-claude-code-ide-authorization: <token>` → HTTP 401
  otherwise (`Bridge._check_auth`, constant-time compare).
- JSON-RPC 2.0 text frames. Requests run as tasks (concurrently per connection);
  notifications are handled inline.
- MCP: `initialize` (echoes the client's `protocolVersion` when it is one of
  `MCP_VERSIONS`), `notifications/initialized`, `tools/list`, `tools/call`, `prompts/list`,
  `resources/list`, `ping`. Claude Code's own `ide_connected {pid}` is recorded.
- Tools (`TOOLS`): `openFile`, `openDiff` (blocking), `getCurrentSelection`,
  `getLatestSelection`, `getOpenEditors`, `getWorkspaceFolders`, `getDiagnostics`,
  `checkDocumentDirty`, `saveDocument`, `closeAllDiffTabs`; `close_tab` is callable but not
  listed (like claudecode.nvim). Not implemented: `executeCode` (Jupyter).
- Results: JSON as the text of one content item, except `openDiff` (`FILE_SAVED` + the
  final content, or `DIFF_REJECTED` + the tab name), `close_tab` (`TAB_CLOSED`),
  `closeAllDiffTabs` (`CLOSED_<n>_DIFF_TABS`). Errors: `ToolError` → JSON-RPC error
  (`-32000` tool error, `-32602` bad arguments, `-32601` unknown tool).
- Notifications to Claude Code: `selection_changed` (text, `filePath`, `fileUrl`,
  `selection.start/end` 0-based, `end` exclusive, `character` in UTF-16 units like VS
  Code, `isEmpty`), `at_mentioned` (`filePath`, 0-based `lineStart` / `lineEnd`, the last
  line included).

**When Claude Code changes the protocol:** patch `protocol.py` (shapes, tool schemas,
result texts), adjust `tests/services/claude_bridge/test_bridge_protocol.py`, bump
`REFERENCE_COMMIT` / `CHECKED_CLI_VERSION`, run `tests/manual/claude_e2e.py` against the
new CLI. The server and the editor side use the module's functions and constants only.

## Threads

The WebSocket side runs on the AsyncRuntime loop. A `tools/call` becomes a `ToolCall`
(validated arguments, the endpoint's mapper and target cwd, the client) posted with the
`Dispatcher` to the GUI thread, where `BridgeHost.call_tool(bridge, call, reply)`
(`ClaudeBridgeService` → `EditorTools`) answers by calling `reply` once, from any thread.
Non-blocking tools must answer within `TOOL_TIMEOUT` (30 s); `openDiff` has no limit — the
GUI never blocks, the loop awaits a future. Client changes / disconnects reach the GUI as
`clients_changed` / `client_gone`; `Bridge.broadcast(build)` builds a message per endpoint
on the GUI thread (path mapping) and sends it on the loop.

## The editor side

- **Paths**: `call.host_path(p)` (accepts `file://` URIs; relative = against the target's
  project root) and `call.target_path(p)`; `PathNotMappable` → a tool error.
- **Workspace**: tools act on the bridge's workspace — the one shown, or a parked one (read
  tools answer from its tabs; `openFile` / `openDiff` in a parked workspace are reported in
  the status bar).
- **openFile** shows the tab without taking the keyboard focus from the terminal
  (`focus=False, select=makeFrontmost`); `startLine`/`endLine` (1-based), `startText` /
  `endText` / `selectToEndOfLine`.
- **Selections**: polled every `SELECTION_POLL` (0.15 s) while a client of the shown
  workspace is connected; sent when the selection was stable for one tick.
- **Diagnostics** come from the project's `DiagnosticStore` (`frame.lsp.hub.project_of`);
  columns are converted to UTF-16 for files open in the editor.
- **openDiff** (`diff.py`): reads the old file off the GUI thread, opens a `DiffPage`
  (not an `EditorPage`, so never saved in the session) with a unified diff and Accept /
  Reject. Accept → `FILE_SAVED` + the content; Claude Code writes the file; after
  `VERIFY_AFTER` seconds the file is checked and, if it does not hold the accepted text,
  that text goes into the file's tab as one undoable unsaved change. Reject / closing the
  tab / `close_tab` → `DIFF_REJECTED`. The same `tab_name` again replaces the diff. A
  disconnected client's pending diffs close.
- **at_mention** (`frame.ext.get("claude_bridge").at_mention(target, path, line_start,
  line_end)` → `"sent" | "queued" | "no_bridge"`): queued until that target's `claude` has
  initialized (60 s), sent to its endpoint only.

## WSL

Pluggable through `ClaudeBridgeService.placer` (a `Placer`: `place_now(target)` /
`async place(target)` → `Placement(key, bind_host, connect_host, lock_dir, mapper,
reason, lock_extra)`). `DefaultPlacer` uses what the contract computes: the probe's
networking mode and gateway into `choose_transport("wsl", …)`, the distribution's `$HOME`
into `lock_dir`. Facts still to be verified against the real CLI (the WSL seam) plug in
there without touching the server: whether a Linux `claude` also reads the Windows user's
lock directory (the CLI contains a "WSL IDE lockfile path detection" and a
`runningInWindows` lock field), which host it connects to, and whether it drops a lock
whose `pid` it cannot see — `lock_extra` carries any extra lock-file fields.

## Testing

- `tests/fake_claude.py` — `FakeClaude`: a WebSocket client on its own loop speaking the
  protocol (`connect(port, token)`, `initialize()`, `call` / `call_async`,
  `next_notification`, `drain_notifications`); `ThreadDispatcher` for service tests.
- `tests/services/claude_bridge/` — protocol shapes, placement (incl. a real WSL probe,
  `wsl_integration`), the server with a scripted host: handshake, 401 without / with a
  wrong token, routing and path mapping, blocking calls, timeouts, disconnects,
  broadcasts, lock files (content, permissions, stale cleanup), a WSL endpoint (fake
  distribution).
- `tests/ui/test_claude_bridge_ui.py` — a real window: lifecycle from the registry, every
  tool, diff Accept / Reject / close / replace / disconnect, the not-written fallback,
  at-mentions, a WSL target with a fake distribution. GUI tests keep the wx loop running
  while a call waits: `fut = c.call_async(…)`; `pump(fut.done)`.
- Lock files never go to the real `~/.claude`: the `u3k` fixture sets `U3K_CLAUDE_HOME`
  (`placement.ENV_TEST_HOME`) to a temp dir.
- `tests/manual/claude_e2e.py` — the real `claude` in a pseudo console against the bridge;
  never types anything (it stops at any startup question Claude Code asks — answer it once
  yourself, then rerun).
