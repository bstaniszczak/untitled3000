# Docker

<!-- Other Docker sections (the Docker pane, compose terminals, language servers with the
container's packages) are added next to this one. -->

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
