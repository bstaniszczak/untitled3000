# Docker support

<!-- The shared seam (core/docker.py, services/docker/cli.py) and the other Docker parts
(pane, compose terminal, language servers) are described next to this section. -->

## Debugging in a container

No new debug adapter: debugpy runs **inside** the container (`python -m debugpy --listen
0.0.0.0:5678 …`) and the M4 DAP client attaches over TCP. Docker support adds what runs
there, how paths map and the container's lifecycle around the session.

| Module | Role |
|---|---|
| `core/docker_debug.py` | pure: the `"docker"` launch block (`DockerDebugSpec`), `wrap_command` / templates, the override (`override_document` → JSON), ports (`plan_port`), `propose_mappings`, `unmapped_files`, `listening` (`/proc/net/tcp`), launch.json entries (`new_entry`, `entry_jsonc`) |
| `services/docker/debug.py` | `DockerDebugRunner` (AsyncRuntime): start a service in debug mode or a one-off container, wait for debugpy, restart, restore, remove; through `DockerCli` (so WSL projects run docker in the distribution) |
| `ui/docker_debug/` | subsystem: `DockerDebugController` (`frame.ext.get("docker_debug")`), the `docker.*` debugging commands, dialogs, context key `docker_debug_service` |
| `ui/debug/bridge.py` | hooks: `_launch` hands configurations with a `"docker"` block to the controller; `_check_mappings`; `restart` / `stop` / `_ended` delegate; `_reveal_frame` for `sourceReference` frames |
| `core/jsonc_edit.append_to_list` | adds the new configuration to `.untitled/launch.json` keeping comments |

### The `"docker"` block

A normal `attach` configuration (`connect`, `pathMappings`) plus our block:

```jsonc
"docker": {"service": "web", "mode": "service" | "run", "command": [...], "port": 5678,
           "installDebugpy": false}
```

`core.launch` passes unknown keys through (`LaunchConfig.extra`), so no launch.json schema
change was needed. `spec_from_extra` validates it (after `resolve`, so `${…}` works in the
command); `without_docker` drops it before the manager starts the session — debugpy never
sees it. `connect.port` is the **host** port; `docker.port` debugpy's port in the container.

### Start sequence (F5 on a Docker configuration)

1. `DebugBridge._launch` → inputs, save, console, panes as usual → `controller.prepare(config,
   variables, ready=…, failed=…)`. `bridge.alive` is already true (`_starting`), so Stop
   during the container start calls `controller.cancel()` (the asyncio task is cancelled,
   the docker process tree killed by `services.process`).
2. `DockerDebugRunner.start` on the AsyncRuntime:
   - `"service"`: `override_path(cache_root(), root, svc)` ← `override_text(...)`;
     `docker compose -f <base files> -f <override> up -d <svc>`. **Base files**:
     `DockerCli.compose_files` or `core.docker.default_compose_files(root)` — an own `-f`
     turns compose's discovery off, so `COMPOSE_FILE` (env / `.env`) or `compose.yaml` +
     `compose.override.yaml` are passed explicitly. In WSL the override path is handed over
     as `/mnt/<drive>/…` (`DockerPlace.host_mapper.to_target`).
   - `"run"`: `compose run -d --name u3k-debug-<project>-<svc>-<token> --label … -p
     127.0.0.1:<host>:<container> <svc> <command>` — no `--rm`: the editor removes it
     (`rm -f`) at the end, so a failed container's logs stay readable.
3. **Waiting**: `exec … cat /proc/net/tcp /proc/net/tcp6` (fallback: a `python -c` reader)
   until a LISTEN socket on the port. A TCP connect from the host is no proof — **Docker
   Desktop's port proxy accepts connections before anything listens in the container**.
   Each round also reads the state (`compose ps` / `docker ps -a --filter name=`): exited →
   logs → `DebugpyMissing` ("No module named debugpy") or `ContainerExited(logs=…)`.
   Timeout: `debug.docker_start_timeout_s` (the `up` itself has its own long timeout: it
   may build).
4. `ready(replace(config, host, port, extra=without_docker(...)))` → `_start_session` →
   `_check_mappings` → `DebugManager.start`.

`DebugpyMissing` → `failed` + `dialogs.ask_install_debugpy`; yes → the same configuration
again with `installDebugpy` (`with_debugpy_install`: `sh -c '"$1" -m pip install … debugpy
&& exec "$@"' sh <argv…>` — argv quoting intact).

### Around the session

- `debug.restart` / `docker.restart_debug_service` → `controller.restart()`: detach
  (`terminate` = disconnect for attach), `session_ended` sees `_restarting`, then
  `_launch` again with `_restart_next` → `compose restart <svc>` before `up -d` (a no-op
  for an unchanged override) and the wait. One-off: removed and started again.
- `session_ended` (from `_ended`): one-off → `rm -f`; service → `debug.docker_after_stop`
  (`ask` → `dialogs.ask_restore`, `restore` → `runner.restore` = `up -d` with the base
  files only, `keep`).
- `_services` (root, service) → the services this window put into debug mode (also after a
  cancelled start): context key `docker_debug_service`, *Run Service Normally Again*.

### debugpy facts (measured: debugpy 1.8.22, python:3.12-slim, Docker Desktop 28.4)

- **`clientOS`**: pydevd assumes the client runs the debuggee's OS. A Windows client's
  breakpoints in a Linux container were all *"Breakpoint in file that does not exist"* until
  `"clientOS": "windows"` was sent — `PythonAdapter.prepare` now adds it to every
  `connect` attach (`"unix"` elsewhere; a configuration's own value wins) and normalises
  `pathMappings[*].localRoot` (`${workspaceFolder}/src` → `D:\proj\src`).
- Frames under a mapping come back as editor paths (`D:\…`, or `\\wsl.localhost\…` for a WSL
  project — verified end to end). **Unmapped** frames (site-packages) come back as
  `\usr\local\lib\python3.12\…` (client separators) with `sourceReference > 0`; the DAP
  `source` request returns their text.

### Library sources (`_reveal_frame`)

A frame with `source.source_reference > 0`:

1. `frame.ext.get("docker_sitepackages")`, if provided (the LSP part's site-packages cache):
   `local_source(project_root: Path | None, container_path: str) -> Path | None` — must be
   cheap (no docker call; at most a stat). `container_path` is POSIX
   (`core.docker_debug.container_path` undoes debugpy's backslashes). A path → that file
   opens at the line.
2. Otherwise `DebugManager.source(ref, path)` → a read-only tab *"<name> (container,
   read-only)"* (one per container path, reused), the line selected. The execution arrow is
   not drawn there (the tab has no path).

### The breakpoint check

`DebugBridge._check_mappings` — any `attach` with `pathMappings` (not only Docker): resolve,
then `unmapped_files(files with enabled breakpoints, mappings)` → one console line per file
(`NOT_MOUNTED`) + a status message. `relative_to` compares Windows paths case-insensitively,
WSL UNC paths by distribution + Linux path in any spelling (`\\wsl$`, `\\?\UNC\…`, `/`),
POSIX exactly.

### Security

The debug port is published as `127.0.0.1:<port>:<port>` only (override and one-off `-p`).
A compose file that publishes the debug port on all interfaces is used as is, with a
warning (`plan_port`). debugpy = remote code execution for whoever reaches the port.

### Tests

- `tests/core/test_docker_debug.py` — pure: commands, override JSON, ports, mappings for
  Windows / WSL / POSIX / macOS (`/Users/…`; the POSIX-host proposals run on Linux / in
  WSL), templates, launch.json round trip.
- `tests/services/docker/test_docker_debug_runner.py` — the runner against
  `tests/fake_docker.py` (calls recorded; responses keyed without `-f` pairs).
- `tests/ui/test_docker_debug_ui.py` — the bridge + controller with the fake docker and the
  fake adapter: attach, the warning, Stop → restore, Restart, the install offer, Stop while
  starting, templates into launch.json, read-only library tabs, the `docker_sitepackages`
  lookup. **Opt-in real engine** (`U3K_TEST_DOCKER=1` + `U3K_TEST_DOCKER_E2E=1`, marker
  `docker_integration`, parametrised `windows` / `wsl`): copies
  `tests/fixtures/docker_sample` to a temp folder (unique compose project name, the web port
  moved to a free one in the copy's `compose.override.yaml`), template → F5 → breakpoint in
  `with_vat` hit through HTTP → the frame maps to the editor's file → evaluate → a Django
  frame's source → continue → Stop → normal again; `down --rmi local -v` afterwards.
  `U3K_TEST_DOCKER=1` alone stays read-only (`test_docker_cli.py`).
