# Docker support

Everything goes through the `docker` / `docker compose` CLI (no SDK): `services/docker/cli.py`
(`DockerCli`: `run`, `compose`, `config`, `ps`, `stream`, `stream_bytes`, placement on the
host or inside a WSL distribution) and the pure `core/docker.py` (compose parsing,
`ContainerMapper`, `docker_place` / `docker_argv`). Tests use `tests/fake_docker.py`;
real-engine tests are opt-in (`U3K_TEST_DOCKER=1`, marker `docker_integration`) and work on
a temp copy of `tests/fixtures/docker_sample` (Django, services `web` + `worker`).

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

## Language servers: container packages

User guide: [Docker → Language servers and container packages](../user/docker.md#language-servers-and-container-packages).
Option (a) of ROADMAP M10: the container's packages are copied into a per-image cache and
basedpyright (on the host) gets the folders as `extraPaths`.

| Module | Role |
|---|---|
| `core/docker_packages.py` | pure: `DISCOVER_SCRIPT` + `parse_facts`, `package_roots`, `pick_service` / `image_ref`, cache layout (`project_key`, `image_key`, `copy_dir_name`, `Manifest`, `ProjectState`, `choose_active`, `prune_plan`), `lsp_overlay`, `local_path`, `tar_target`, `wants_hint`, the details text (`PackagesStatus`, `status_lines`, `config_snippet`) |
| `services/docker/sitepackages.py` | `current_image`, `discover`, `copy_root`, `refresh`, `PackagesCache` (the folder; blocking — call through `asyncio.to_thread`) |
| `services/lsp/servers.py`, `manager.py` | settings overlays: `merge_overlay`, `effective_settings(overlays=…)`, `LspManager.set_overlay` ([lsp](lsp.md)) |
| `ui/lsp/hub.py` | `set_overlay(root, …)` per project, `detail_providers`, `menu_providers` |
| `ui/docker_packages/` | `controller.py` (app-wide `PackagesController`), `subsystem.py` (status field, workspace hook, window activation, the lazy `docker_sitepackages` service), `commands.py` |

### Discovery

`DISCOVER_SCRIPT` runs with the service's `python3` (else `python`):
`compose exec -T <svc> python3 -c … <bind targets>` when the service runs **the current
image**, else `compose run --rm --no-deps -T --entrypoint python3 <svc> -c …` (the service's
environment and mounts, no dependencies started, no entrypoint script). It prints one JSON
line (the last `{…}` line is taken — an entrypoint may print before it): `sys.version_info`,
`sys.platform`, `sysconfig` stdlib / platstdlib, `site.getsitepackages()` + purelib /
platlib + user site, and every existing `sys.path` folder with its `realpath` and — for the
library folders outside the bind targets — file count and size without `__pycache__` /
`*.pyc` (so the copy has a real percentage). Python ≥ 3.6, no third-party imports.

`package_roots`: keep site / dist-packages and every folder outside the standard library;
drop folders under a bind mount (the project's own code, local already), the standard
library (basedpyright has typeshed), `*.zip` and duplicates by real path.

### The copy

Measured on the Django sample (Docker Desktop 28.4, Windows 11; 5001 files, 53.5 MB after
dropping 2259 bytecode entries):

| Method | Windows host | WSL project (docker in the distro, archive through `wsl.exe`) |
|---|---|---|
| `docker cp <ctr>:<dir> -` → tar on stdout, unpacked by us | ≈ 3.2 s | ≈ 2.9–3.6 s |
| `docker compose exec -T <svc> tar -C <dir> --exclude=__pycache__ -cf - .` | ≈ 4.2 s | ≈ 3.2 s |

`docker cp … -` was chosen: same speed (the unpacking on Windows dominates), works for a
stopped / created container, needs nothing in the image (no `tar`), and the bytes arrive
unchanged through `wsl.exe` (compared file by file). A whole refresh — compose config, image
inspect, ps, discovery (`compose run`), `docker create`, copy, prune — took 7.5 s on Windows
and 10.2 s for the WSL project.

`refresh(cli, root, cache, service, keep, progress, stage)`:

1. `compose config` → the service → its image name (`image:` or `<project>-<service>`);
   `docker image inspect --format {{.Id}}` → the image id (missing → "not built yet": we
   never build implicitly).
2. The source container: the running one when `docker inspect --format {{.Image}}` equals
   the image id (so packages `pip install`ed into it are copied too), else
   `docker create --label untitled3000.purpose=python-packages-copy <image id> true` (never
   started; `docker rm -f` in `finally`, also on cancel).
3. Discovery (above), then per root `copy_root`: `DockerCli.stream_bytes(["cp", f"{ctr}:{real}",
   "-"])` feeds a bounded queue; a worker thread reads it as `tarfile` stream (`r|`) and
   writes regular files (`tar_target`: strip `site-packages/`, skip bytecode, `..` /
   absolute names and — on Windows — names it cannot store; hard links become copies,
   symlinks are skipped and counted). Windows paths get the `\\?\` prefix (deep package
   trees exceed 260 characters).
4. Into `<copy>.partial`; then `manifest.json` (written last = complete) and a rename to
   `<copy>`; prune.

Cancel = cancel the asyncio task: the docker process tree is killed (`stream_bytes`), the
worker thread stops at its next read, the partial folder and the temporary container are
removed; the previous copy stays in use.

### The cache

`core.paths.cache_dir() / "docker-sitepackages"` (`U3K_HOME/cache` in tests; the same root
as the debug overrides — `core.docker_debug.cache_root()` returns `cache_dir()`):

```
<project key>/                 sha256(path_key(root))[:16] — one key for every spelling
  project.json                 ProjectState: root, enabled (= consent), hinted, service
  36b42da15077/                one copy: the image key (12 hex digits)
    manifest.json              service, image id + name, source, python, platform, roots, copied_at
    0/ 1/ …                    one folder per copied sys.path root (short names: path length)
  36b42da15077-2/              a later copy of the same image (manual refresh)
  9f00ba11aa22.partial/        being written
```

`choose_active(manifests, image_id)`: the newest copy of the current image (or the newest
at all when the engine does not answer). `prune_plan(entries, keep, protect)`: per image
only its newest copy, at most `keep` images (newest first), incomplete folders and
`.partial` leftovers older than an hour; never the copy in use. Folders that Windows cannot
delete right now (a file still open) are retried at the next prune. Copies are new folders,
never renamed in place: basedpyright may be watching the old one.

For a WSL project the cache is on **Windows**: the language servers run on Windows
(docs/user/wsl.md), docker runs in the distribution (`DockerCli` placement), and the
archive is unpacked on our side, so no path ever has to be translated between the two.

### basedpyright

`lsp_overlay(copy_dir, manifest)` = `{"basedpyright": {"analysis": {"extraPaths": [<copy>/0,
…]}}}`, given to `LspHub.set_overlay(root, "docker", …)` → `LspManager.set_overlay` →
`workspace/didChangeConfiguration`; basedpyright re-reads its configuration (no restart).
Verified against basedpyright 1.40's source and the opt-in test:

- import resolution order is stubPath (`typings`) → the execution root (project code) →
  **`extraPaths`** → typeshed stdlib → the interpreter's search paths (site-packages) →
  typeshed third-party stubs — so a host `.venv` cannot shadow the container's packages;
- `pythonVersion` / `pythonPlatform` are **not** client settings (only a config file or the
  interpreter set them) — the details tab shows the container's values and the
  `[tool.basedpyright]` lines (`config_snippet`);
- with a `[tool.basedpyright]` section the client `extraPaths` still apply (when the file
  sets no `extraPaths` itself) — `test_sitepackages_real.py` checks it.

### The controller (`ui/docker_packages/controller.py`)

App-wide (`controller(app)`; every window provides a `LazyPackages` proxy as
`docker_sitepackages`, so nothing is imported while the window is built; a shown project is
looked at 1 s later). Per project (`ProjectPackages`): compose file present, local venv,
`project.json` `docker.service`, `ProjectState`, the copy in use, the current image id, the
running job.

- `project_shown` → load (executor) → overlay for the active copy → `check`.
- `check` (open, window activation every `docker.python_packages_check_s`, `image_changed`
  from the Docker pane): `current_image(manifest.image_ref)`; another image → a cached copy
  of it (switch), else with consent + `docker.python_packages_auto_refresh` → `start`, else
  a "stale" notice once per image.
- `refresh(frame)` (command): service = project.json → `docker.service` → the remembered
  pick → `pick_service(config)` → quick panel when several qualify. `start` runs
  `sitepackages.refresh` with `run_async`; `stage` / `progress` come from the loop / worker
  thread through `dispatcher.post_latest`.
- The hint: a hub listener subscribes to each project's `DiagnosticStore` until
  `wants_hint` (compose, no venv, no consent, not hinted, `reportMissingImports` /
  `reportMissingModuleSource`) fires once → `set_status_action`.

### The `docker_sitepackages` service (for the debugger and the pane)

```python
svc = frame.ext.get("docker_sitepackages")
svc.local_source(project_root, container_path)  # the debugger's call (_reveal_frame):
    # -> the cached file or None; never creates the controller, never calls docker
svc.local_path("/usr/local/lib/python3.12/site-packages/django/http/response.py", root=None)
    # -> Path to the cached file, or None (not copied / not a library file / *.pyc);
    #    root=None looks in every project with a copy; one stat on the local disk
svc.path_mappings(root)   # -> [(container folder, local copy folder)], both spellings of a
                          #    symlinked sys.path entry; e.g. for a DAP source lookup
svc.image_changed(root)   # the pane rebuilt / pulled the service: check now
svc.status(root)          # PackagesStatus | None (what the details tab shows)
```

GUI thread only. `local_path` maps with `core.docker_packages.local_path` (both the
`sys.path` spelling and the real path of a root; the most specific root wins).

### Tests

| Test | What |
|---|---|
| `tests/core/test_docker_packages.py` | discovery parsing (+ the script on this Python), roots, services, keys (Windows / WSL / POSIX spellings), manifests, pruning, overlay, container → cache mapping, archive names (Windows rules), hint, details text |
| `tests/services/docker/test_sitepackages.py` | `refresh` with the fake docker: new / running / outdated container, `python` fallback, not built, failed copy, refresh again + prune, cancel, `current_image`, cache state, deep Windows paths, WSL argv |
| `tests/services/docker/test_docker_cli.py` | `stream_bytes`: binary safety, errors, kill on leave |
| `tests/services/lsp/test_units.py`, `test_manager.py` | `merge_overlay`, `effective_settings(overlays)`, `set_overlay` without restart |
| `tests/ui/test_docker_packages_ui.py` | the window with the fake docker: command, status field, overlay, details, service question, auto refresh / reuse / stale, hint, clear, cancel |
| `tests/services/docker/test_sitepackages_real.py` | opt-in: the sample built on the real engine (unique `COMPOSE_PROJECT_NAME`, `down --rmi local -v` afterwards), real basedpyright: Django resolves and go to definition opens the copied `response.py` (Windows project, with `[tool.basedpyright]`, WSL project); copy from the running container after a change inside it |

`tests/docker_helpers.py` (`DockerSampleEnv`) holds the sample + fake docker answers.
