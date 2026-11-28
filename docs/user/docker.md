# Docker

## Debugging in a container

Your Python runs in a docker compose service; the editor's debugger attaches to it. Nothing
in your project changes: the editor never edits your compose files or your image.

### Quick start (Django)

1. Open the project folder (the one with `compose.yaml` / `docker-compose.yml`).
2. **Debug → Docker: New Debug Configuration…** → *Django runserver in a container* →
   pick the service (e.g. `web`). A configuration *Docker: web (Django)* is added to
   `.untitled/launch.json` and shown.
3. Set a breakpoint in a view (F9) and press **F5** (choose *Docker: web (Django)* the
   first time).
4. The editor starts the service in **debug mode**, waits until the debugger listens in the
   container and attaches. Open the page in the browser: the editor stops at your breakpoint
   with the call stack, variables, watches and the Debug Console as usual.
5. **Shift+F5** stops debugging. The editor asks whether to run the service **normally
   again** (or keeps it in debug mode, see `debug.docker_after_stop`).

Code changed? Django's auto-reloader is off while debugging (`--noreload`: the debugger can
follow only one process). **Ctrl+Shift+F5** (Debug: Restart) — or *Docker: Restart Debug
Service* — restarts the service with the new code and attaches again.

### What "debug mode" does

*Docker: Run Service in Debug Mode…* (and F5 on a Docker configuration):

- writes a small **compose override** into the editor's cache folder (not your project),
  which replaces the service's command with the same command under debugpy
  (`python -m debugpy --listen 0.0.0.0:5678 manage.py runserver 0.0.0.0:8000 --noreload`)
  and publishes the debug port **on 127.0.0.1 only** — never on all network interfaces:
  whoever reaches the debug port can run any code in the container;
- starts it with `docker compose -f <your compose files> -f <override> up -d <service>`;
- waits until debugpy listens inside the container (the first start may build the image),
  then attaches.

*Docker: Run Service Normally Again* runs `docker compose up -d <service>` with your files
only: the normal command, the debug port closed.

The command picker also offers each service with **its own command under debugpy**: a
`python …` command gets debugpy in front (Django `runserver` also gets `--noreload`);
`pytest`, `celery`, `uvicorn`, `flask` and `django-admin` run as `python -m …`. A command
run through a shell (`sh -c …`), gunicorn or no command at all cannot be wrapped: pick a
template instead and put the command there.

### Templates

| Template | Runs in the container | Then |
|---|---|---|
| Django runserver | `python -m debugpy --listen 0.0.0.0:5678 manage.py runserver 0.0.0.0:8000 --noreload` in the service | attach on 127.0.0.1:5678; the service stays up after you detach |
| The service's own command | its compose `command` with debugpy in front | the same |
| pytest | `python -m debugpy --listen 0.0.0.0:5678 --wait-for-client -m pytest` in a **one-off container** (`docker compose run`) | attach on 127.0.0.1:5679; the container is removed when debugging ends |
| A script | the active file (it must be in a bind mount) the same way | the same |

The one-off runs use port 5679 on your computer, so they work while the service is in
debug mode on 5678. Change the arguments (`pytest -k …`) in the configuration's
`"docker"` → `"command"`.

### The configuration

```jsonc
{
  "name": "Docker: web (Django)",
  "type": "python",
  "request": "attach",
  "connect": {"host": "127.0.0.1", "port": 5678},
  "pathMappings": [{"localRoot": "${workspaceFolder}", "remoteRoot": "/app"}],
  "redirectOutput": true,  // the program's output goes to the Debug Console
  "docker": {
    "service": "web",
    "mode": "service",     // "service": the service in debug mode; "run": a one-off container
    "command": ["python", "-m", "debugpy", "--listen", "0.0.0.0:5678",
                "manage.py", "runserver", "0.0.0.0:8000", "--noreload"],
    // "port": 5678,       // debugpy's port inside the container
    // "installDebugpy": true, // pip install debugpy in the container first (see below)
  },
}
```

Without the `"docker"` block it is a plain attach: start the container yourself with
debugpy listening and press F5.

### Paths: `pathMappings`

The debugger sees `/app/catalog/views.py`; the editor has `D:\shop\catalog\views.py`.
**`pathMappings`** connect the two — without them breakpoints never bind. The template
proposes them from the service's **bind mounts** (`volumes: [".:/app"]` → `${workspaceFolder}`
↔ `/app`), most specific first. It also tells you what cannot work:

- a service **without a bind mount** runs code baked into its image — your edits are not
  what runs there, and breakpoints cannot bind: mount the project;
- a **named volume** (`data:/app/data`) has no copy on your computer;
- a working folder outside every mount.

When debugging starts, breakpoints in files outside every `localRoot` are listed in the
Debug Console: *this breakpoint can't bind: the file is not mounted into the container*.

### Projects inside WSL

For a project in `\\wsl.localhost\<distro>\…` docker runs **inside the distribution** (as
for git): the compose file's paths are Linux paths there, and the proposed `localRoot`s are
the editor's `\\wsl.localhost\…` paths. With Docker Desktop (WSL integration on) the debug
port is published on Windows' 127.0.0.1 as well; with an engine installed in the
distribution itself WSL forwards it.

### Library code

With `"justMyCode": false` you can step into Django and other packages. They exist only in
the container, so the editor shows their source **read-only** in a tab
*base.py (container, read-only)*, fetched from the debugger. When the container's packages
were copied for the language server, those local copies are opened instead.

### debugpy missing in the image

The debug command needs **debugpy inside the container**. If the image does not have it,
the editor says so: add `debugpy` to the image's requirements (e.g. a dev requirements file)
and rebuild. For a quick try it offers **Install for this run**: the debug container then
runs `pip install debugpy` each time it starts (needs network; the image and your files stay
as they are) — that is `"installDebugpy": true` in the configuration.

### Settings

`debug.docker_port` (5678), `debug.docker_start_timeout_s` (120),
`debug.docker_after_stop` (`ask` / `restore` / `keep`) — see the
[settings reference](reference/settings.md).

### Not yet

Django's auto-reloader under the debugger (only `--noreload`; restart instead), debugging
child processes (gunicorn workers, Celery prefork), Docker contexts on other machines (the
attach host is always 127.0.0.1).

## Language servers and container packages

When a project runs in **docker compose**, its Python dependencies (Django, DRF, …) often
exist only inside the image — there is no `.venv` on your side. basedpyright, which runs in
the editor, then cannot see them: `from django.http import JsonResponse` is underlined as
*could not be resolved*, completion and hover know nothing about Django, and go to
definition stops at the import.

Untitled 3000 fixes that by **copying the container's packages** to a cache on your
computer and telling basedpyright to read them:

1. **Docker: Refresh Container Python Packages** (Command Palette, or click the LSP field in
   the status bar → *Refresh Container Python Packages*). The first time nothing is copied
   until you run it (or click the hint, below).
2. The editor asks the service's Python where its packages are (`site-packages`, and any
   other folder on its `sys.path` that is neither the standard library nor your
   bind-mounted code), then copies them — without `__pycache__` / `*.pyc`. The status bar
   shows the progress (`⇣ web packages 45% (2210 files) — click to cancel`); a click on it,
   or **Docker: Cancel Copying Container Python Packages**, stops the copy and keeps the
   previous one.
3. basedpyright gets the copied folders as `extraPaths` right away — no restart. Imports
   resolve, completion and hover know the library, and **F12** on `JsonResponse` opens
   `django/http/response.py` from the copy. Debugging in a container can use the same files
   to show the library code you step into.

The copied files are for reading: they are what the container has, including compiled
`.so` extensions that only Linux can load (basedpyright only reads their stubs and source).

### Which service

The editor copies from the project's **Python service**:

- the one named in `.untitled/project.json` — `{"docker": {"service": "web"}}` — or in the
  `docker.service` setting;
- else the only service that builds an image (`build:`) or uses a Python image
  (`python:3.12-slim` …);
- else it asks once (*Which service runs the project's Python?*) and remembers your answer
  for the project.

The image must exist: build or start the service once first (`docker compose build web`,
or from the Docker pane). If the service is **running** its own image, the copy comes from
that running container; otherwise a temporary container is created from the image (never
started) and removed again.

### Keeping the copy up to date

The copy is a snapshot. It has to be refreshed when the container's packages change:

- **After a rebuild (new image)** — done for you. When the project opens, when the window
  comes back to the front (at most every `docker.python_packages_check_s` seconds) and after
  a rebuild from the Docker pane, the editor compares the service's image id with the one
  the copy came from (`docker image inspect`, a fraction of a second). A new image is copied
  again by itself (`docker.python_packages_auto_refresh`, on by default; once you copied
  for a project). Going back to an image copied before reuses that copy without copying.
  With auto refresh off the status bar says *the image changed — container packages are
  stale; click to copy them again*.
- **After `pip install` into a running container** (no rebuild — the image id does not
  change, so nothing notices): run **Docker: Refresh Container Python Packages** yourself.
  It copies from the running container, so the new package is included.

Until you refresh, the editor works with the old packages: a newly installed package shows
as an unresolved import, an upgraded one shows its old functions and signatures, a removed
one still resolves. The *Language Servers* tab (status bar → LSP field → *Language
Servers…*) shows what is in use:

```
container packages: web @ image 36b42da15077, copied 2026-11-28 22:41 (5001 files, 53.5 MB)
  container Python 3.12.16 on Linux
  extraPaths: C:\Users\me\AppData\Local\Untitled3000\Cache\docker-sitepackages\…\0
  cache folder: C:\Users\me\AppData\Local\Untitled3000\Cache\docker-sitepackages\…
```

or, after a rebuild with auto refresh off,
`stale — the image changed (now 9f00ba11aa22): run Docker: Refresh Container Python Packages`.

### The hint

In a compose project **without a local `.venv`** whose imports do not resolve, the status
bar says once: *Imports unresolved: this project's packages live in its Docker image —
click to copy them for code intelligence*. Clicking it starts the first copy; ignoring it
copies nothing. It is shown once per project (`docker.python_packages_hint` turns it off).

### A local `.venv` as well

basedpyright looks in the copied folders **before** the interpreter's own site-packages, so
a host `.venv` does not shadow the container's packages: the container's version of Django
wins. Packages that exist only in the `.venv` (your linters, test tools) still resolve.

### Python version and platform

basedpyright analyses your code for the Python version and platform of the interpreter it
uses on your side (on Windows: platform `Windows`, so `os.getuid()` or `fcntl` may be
flagged). Editor settings cannot change that — only a configuration file can. The
*Language Servers* tab shows the container's values and, when they differ, the lines to
add, e.g. in `pyproject.toml`:

```toml
[tool.basedpyright]
pythonVersion = "3.12"
pythonPlatform = "Linux"
```

With such a section basedpyright takes its options from the file (e.g. `typeCheckingMode`
— set it there too if you changed it in the editor); the container packages keep working.

### Disk space, where the cache lives, clearing it

A copy takes about as much space as the packages in the container — 50–100 MB for a small
Django app, a few hundred MB for a big stack. Per project the editor keeps one copy per
image version, at most `docker.python_packages_keep` (default 2: the current image and the
previous one, so switching branches back and forth does not copy every time); older ones
are deleted after each copy.

The cache is a folder per project under:

| System | Folder |
|---|---|
| Windows (also for projects inside WSL) | `%LOCALAPPDATA%\Untitled3000\Cache\docker-sitepackages` |
| Linux | `~/.cache/Untitled3000/docker-sitepackages` |
| macOS | `~/Library/Caches/Untitled3000/docker-sitepackages` |

**Docker: Clear Container Python Packages** deletes the current project's copies (and
stops using them until you copy again). Deleting the whole `docker-sitepackages` folder by
hand (with the editor closed) is safe too: nothing in it is needed — it is rebuilt by the
next refresh.

### Container packages for projects inside WSL

For a project in `\\wsl.localhost\<distro>\…` docker runs **inside the distribution**
(Docker Desktop's WSL integration, or an engine installed there), like git. The packages
come back through `wsl.exe` and are stored in the **Windows** cache, because the language
servers run on Windows. If `docker` is missing in the distribution, turn on Docker
Desktop → Settings → Resources → WSL integration for it.

### Settings

| Setting | Default | |
|---|---|---|
| `docker.service` | `""` | the Python service (also `"docker": {"service": …}` in `.untitled/project.json`) |
| `docker.python_packages_auto_refresh` | `true` | copy again by itself when the image changes (after your first copy) |
| `docker.python_packages_keep` | `2` | copies (image versions) kept per project |
| `docker.python_packages_hint` | `true` | the one-time hint for unresolved imports |
| `docker.python_packages_check_s` | `30` | how often to check the image when the window comes back to the front |

See also [Code intelligence](language-servers.md) and [Projects inside WSL](wsl.md).
