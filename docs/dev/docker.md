# Docker support

User guide: [Docker](../user/docker.md). Design: ARCHITECTURE §9c. Everything goes through
the `docker` / `docker compose` **CLI** on the AsyncRuntime — no Docker SDK, no socket API —
the same model as git / gh / glab: one subprocess model, no new dependency, and it behaves
the same against Docker Desktop, a WSL2 engine and a remote context.

```
core/docker.py                the seam (pure): compose config / ps / events parsing, project.json
                              "docker", where the CLI runs (DockerPlace), ContainerMapper
services/docker/cli.py        the seam (no wx): DockerCli — detect, run, compose, stream, config, ps
core/docker_pane.py           the pane's pure logic: rows, operations, explanations, back-off, logs
core/terminal_profiles.py     the compose profile kind: ComposeLaunch, compose_command, compose_workdir
core/syntax.py, ui/editor/lexers.py   Dockerfile syntax (bash lexer + instruction keywords)
ui/docker/subsystem.py        the window subsystem (pane, context keys, workspace hooks, menu, resolver)
ui/docker/controller.py       DockerController — frame.ext.get("docker"): per-project state, streams
ui/docker/pane.py             DockerPane: header, tool row, explanation, services list, Output / log tabs
ui/docker/commands.py         docker.* commands
tests/fake_docker.py          the fake docker CLI every automated test uses
tests/fixtures/docker_sample/ our own sample project (Django: web + worker, code bind-mounted at /app)
```

## The seam (`core/docker.py`, `services/docker/cli.py`)

Shared by the pane, debugging and the language-server work; extend it additively, with tests.

- **Where docker runs** — `docker_place(root)`: on the host for Windows / Linux / macOS
  projects, inside the distribution for `\\wsl.localhost\<distro>\…` (`wsl.exe -d <distro>
  --cd <linux cwd> docker …`, via `core/wsl.wsl_command`) so relative paths, contexts and the
  `docker` group are the distribution's. `docker_argv(place, args, docker=…)`; the host
  command prefix is injectable (`[python, fake_docker.py, state]` in tests), inside WSL it is
  always the distribution's `docker`.
- **`configured_cli(root, docker_path=…, project=raw, docker=…)`** — the one way every
  feature builds its CLI: the setting `docker.docker_path` (`docker_command(path)`; host
  projects only) and the project.json `"docker"` compose files / profiles; an explicit
  `docker` command prefix (the fake in tests) wins.
- **`DockerCli(root, docker=…, compose_files=…, profiles=…)`** —
  `DockerCli.for_project(root, project_docker(raw), docker=…)` applies `.untitled/project.json`
  `"docker"`; `compose_args(*args)` = `compose [-f …] [--profile …] <args>`;
  `run` / `compose` (to completion, `DockerError` with the CLI's first line);
  `detect()` → `DockerInfo(cli, engine, client/server/compose versions, problem)` (never
  raises: `version --format json` + `compose version --short`);
  `config()` → `ComposeProject`, `ps()` → `[ContainerState]`;
  `stream(args, merge_stderr=False, check=False)` → batches of lines of a long-running
  command; leaving the `async for` or cancelling the task kills the process tree (job object
  / process group); `merge_stderr` because compose prints the progress of `up`, `build`,
  `pull`, `stop` on stderr; `check` raises `DockerError(returncode=…)` on a non-zero exit;
  a missing CLI is a `DockerError` too.
- **Parsing** — `parse_compose_config` (bind mounts, ports, working_dir, build),
  `parse_ps` (one JSON object per line in Compose ≥ 2.21, an array before),
  `parse_event` (`compose events --json`: `{"action", "attributes": {"name", …}, "id",
  "service", "time", "type"}` measured on v2.39; `health_status: healthy` actions;
  `ComposeEvent.changes_state` = a container event after which `ps` may differ).
- **Paths** — `ContainerMapper.for_service(service, place)`: editor path ↔ container path
  from the bind mounts, composed with the WSL `PathMapper` (UNC → Linux → container);
  identity for Windows / Linux / macOS (`/Users/…` bind sources). `to_container`,
  `to_editor`, `path_mappings()` (debugpy).
- **project.json** — `project_docker(raw)` → `ProjectDocker(service, compose_files,
  profiles, test_command)`; `compose_file_present(root, cfg, environ)` (configured files,
  `COMPOSE_FILE` for host projects, else `find_compose_file`).

## The pane (`ui/docker/`)

`frame.ext.get("docker")` → `DockerController`; one `ProjectDockerState` per open project
(by `path_key`): `state` (`checking`, `no_compose`, `no_cli`, `no_engine`, `no_compose_v2`,
`error`, `ready`), the `DockerCli`, `DockerInfo`, compose project, containers → rows, the
running events stream, the operation and its Output buffer, the log streams, recent commands.

- **Lazy.** `install` creates an empty panel and the controller — nothing else; no docker
  process until the pane is shown (`on_shown` → `on_pane_shown` → `detect`) or a `docker.*`
  command runs (`ensure_ready(then)`: detects, then runs `then(state)` or shows the pane
  with the explanation). The startup bench stays where it was.
- **Detection** (`detect`, on the runtime): project.json + compose file (in a thread — UNC
  paths), `detect()`, then `config()` + `ps()`. A newer detection (Refresh) bumps
  `state.gen`; older results are dropped.
- **Live updates.** While the pane is visible and the project is current: `compose events
  --json` through `DockerCli.stream`; a batch with a `changes_state` event schedules a `ps`
  refresh (debounced 0.3 s, coalesced while one runs). When the stream ends or fails it is
  restarted after `Backoff` (1 s doubling to 30 s, back to 1 s after a run of ≥ 30 s) with a
  refresh for what was missed. Hiding the pane (`on_layout_change`), parking the project
  (`WorkspaceHook.parked`) and closing the window cancel the task — which kills the process.
- **Operations** (`run_action(action, service | None)` → `core/docker_pane.operation`):
  `--ansi never` + `up -d` / `stop` / `restart` / `up -d --build` / `pull --ignore-buildable`,
  streamed with `merge_stderr` + `check` into the Output buffer (`LogBuffer`, ANSI stripped),
  `✔` / `✖ (exit code N)` / `■ cancelled`; one per project; `cancel_operation` cancels the
  future (kills the tree); afterwards `ps` again. Operations keep running across a project
  switch (they are finite); their output stays in that project's buffer.
- **Logs** (`show_logs(service)`): `compose logs -f --tail N --no-color <service>` per tab,
  lines through `strip_ansi` into a `LogBuffer(docker.max_lines)`; the view (`OutputView`, a
  read-only STC) deletes the dropped lines from its start and follows the end while the
  caret is on the last line. Parking stops the stream and keeps the text.
- **Explanations** — `core/docker_pane.explain(state, problem, distro, platform)`: what is
  missing and how to fix it (Docker Desktop's WSL integration for a WSL project, `systemctl`
  / the `docker` group on Linux, `docker.docker_path` for a GUI app on macOS without the
  shell's `PATH`). Never installs or starts anything.

## Compose terminals

The `compose` profile kind ([terminal.md](terminal.md)) needs docker's answer before it can
start, so the subsystem registers `DockerController.resolve_compose` as the terminal's
profile resolver for that kind. It runs on the loop (it reads only settings snapshotted on
the GUI thread): project.json, the compose file check, `config()` + `ps()`, the service
(options → profile `service` → project.json → `default_service`: the only / first running /
first), the mode (`choose_mode(docker.run_mode, running)`: `exec`, or `run --rm` when the
service is not running), `-w` (`compose_workdir`: the requested folder through the
`ContainerMapper`, else `working_dir`), the command (options → profile `args` →
`SHELL_FALLBACK`), the profile's `env` as `-e`. It returns a `ComposeLaunch` whose program is
the host docker (`DockerCli.docker`, i.e. `docker.docker_path` / the fake in tests) or
`docker` inside the distribution for a WSL project — which then runs through the login
shell like the other WSL profiles. `open_shell(service, folder)` / `run_command(service,
argv, folder)` call `TerminalManager.new_terminal(docker.terminal_profile, options=…)`;
commands keep their tab (`close_on_exit="never"`).

## Dockerfile highlighting

Scintilla has no Dockerfile lexer. The bash lexer covers what a Dockerfile is made of
(`#` comments, strings, `$VAR` / `${VAR}`, here-documents, `\` continuations of `RUN`
lines); the instructions are added as its keywords (`LEXERS["dockerfile"]`, case-sensitive
— upper case is the convention). `SyntaxDef.patterns` (case-insensitive globs, checked after
known extensions) gives `Dockerfile.*`; `Dockerfile`, `Containerfile` and `*.dockerfile` are
names / extensions.

## Tests

- `tests/core/test_docker.py`, `tests/services/docker/test_docker_cli.py` — the seam
  (parsing, placement, mapping for Windows / WSL / Linux / macOS, events, project.json,
  streams with stderr and exit codes, against `tests/fake_docker.py`).
- `tests/core/test_docker_pane.py` — rows, operations, explanations per platform / WSL,
  back-off, ANSI, the log buffer, default service, mode, command parsing.
- `tests/core/test_terminal_profiles.py` — `compose_command`, `compose_workdir`, compose
  launches on Windows / WSL / posix.
- `tests/ui/test_docker_ui.py` — the pane in a real window against the fake docker and a
  temp copy of the sample project: nothing at startup, each state, live updates through
  events, back-off, streams stopped by hiding / switching / closing, operations + cancel,
  logs (plain, bounded), Open Shell / Run Tests / the compose profile in real terminals.
- `tests/services/docker/test_docker_real.py` — opt-in (`U3K_TEST_DOCKER=1`, marker
  `docker_integration`): builds and runs a temp copy of the sample project on the real engine
  under a unique compose project name (`u3k-test-<random>`), checks ps / events / logs /
  exec, and removes it (`down --rmi local -v`).

The fake docker: a JSON state file maps a command key (arguments joined by spaces, compose's
`-f` / `--profile` dropped) to `stdout` / `stderr` / `rc`, or to `lines` + `delay`
(+ `forever`) for streams; every call is appended to a JSONL file. Tests rewrite the state
file to change what the next docker process answers.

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
