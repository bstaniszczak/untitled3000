# WSL networking and the Claude Code IDE bridge

A WSL project's `claude` runs **inside the distribution**; the IDE bridge (an MCP server on a
WebSocket) runs in the **Windows** editor process. This page collects what decides whether
the two can talk, what the code detects, and what Claude Code itself does — verified
against Claude Code **2.1.332** (`core/claude_target.VERIFIED_CLAUDE_VERSION`). Re-check
the Claude Code facts when that version changes (how: [last section](#how-the-facts-were-checked)).

Modules: `core/wsl_env.py` (pure parsing, `WslNetwork`), `services/wsl_env.py` (detection
on the async loop, `WslEnvironment`, shared `ENVIRONMENT`), `core/claude_target.py` (the
terminal ↔ bridge contract: `choose_transport`, `bridge_env`, lock files, `PathMapper`).

## Networking modes

| mode (`wslinfo --networking-mode`) | `claude` reaches the bridge at | bridge binds | notes |
|---|---|---|---|
| `nat` (WSL's default) | the Windows host address = the VM's default gateway (e.g. `172.29.128.1`) | that address only (never `0.0.0.0`) | **Windows firewall rule needed** (below) |
| `mirrored` | `127.0.0.1` (shared by Windows and the VM) | `127.0.0.1` | no firewall rule; Windows 11 22H2+ |
| `none` | — | — | the distribution has no network: no bridge |
| `virtioproxy` / unknown | treated like NAT (the gateway) | the gateway | not measured |

Measured on Windows 11 26200 / WSL 3.0.1, `Ubuntu-22.04` in NAT mode:

- `ip route show default` → `default via 172.29.128.1 dev eth0 proto kernel onlink`; the
  Windows adapter `vEthernet (WSL (Hyper-V firewall))` has `172.29.128.1/20` — they agree.
  The address changes when the VM restarts (`wsl --shutdown`); `WslEnvironment.forget()`.
- **`127.0.0.1` does not cross WSL → Windows in NAT mode**: `localhostForwarding` forwards
  Windows → WSL only. A Windows listener on 127.0.0.1 (or `0.0.0.0`) is *refused* from
  inside the distribution (1–2 ms).
- **The Windows host address is filtered by Windows Defender Firewall** (the inbound rules
  of the *Windows* side apply; the Hyper-V firewall's own default is inbound-block /
  outbound-allow for the VM): a program with an inbound allow rule (Steam, port 27036) was
  reachable in 3 ms; Python without a rule (port 8080, listening on `0.0.0.0`) got no
  answer — the connect timed out after 3 s; the RPC endpoint mapper (135) and an X server
  (6000) the same.
- Windows' firewall has `NotifyOnListen` on: the **first `listen()` of a program on a
  non-loopback address shows the "Windows Defender Firewall has blocked some features of
  this app" prompt**. Binding alone (no listen) does not — `services.wsl_env.is_local_address`
  relies on that.

## Detection (`services/wsl_env.py`)

`await ENVIRONMENT.detect(distro, boot=False) -> WslNetwork` — one `wsl.exe -d <distro> --cd /
--exec sh -c DETECT_SCRIPT` (~0.3–0.5 s), cached per distribution for the run (failures are
not cached; concurrent callers share one call). Never on the GUI thread.

- A stopped distribution is **not** booted (`wsl.exe -l --running -q` first): the result is
  `error="the distribution is not running"`. `boot=True` (the user is about to start a
  terminal there anyway) skips the check.
- `home` — `$HOME` of the default user (the user `wsl.exe` starts the terminal as), for
  `lock_dir(target, linux_home=…)`.
- `mode` — `wslinfo --networking-mode` (`mode_source="wslinfo"`); without it (older WSL)
  `networkingMode` from `[wsl2]` in `%USERPROFILE%\.wslconfig` (`"wslconfig"`, UTF-8 or
  UTF-16); else `None` (`"default"`, `effective_mode == "nat"`).
- `gateway` — `ip -4 route show default`, else `/proc/net/route` (minimal distributions).
- `gateway_is_local` — a bind test on the Windows side (no listen, no prompt): in NAT mode
  the gateway must be an address of this machine; in mirrored mode it is the LAN's router
  and is ignored.
- `WslNetwork.transport()` feeds `choose_transport("wsl", networking_mode=…, host_ip=…)`.

Reachability: `await ENVIRONMENT.probe_from_distro(distro, host, port, timeout=2)` → `open` |
`refused` | `timeout` | `unsupported` | `error` — one TCP connect from inside the
distribution (`nc -z`, else bash `/dev/tcp`, bounded by `timeout`, which tells a dropped SYN
— exit 124, typically the firewall — from a refused connection). The bridge calls it after
binding the NAT address: `timeout` = "allow Untitled 3000 through the Windows firewall".
`probe_with_listener(distro, host)` brings its own short-lived listener (loopback: no prompt;
the host address: the firewall prompt appears for the running program).

Tests: `tests/core/test_wsl_network.py` (parsers, decision), `tests/services/test_wsl_env.py`
(fakes + `wsl_integration` tests against the running distribution: detection, the loopback
listener refused in NAT mode; the host-address listener only with
`U3K_TEST_WSL_HOST_LISTENER=1`, because of the firewall prompt).

## What Claude Code does (2.1.332)

From its bundled JavaScript (the same in the Windows and the Linux build) and end-to-end
probes (below):

- **Lock directories scanned**: `$CLAUDE_CONFIG_DIR/ide` (default `~/.claude/ide`) **and**,
  when `CLAUDE_CONFIG_DIR` is set, `~/.claude/ide` too. Inside WSL additionally
  `$USERPROFILE/.claude/ide` (as `/mnt/<drive>/…`; asked from `powershell.exe` when the
  variable is missing) and `/mnt/c/Users/<every user>/.claude/ide` (hard-coded `/mnt/c`).
  All `*.lock` files, newest first.
- **Fields**: `workspaceFolders`, `pid`, `ideName` (display only), `transport` (`"ws"` →
  `ws://<host>:<port>`, else legacy SSE `http://<host>:<port>/sse`), `runningInWindows`,
  `authToken`; the port is the file name. **No host field.** A file that is not JSON is
  read as a list of folders, one per line.
- **Host**: `CLAUDE_CODE_IDE_HOST_OVERRIDE` if set; else `127.0.0.1`, except a `claude`
  inside WSL with a `runningInWindows: true` lock: the default gateway if a TCP connect to
  `gateway:port` succeeds within 500 ms, else `127.0.0.1`.
- **Auto-connect** when `CLAUDE_CODE_SSE_PORT` is set (also `CLAUDE_CODE_AUTO_CONNECT_IDE=true`,
  the `autoConnectIde` setting, a VS Code / JetBrains terminal; `=false` disables it). It
  polls up to 30 s for exactly one matching lock: the one whose port is
  `CLAUDE_CODE_SSE_PORT` (folders not checked), else one whose workspace folder contains
  the cwd. Linux paths matched; UNC folders in a `runningInWindows` lock did not (probe).
- **Stale locks are deleted** by `claude` before that search: unreadable files, and locks
  whose `pid` is not alive — outside WSL unconditionally; inside WSL only if the port also
  does not answer on the host chosen above. Consequences:
  - Windows targets: `pid` must be a live editor process.
  - A `claude` in a **NAT** distribution deletes Windows-side locks
    (`%USERPROFILE%\.claude\ide`, which it scans via `/mnt/c/Users/*`) of bridges that
    listen on 127.0.0.1 only — **the bridge must re-create its lock file when it
    disappears** (watch it / check before reuse).
  - WSL targets: write `runningInWindows: true` (`lock_file_content` does) — the
    Windows pid is invisible inside WSL, so the lock survives only through the port check.
- **Connection**: WebSocket to path `/`, subprotocol `mcp`, header
  `X-Claude-Code-Ide-Authorization: <authToken>`, `User-Agent: claude-code/<version> (cli)`;
  then MCP `initialize` (protocolVersion `2025-11-25`, capabilities `roots`, `elicitation`),
  `notifications/initialized`, notification **`ide_connected` `{"pid": <claude pid>}`**,
  `tools/list`. Proxies: loopback bypasses `HTTPS_PROXY`; any other host goes through it
  unless `NO_PROXY` lists it — relevant for the NAT host address when a proxy is set inside
  the distribution.
- `ENABLE_IDE_INTEGRATION` is not read (we keep setting it, harmless). `claude` removes
  `CLAUDE_CODE_SSE_PORT` from the environment of the commands it runs.
- With `runningInWindows: true`, a `claude` in WSL sends `openDiff` file paths converted by
  `wslpath -w` (`\\wsl.localhost\<distro>\…`); other tool arguments stay Linux paths.
  `PathMapper.to_host` accepts both.

## What the bridge does for a WSL target

1. `net = await ENVIRONMENT.detect(target.distro, boot=True)`; `t = net.transport()`; not
   `t.ok` → tell the user `t.reason` (no bridge for that terminal; the terminal still works).
2. Bind `t.bind_host` (NAT: the host address — expect the firewall prompt the first time).
   `BridgeEndpoint(port, token, t.bind_host, t.connect_host)`.
3. Lock file: `lock_file_path(target, port, linux_home=net.home)` — the distribution's
   `~/.claude/ide` through `\\wsl.localhost` (always scanned; independent of the automount;
   invisible to Windows `claude` processes), content `lock_file_text(target, editor_pid=…)`
   (Linux `workspaceFolders`, `runningInWindows: true`). Re-create it if it vanishes.
4. `launch_spec` puts `bridge_env(target)` on the command line: `CLAUDE_CODE_SSE_PORT`,
   `ENABLE_IDE_INTEGRATION`, `CLAUDE_CODE_IDE_HOST_OVERRIDE=<connect_host>` (so `claude`
   neither probes the gateway — in mirrored mode that is the LAN router — nor falls back to
   127.0.0.1 in NAT mode).
5. NAT: after binding, `probe_from_distro(distro, host, port)`; `timeout` → the firewall
   blocks the editor: show the fix (below) instead of a silent "not connected".

## Windows firewall (NAT mode)

Allowing the editor once is enough: either click **Allow** in the prompt that appears when
the bridge first listens, or add a rule (elevated PowerShell; adjust the program path). The
WSL adapter has no network category here (`Get-NetConnectionProfile` does not list it), so
which firewall profile Windows applies to it was not determined — tick *public* networks in
the prompt too, or use a rule for all profiles. It only lets the editor in; the bridge
listens on the WSL adapter's address only, with a per-session token:

```powershell
New-NetFirewallRule -DisplayName "Untitled 3000 (WSL bridge)" -Direction Inbound `
  -Action Allow -Protocol TCP -Profile Any `
  -Program "$env:LOCALAPPDATA\Programs\Untitled 3000\untitled3000.exe"
```

Or switch WSL to **mirrored networking** (`%USERPROFILE%\.wslconfig`: `[wsl2]`
`networkingMode=mirrored`, then `wsl --shutdown`): 127.0.0.1 then works both ways and no
rule is needed. The editor never changes either setting itself.

## How the facts were checked

- Static: the `claude` binary is a Bun single-file executable; its JavaScript is readable
  in the file. Search it for `CLAUDE_CODE_IDE_HOST_OVERRIDE`, `runningInWindows`,
  `/mnt/c/Users`, `X-Claude-Code-Ide-Authorization` and read the functions around them (lock
  directories, lock parsing, stale-lock cleanup, host choice, IDE selection, the `ws-ide`
  transport).
- End to end, read-only for the user's setup: a throwaway stdlib WebSocket server (answers
  `initialize` / `tools/list` only) and a lock file in a **temporary `CLAUDE_CONFIG_DIR`**
  (seeded only with "onboarding done" / "folder trusted" — no credentials, so `claude` is
  "Not logged in" and cannot send a model request), `claude --debug` started in a pseudo
  terminal (pywinpty on Windows, `pty` in WSL) with `CLAUDE_CODE_SSE_PORT`, nothing typed,
  killed after the handshake; the lock removed. Runs: Windows `claude.exe` ↔ 127.0.0.1;
  Linux `claude` ↔ 127.0.0.1 in the distribution with a Linux lock, a `runningInWindows`
  lock (dead pid, gateway tried, fell back to 127.0.0.1), a lock in
  `/mnt/c/Users/<user>/.claude/ide`, auto-connect without the port variable.
- Not run: a Linux `claude` against a Windows listener on the host address (its first
  `listen()` would have shown the firewall prompt on the desktop); reachability of the host
  address was measured with existing Windows listeners instead (see above). Mirrored mode
  (the machine runs NAT) — derived from the code.
