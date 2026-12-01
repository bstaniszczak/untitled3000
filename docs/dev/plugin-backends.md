# Plugin backends (API 1.2.0)

A **plugin backend** is a long-lived worker process of a plugin: a module of the plugin run
in its **own Python** and spoken to with JSON-RPC 2.0. Use one when the plugin needs a
library that must not run inside the editor — a database driver (it can hang on a dead
connection), a CAD kernel (slow to import: keep it warm), the project's Django (it lives in
the project's environment, maybe in Docker), anything with C extensions that may crash. A
stuck or crashing backend never freezes or kills the editor: a request times out, the
process is restarted.

Plugin side (in the editor):

```python
from untitled3000 import api

def activate(ctx: api.PluginContext) -> None:
    @ctx.command("sql.run_query", title="SQL: Run Query")
    def run_query(c: api.CommandContext) -> None:
        backend = ctx.backend("main")           # plugin.json declares it (see below)
        sql = c.view.text() if c.view else ""

        def done(rows):
            c.window.status_message(f"{len(rows)} rows")

        def failed(e: BaseException):
            c.window.show_error(f"query failed: {e}")

        ctx.run_async(
            backend.request("query", {"sql": sql}, timeout=60, on_progress=print),
            on_done=done,
            on_error=failed,
        )
```

Backend side (`backend/server.py` in the plugin folder, run in the backend's Python):

```python
import asyncio

def setup(server):
    @server.method("query")
    def query(params):                       # a plain function: runs in a worker thread
        rows = []
        for row in run(params["sql"]):
            if server.cancelled():           # the editor's timeout / cancel_all
                break
            rows.append(row)
            if len(rows) % 1000 == 0:
                server.progress({"rows": len(rows)})   # → on_progress, in order
        return rows                          # any JSON value

    @server.method("export")
    async def export(params):                # a coroutine: runs on the runner's loop
        await asyncio.sleep(0)               # cancelled → asyncio.CancelledError
        return {"path": params["path"]}

    @server.on_shutdown
    def close():
        connection.close()
```

## Declaring it (`plugin.json`)

```jsonc
"backends": {
  "main": { "module": "backend.server", "envs": ["plugin", "project"] }
}
```

Optional (additive: older editors warn about the unknown key and ignore it). A declared
backend lets `ctx.backend("main")` leave out `module`, restricts the `env`s it may run in,
and tells the editor which package is backend code: the top-level package of `module`
(`backend/`) is **skipped by the in-process import check** — it may import anything its
Python has (`psycopg`, `django` …) without the "v1 plugins may import only the standard
library" warning — and it is what gets copied into a container (Docker projects).

| Key | Meaning |
|---|---|
| `module` | a module of the plugin folder, dotted (`backend.server`, `worker`); it defines `setup(server)` |
| `envs` | where it may run: `"plugin"` and / or `"project"` (default `["plugin"]`) |

## `ctx.backend(name="main", *, module=None, env="plugin", args=(), restart=True)`

Returns an `api.Backend` (also added to `ctx.subscriptions`: stopped when the plugin stops).
**One backend per (plugin, name, project)** — the project is the active window's at the
call; asking again returns the same handle (other arguments for a running one:
`ValueError`). Call it when you need it (it is cheap) rather than keeping a handle across
windows. Nothing starts until the first request.

* `env="plugin"`: the plugin's **private environment** (`requires` in `plugin.json`,
  created at install time — not ready yet: a clear `BackendError`); a plugin that needs no
  packages runs it in the editor's own Python (the running interpreter from source, the
  bundled one in an installed build). The working folder is the project's root (else your
  home folder).
* `env="project"`: the **project's interpreter** — `.untitled/project.json` `"python"` (an
  interpreter, a venv folder, `{"interpreter": …}`), else `<root>/.venv`, else
  `<root>/venv`; nothing else (no `PATH` fallback, nothing is ever installed): without one
  the request fails with *no project Python*. The working folder is the project's root. A
  project inside **WSL** runs it in the distribution, a project with a **Docker** setup in
  its container ([Transports](#transports)).
* `args`: extra command line arguments (`server.args`); `restart=False`: do not restart it
  after a crash (the next request starts it again).

### `api.Backend`

| Member | |
|---|---|
| `await request(method, params=None, *, timeout=None, on_progress=None)` | the result (any JSON value). Starts the backend when needed. A coroutine for an asyncio loop — normally the editor's (`ctx.run_async(backend.request(…), on_done=…)`); any other loop works too |
| `notify(method, params=None)` | a notification (no answer); starts the backend when needed |
| `on_notification(method, fn)` | `fn(params)` for each `server.notify(method, params)` |
| `on_state(fn)` | `fn(state)` on each change of `state` |
| `state` | `"starting"`, `"ready"`, `"crashed"`, `"stopped"` |
| `cancel_all()` | every pending request raises `BackendError(REQUEST_CANCELLED)`; the backend is told to cancel them |
| `await stop()` | `$/shutdown`, 2 s to exit, then the process tree is killed; a later request starts it again |
| `local_path(remote)` → `Path` or None | (1.3.0) the editor's path of a path the backend uses — see [Paths](#paths-api-130) |
| `remote_path(local)` → `str` or None | (1.3.0) the backend's spelling of an editor path |

Callbacks (`on_notification`, `on_state`, `on_progress`) run on the **GUI thread**, guarded
like every plugin callback (an exception goes to the Plugins log). `on_progress` values
arrive in order and before the result's `on_done`.

Errors: `api.BackendError(code, message, data)` — `code` is `HANDLER_ERROR` (-32000, a
handler raised: `message` `"ValueError: …"`, `data` `{"type", "traceback"}`),
`METHOD_NOT_FOUND`, `REQUEST_CANCELLED`, `BACKEND_STOPPED`, `START_FAILED` (no environment,
no project Python, `setup` failed — the message says which; `data`: the last lines of
stderr) or your own (`raise server.Error(code, message, data)`); `api.BackendCrashed`
(`BACKEND_CRASHED`, a `BackendError`) when the process died during the request or was given
up; `TimeoutError` after `timeout` (the request is cancelled in the backend). The constants
are in `untitled3000.api.backend`.

### Paths (API 1.3.0)

A backend in WSL or a container sees other paths than the editor: a traceback says
`/app/shop/models.py`, the editor needs `C:\Work\shop\shop\models.py`. The editor knows
how — the same knowledge it uses to start the backend — so ask it:

```python
def go_to(c: api.CommandContext, frame: dict) -> None:   # {"file": "/app/…", "line": 12}
    path = backend.local_path(frame["file"])
    if path is None:
        c.window.show_error(f"{frame['file']} is not in the project")   # e.g. site-packages
    else:
        c.window.open_file(path, line=frame["line"] - 1)

ctx.run_async(backend.request("check", {"file": backend.remote_path(view.path)}), on_done=…)
```

| Where it runs | `local_path("/…")` | `remote_path(editor path)` |
|---|---|---|
| this machine (`env="plugin"`, a local project) | the same path, normalised | the same path |
| WSL | `/home/me/p/x.py` → `\\wsl.localhost\<distro>\home\me\p\x.py`; `/mnt/c/W/x` → `C:\W\x` | the reverse; another distribution or a network share → None |
| Docker | through the service's bind mounts (the most specific first): `/app/x.py` → `<project>\x.py`; outside every mount (`/usr/lib/…`) → None | the reverse; a folder no mount covers → None |

Relative paths are taken relative to the backend's working directory (the project folder,
the container's `-w` folder). Pure path work: no file system access, the file need not
exist. For `env="plugin"` the mapping is known at once; for `env="project"` from the backend's
start on — after the first request or notification, by state `"ready"` at the latest
(that is when WSL or Docker is decided; before that both return None). The editor does
not look ahead (no `docker compose config` before a backend is needed). Rules and test vectors: `core/plugin_backend.BackendPaths`,
`tests/vectors/plugin_backend/paths.json`.

## The runner (`untitled3000/api/backend_runtime/`)

The editor ships a runner that it starts in the backend's Python (any **Python ≥ 3.10**: it
uses only the standard library and is type-checked against 3.10):

```
python <editor>/untitled3000/api/backend_runtime --plugin-dir <plugin> --module backend.server --name main [-- args…]
```

It puts the plugin folder first on `sys.path` (so `backend.server` imports as itself, and
`from . import db` works inside your package), imports the module and calls
`setup(server)` — then sends `$/ready` and answers requests:

* `@server.method(name=None)` — a handler for requests **and** notifications of that name
  (default: the function's name). It takes the `params` (or no argument at all). A plain
  function runs in a worker thread (several at once), a coroutine on the runner's asyncio
  loop. Its return value must be JSON.
* `server.notify(method, params)`, `server.progress(value)` (inside a handler: to that
  request's `on_progress`), `server.cancelled()`, `server.log(*parts)` (→ the Plugins log),
  `server.on_shutdown(fn)`, `server.args`, `server.name`, `server.plugin_dir`,
  `server.Error`. All thread-safe.
* **stdout belongs to the protocol**: `print`, `sys.stdout`, writes to file descriptor 1 and
  the output of child processes go to stderr — every stderr line appears in the Plugins log
  (`backend <name>: …`). stdin is `/dev/null` for your code.
* A `setup` that raises ends the process (exit code 3): the request fails with
  `START_FAILED` and the traceback is in the log.

## Protocol

JSON-RPC 2.0 with the Language Server Protocol's framing (`Content-Length: N\r\n\r\n` + N
bytes of UTF-8 JSON) on the process's stdin / stdout — `core/jsonrpc.py` on the editor's
side (vectors: `tests/vectors/jsonrpc/`). Besides your own methods:

| Message | Direction | |
|---|---|---|
| `$/ready` `{protocol, pid, python, executable, methods}` | backend → editor | `setup` returned: state `ready` |
| `$/progress` `{id, value}` | backend → editor | `server.progress(value)` while handling request `id` |
| `$/cancelRequest` `{id}` | editor → backend | timeout, a cancelled awaiting task, `cancel_all`; the backend answers -32800 (dropped) |
| `$/shutdown` | editor → backend | stop: `on_shutdown` callbacks, then exit |

The editor answers no requests from the backend (-32601).

## Lifecycle

* **Start**: lazily, with the first request or notification. What to run is decided then
  (the environment may have been created meanwhile).
* **Crash** (an exit nobody asked for): pending requests raise `BackendCrashed` (with the
  last stderr lines as `data`), the state goes `crashed`, and the backend is restarted after
  0.5 s, then 1 s; the **3rd crash within 60 s gives it up**: one status bar message, the
  state stays `crashed`, requests raise `BackendCrashed` at once until the user runs
  **Plugins: Restart Plugin Backend…** (`plugins.restart_backend`). A process that exits
  before `$/ready` (an import error) is a failed start: counted the same, but not restarted
  by itself — the next request tries again. The policy is `core/plugin_backend.after_crash`
  (vectors: `tests/vectors/plugin_backend/`).
* **Stop**: the plugin is disabled, reloaded, uninstalled, the editor exits, or
  `await backend.stop()` — `$/shutdown`, 2 s to exit, then the **whole process tree** is
  killed, also when the backend exited by itself (a job object on Windows, the process
  group elsewhere: `services/process.py`). At
  exit the editor waits (bounded) for every backend to be gone.
* The editor never blocks on a backend: everything runs on the AsyncRuntime loop.

## Transports

`env="plugin"` always runs on this machine. `env="project"` runs where the project's Python
is (`core/plugin_backend.backend_transport`, in this order): `project.json` `"python"` →
this machine (or the WSL distribution of a WSL project); `project.json` `"docker":
{"service": …}` → that service's container; a `.venv` / `venv` in the project → this
machine / the distribution; a compose file → its container (its only service, else set
`"service"`); otherwise the request fails with *no project Python*.

* **Local** — the project's interpreter (above).
* **WSL** (a project under `\\wsl$\…` / `\\wsl.localhost\…`) — through `wsl.exe -d <distro>`
  with the project's interpreter inside the distribution (`project.json` `"python"` as a
  Linux path or a command on the distribution's `PATH`, else `<root>/.venv/bin/python`,
  `<root>/venv/bin/python`); the runner and the plugin folder are used through
  `/mnt/<drive>/…` when a probe finds them there, else copied into the distribution (see
  *Copies* below). `wsl.exe` runs it
  through the editor's WSL wrapper (`core/wsl.wsl_command`): killing `wsl.exe` ends the
  backend's whole process group inside the distribution.
* **Docker** — the container of the service must be running (*Docker: Up*). The runner and
  the plugin's backend package (never the rest of the plugin) are copied into the container
  (see *Copies* below) and started with
  `docker exec -i [-w <the project folder in the container>] <container> python3 …`
  (`python3`, else `python`, of the image). The project's docker CLI is used: the host's
  (`docker.docker_path`) or, for a project inside WSL, the distribution's.
* **Copies** (`ensure_copy`, the shell script `core/plugin_backend.COPY_SCRIPT`, run with
  `sh -c` inside the distribution / container as the user the backend runs as): the
  runner and the backend's package go to `$HOME/.cache/u3k-plugins/<plugin>/<hash>/`
  (`/tmp/u3k-plugins-<uid>/…` when the user has no writable home) — a folder made with
  `umask 077` that must belong to that user and be writable by nobody else (else the start
  fails: *not private*). They arrive as a tar stream on stdin (files 0644, folders 0755,
  unpacked with `tar -o`, so the user owns them) into a temporary folder that is moved into
  place with `.complete`. `<hash>` is the hash of their content; before a copy is reused,
  its files must still belong to the user, be no symbolic links, not be group / world
  writable and hash (`sha256sum`) to the folder's name — otherwise it is made again. (Before
  0.6.0 copies went to a shared `/tmp/u3k-plugins/…` that other users could replace.)
* When `docker exec` / `wsl.exe` is killed, the runner sees its stdin close and ends itself
  (after its `on_shutdown` callbacks, at most 3 s later) — a process inside a container is
  not reached by the editor's process tree kill.

## Code map

| Module | |
|---|---|
| `api/backend.py` | the public types (`Backend`, `BackendError`, `BackendCrashed`, codes) |
| `api/backend_runtime/` | the runner (stdlib, Python ≥ 3.10) |
| `core/jsonrpc.py` | framing, ids, cancellation (shared with the language servers) |
| `core/plugin_backend.py` | restart policy, command line, `ctx.backend` checks, project interpreter, the path mapping `BackendPaths` (pure, vectors) |
| `services/plugin_backend.py` | `PluginBackend` (one process), `PluginBackends`, local launches |
| `services/plugin_backend_transports.py` | `env="project"`: local / WSL / Docker launches, the copies |
| `ui/plugins/backends.py` | `ctx.backend` for the host: environments, GUI-thread callbacks, the log, "given up" |
| `ui/commands/plugin_cmds.py` | `plugins.restart_backend` |

Tests: `tests/services/test_plugin_backend.py` (a real backend process of the fixture
plugin `tests/plugin_fixtures/backend_demo`: echo, errors, timeouts, cancellation,
progress, the stdout guard, crashes and restarts, tree kill), `tests/ui/
test_plugin_backend_ui.py` (GUI), `tests/services/test_plugin_backend_transports.py` (local, WSL and Docker launches — the fake docker; a real distribution when one is running, a real engine with `U3K_TEST_DOCKER=1`), vectors `tests/vectors/plugin_backend/`, `jsonrpc/`,
`plugin_manifest/backends.json`.
