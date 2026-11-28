# Docker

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

### Projects inside WSL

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
