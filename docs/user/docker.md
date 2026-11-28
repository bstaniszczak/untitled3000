# Docker

Untitled 3000 works with projects that run in **docker compose**: a pane with the
project's services and their containers, live logs, a shell inside a container, and tests
or any command run in a container — for projects on Windows, inside WSL, on Linux and on
macOS. Everything goes through the `docker` / `docker compose` command line you already use;
the editor never installs, starts or reconfigures Docker by itself.

What you need: Docker with **Compose v2** (`docker compose version` answers) — Docker
Desktop on Windows and macOS, Docker Engine (with the `docker-compose-plugin`) or Docker
Desktop on Linux — and a compose file in the project folder (`compose.yaml`, `compose.yml`,
`docker-compose.yaml` or `docker-compose.yml`). Compose files are highlighted as YAML,
Dockerfiles (`Dockerfile`, `Containerfile`, `Dockerfile.dev`, `*.dockerfile`) as Dockerfiles.

Nothing Docker-related runs when the editor starts: Docker is checked the first time you
show the Docker pane or run a *Docker:* command, so a stopped or missing engine never slows
the editor down.

## The Docker pane

*Docker: Toggle Docker Pane* (Docker menu ▸ Docker Pane) shows the project's services:

| Column | Shows |
|---|---|
| Service | the compose service (a container of a service that is no longer in the compose file is marked so) |
| State | `running`, `exited (137)`, `running 1/2` (replicas), `not created` … — green when running, red when something is wrong (unhealthy, restarting, exited with an error), grey when stopped |
| Health | `healthy` / `unhealthy` / `starting` for services with a health check |
| Ports | published ports, e.g. `127.0.0.1:8000→8000` |
| Containers | the container names |

While the pane is visible it follows `docker compose events`, so a container started or
stopped elsewhere (a terminal, Docker Desktop) shows up within a moment. Hiding the pane or
switching to another project stops following (setting `docker.live`).

**Actions** — buttons above the list act on the selected service, **All ▾** on every
service; the same in the right-click menu of a service and as commands:

| Button | Runs | Command |
|---|---|---|
| Start | `docker compose up -d <service>` (creates missing containers) | `docker.start_service`, `docker.start_all` |
| Stop | `docker compose stop <service>` | `docker.stop_service`, `docker.stop_all` |
| Restart | `docker compose restart <service>` | `docker.restart_service`, `docker.restart_all` |
| Rebuild | `docker compose up -d --build <service>` (services with a `build:` section) | `docker.rebuild_service`, `docker.rebuild_all` |
| Pull | `docker compose pull --ignore-buildable <service>` | `docker.pull_service`, `docker.pull_all` |
| Logs | live logs (below) | `docker.show_logs` |
| Shell | a shell in the container (below) | `docker.open_shell` |
| Refresh | check Docker again and reload | `docker.refresh` |

An action's output goes to the **Output** tab below the list (`$ docker compose …`, then
docker's own progress, then *✔ done* or *✖ failed (exit code N)*). **Cancel**
(`docker.cancel_operation`) stops a long build or pull; what docker already did stays done.
One action runs at a time per project.

## Logs

Double-click a service (or **Logs**, or *Docker: Show Logs…*) for a log tab next to Output:
the last 500 lines (`docker.log_tail`), then new lines as they come
(`docker compose logs -f`). Colours are removed; a tab keeps at most `docker.max_lines`
lines. The tab scrolls with new output while you are at its end. Closing the tab ends the
stream; after a project switch the text stays and the tab says *stopped* — Logs again
restarts it.

## A shell in a container

**Shell** in the pane, or *Docker: Open Shell…* (pick the service), opens a terminal tab
running

```
docker compose exec -w <folder> <service> bash      (sh when the image has no bash)
```

- `<folder>` is **the folder of the file you are editing, as seen inside the container** —
  through the service's bind mounts (`.:/app` → `D:\proj\catalog` is `/app/catalog`). When
  no bind mount covers it: the service's `working_dir`.
- A service that is not running gets a new container instead
  (`docker compose run --rm …`, removed when you exit); setting `docker.run_mode`:
  `"auto"` (default), `"exec"`, `"run"`.

The same is available as a terminal profile, **Compose Shell** (`compose`), in
*Terminal: New Terminal…*. Configure it next to the other profiles:

```jsonc
"terminal": {
  "profiles": {
    "compose": { "service": "web" },                                    // always this service
    "django_shell": { "name": "Django shell", "kind": "compose",
                      "args": ["python", "manage.py", "shell"] }        // a command instead of the shell
  }
}
```

The profile's `env` goes into the container (`docker compose exec -e NAME=value`).

**The project's default service** — used by the compose profile, *Run Tests* and as the
first choice in the pickers — goes into `.untitled/project.json`:

```jsonc
{
  "docker": {
    "service": "web",                       // the default service
    "test_command": "pytest -q",            // what Docker: Run Tests in Container runs
    "compose_files": ["compose.yaml", "compose.dev.yaml"],  // instead of compose's own choice
    "profiles": ["dev"]                     // compose profiles to enable
  }
}
```

Without `service`: the only service, else the first running one, else the first one.

## Running tests and commands in a container

- *Docker: Run Tests in Container* (`docker.run_tests`) — runs `pytest` (or the project's
  `test_command`, else the setting `docker.test_command`) in the default service, in the
  project folder as seen in the container, in a new terminal tab.
- *Docker: Run Command in Service…* (`docker.run_in_service`, also in a service's
  right-click menu) — pick the service, type a command (`python manage.py migrate`,
  `pytest tests/test_pricing.py -x` …; quoting as in a Linux shell); recent commands are
  offered again.

Both use `docker compose exec` when the service runs and `docker compose run --rm` when it
does not; the tab stays open after the command ends so you can read its output.

## Projects inside WSL

For a project inside WSL (`\\wsl.localhost\<distro>\…`) every docker command runs **inside
that distribution** (`wsl.exe -d <distro> … docker …`) — the distribution's own docker, its
contexts and its `docker` group, with the project's Linux paths. Shells and commands in
containers start from the distribution too. With Docker Desktop this needs its **WSL
integration** for the distribution: *Docker Desktop ▸ Settings ▸ Resources ▸ WSL integration*
▸ turn the distribution on ▸ *Apply & restart*. A Docker Engine installed inside the
distribution works the same way (start it there: `sudo service docker start`). The setting
`docker.docker_path` does not apply to WSL projects.

## Troubleshooting

The pane says what is missing instead of showing the list:

| The pane says | What to do |
|---|---|
| *This project has no compose file.* | Add `compose.yaml` (or one of the other names) to the project folder, or name your files in `.untitled/project.json` `"docker": {"compose_files": [...]}`. |
| *The docker command was not found.* | Install Docker Desktop (Windows / macOS) or Docker Engine (Linux). Installed while the editor was running? Restart the editor, or set `docker.docker_path` to the program (e.g. `C:/Program Files/Docker/Docker/resources/bin/docker.exe`; on macOS an editor started from the Dock does not see your shell's `PATH`: `/usr/local/bin/docker`). |
| *The docker command was not found inside WSL (Ubuntu).* | Turn on Docker Desktop's WSL integration for that distribution (above), or install Docker Engine inside it. |
| *The Docker engine is not running.* | Start Docker Desktop (or `sudo systemctl start docker` on Linux), then **Refresh**. |
| *… permission denied* | Your user may not use the Docker socket: `sudo usermod -aG docker $USER`, then log out and in (for WSL: `wsl --terminate <distro>`). |
| *docker compose (Compose v2) is missing.* | Docker Desktop includes it; with Docker Engine install `docker-compose-plugin`. The old `docker-compose` (v1) is not supported. |

Other things to check:

- **A shell tab ends at once with "service … is not running"** — `docker.run_mode` is
  `"exec"`; use `"auto"` or start the service.
- **The shell opens in `/` or the wrong folder** — the folder only maps through bind mounts
  (`volumes: - .:/app`); code copied into the image has no editor-side path, so the service's
  `working_dir` is used.
- **Logs show nothing** — the service has not printed anything in its last
  `docker.log_tail` lines yet, or its container was never created (*Start* it).
- **Slow on `D:\` with Docker Desktop** — bind mounts of Windows folders are slow in Docker
  Desktop itself; a project inside WSL is much faster.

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
