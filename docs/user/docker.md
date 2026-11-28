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
