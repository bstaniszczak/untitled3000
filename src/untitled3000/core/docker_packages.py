r"""Container Python packages for the language server — the pure part (no wx, no I/O
beyond what a caller passes in).

A compose project whose dependencies live only in its image leaves basedpyright on the host
with unresolved imports. Docker support copies the container's ``site-packages`` (and other
``sys.path`` folders that are neither the standard library nor bind-mounted project code)
into a per-image cache and gives basedpyright those folders as ``extraPaths`` (ROADMAP M10,
option (a)). This module decides *what*:

* :data:`DISCOVER_SCRIPT` — run with the service's ``python`` (``compose exec`` /
  ``compose run``), prints the interpreter facts as JSON (:func:`parse_facts` →
  :class:`InterpreterFacts`); its arguments are the service's bind-mount targets, so the
  file counts skip project code.
* :func:`package_roots` — the ``sys.path`` folders to copy (:class:`RootFacts`).
* :func:`pick_service` / :func:`image_ref` — which compose service is the project's Python
  service and the name of its image.
* the cache layout — ``<user cache>/docker-sitepackages/<project key>/<copy>/`` with a
  :class:`Manifest` per copy (``manifest.json``, written last = the copy is complete) and a
  :class:`ProjectState` per project (``project.json``: consent, hint shown, chosen service);
  :func:`choose_active`, :func:`prune_plan`;
* :func:`lsp_overlay` — the settings overlay for basedpyright
  (:meth:`~untitled3000.services.lsp.manager.LspManager.set_overlay`);
* :func:`local_path` — a container path (``/usr/local/lib/python3.12/site-packages/django/
  http/response.py``) → the cached copy (the debugger shows library sources with it);
* :func:`tar_target` — which members of the ``docker cp … -`` archive are written and where
  (``__pycache__`` / ``*.pyc`` and names Windows cannot store are skipped).

Paths inside the container are POSIX paths (``/…``) on every host; cache paths are host
paths. For a project inside WSL the docker CLI runs in the distribution but the language
servers run on Windows, so the cache is the Windows user cache (docs/dev/docker.md).
"""

from __future__ import annotations

import json
import posixpath
import re
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from untitled3000.core.docker import ComposeProject, ComposeService
from untitled3000.core.paths import path_key

CACHE_DIR_NAME = "docker-sitepackages"
MANIFEST_FILE = "manifest.json"
PROJECT_FILE = "project.json"
PARTIAL_SUFFIX = ".partial"  # a copy being written (renamed when complete)
MANIFEST_VERSION = 1
OVERLAY_NAME = "docker"  # LspManager.set_overlay name

# Runs with the container's interpreter (Python ≥ 3.6): no f-strings with "=", no walrus.
# argv = bind-mount targets (skipped when counting files).
DISCOVER_SCRIPT = r"""
import json, os, platform, site, sys, sysconfig
ex = [os.path.normpath(a) for a in sys.argv[1:]]
def under(p, r):
    r = r.rstrip('/') or '/'
    return p == r or p.startswith(r if r == '/' else r + '/')
paths = sysconfig.get_paths()
std = [os.path.normpath(paths[k]) for k in ('stdlib', 'platstdlib') if paths.get(k)]
sites = []
try:
    sites += site.getsitepackages()
except Exception:
    pass
try:
    if site.ENABLE_USER_SITE:
        sites.append(site.getusersitepackages())
except Exception:
    pass
sites += [paths.get('purelib') or '', paths.get('platlib') or '']
sites = [os.path.normpath(s) for s in sites if s]
out = []
for p in sys.path:
    if not p or not os.path.isdir(p):
        continue
    p = os.path.normpath(os.path.abspath(p))
    r = os.path.realpath(p)
    ent = {'path': p, 'real': r}
    mounted = any(under(p, e) or under(r, e) for e in ex)
    lib = p in sites or r in sites or not any(under(p, s) for s in std)
    if lib and not mounted:
        n = b = 0
        for d, dirs, files in os.walk(r):
            dirs[:] = [x for x in dirs if x != '__pycache__']
            for f in files:
                if f.endswith(('.pyc', '.pyo')):
                    continue
                n += 1
                try:
                    b += os.lstat(os.path.join(d, f)).st_size
                except OSError:
                    pass
        ent['files'] = n
        ent['bytes'] = b
    out.append(ent)
print(json.dumps({'version': list(sys.version_info[:3]), 'version_text': sys.version,
    'platform': sys.platform, 'machine': platform.machine(), 'executable': sys.executable,
    'prefix': sys.prefix, 'stdlib': std, 'site': sites, 'entries': out}))
"""


class PackagesError(ValueError):
    """Something about the container's interpreter or the cache could not be understood."""


# ------------------------------------------------------------------------- interpreter facts
@dataclass(frozen=True, slots=True)
class PathEntry:
    path: str  # as on sys.path (normalised, absolute)
    real: str  # os.path.realpath inside the container
    files: int | None = None  # files to copy (no __pycache__ / *.pyc); None = not counted
    bytes: int | None = None


@dataclass(frozen=True, slots=True)
class InterpreterFacts:
    version: tuple[int, ...]
    version_text: str = ""
    platform: str = "linux"  # sys.platform
    machine: str = ""
    executable: str = ""
    prefix: str = ""
    stdlib: tuple[str, ...] = ()
    site: tuple[str, ...] = ()  # site-packages / dist-packages folders
    entries: tuple[PathEntry, ...] = ()  # sys.path folders that exist

    @property
    def version_str(self) -> str:
        return ".".join(str(v) for v in self.version)

    @property
    def short_version(self) -> str:
        return ".".join(str(v) for v in self.version[:2])


def _strs(v: Any) -> tuple[str, ...]:
    return tuple(str(x) for x in v) if isinstance(v, list) else ()


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def parse_facts(text: str | bytes) -> InterpreterFacts:
    """The output of :data:`DISCOVER_SCRIPT` (its last JSON line; an entrypoint may print
    before it) → :class:`InterpreterFacts`."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    line = next((ln for ln in reversed(text.splitlines()) if ln.strip().startswith("{")), "")
    if not line:
        raise PackagesError("the container's python printed no interpreter information")
    try:
        data = json.loads(line)
    except ValueError as e:
        raise PackagesError(f"the container's python printed something else ({e})") from None
    if not isinstance(data, dict) or not isinstance(data.get("version"), list):
        raise PackagesError("the container's python printed something else")
    entries: list[PathEntry] = []
    for e in data.get("entries") or ():
        if isinstance(e, dict) and isinstance(e.get("path"), str) and e["path"].startswith("/"):
            entries.append(
                PathEntry(
                    posixpath.normpath(e["path"]),
                    posixpath.normpath(str(e.get("real") or e["path"])),
                    _int(e.get("files")),
                    _int(e.get("bytes")),
                )
            )
    return InterpreterFacts(
        version=tuple(int(v) for v in data["version"] if isinstance(v, int)),
        version_text=str(data.get("version_text") or ""),
        platform=str(data.get("platform") or "linux"),
        machine=str(data.get("machine") or ""),
        executable=str(data.get("executable") or ""),
        prefix=str(data.get("prefix") or ""),
        stdlib=tuple(posixpath.normpath(s) for s in _strs(data.get("stdlib"))),
        site=tuple(posixpath.normpath(s) for s in _strs(data.get("site"))),
        entries=tuple(entries),
    )


def under(path: str, root: str) -> bool:
    """POSIX ``path`` is ``root`` or inside it (container paths)."""
    path, root = posixpath.normpath(path), posixpath.normpath(root)
    if root == "/":
        return path.startswith("/")
    return path == root or path.startswith(root + "/")


@dataclass(frozen=True, slots=True)
class RootFacts:
    """One folder to copy: ``path`` as on ``sys.path``, ``real`` its resolved path (what is
    copied), with the file count / size the discovery measured (``None`` = unknown)."""

    path: str
    real: str
    files: int | None = None
    bytes: int | None = None


def package_roots(facts: InterpreterFacts, mount_targets: Iterable[str] = ()) -> list[RootFacts]:
    """The ``sys.path`` folders whose packages the language server needs: site-packages /
    dist-packages and any other folder outside the standard library, minus folders under a
    bind mount (the project's own code, which the editor has locally) and zip files (they
    are not folders). Duplicates (same real path) are dropped, ``sys.path`` order kept."""
    mounts = [posixpath.normpath(t) for t in mount_targets if t.startswith("/")]
    sites = set(facts.site)
    out: list[RootFacts] = []
    seen: set[str] = set()
    for e in facts.entries:
        if e.path.endswith(".zip"):
            continue  # python3XY.zip: the standard library as a file (the script skips files)
        if any(under(e.path, m) or under(e.real, m) for m in mounts):
            continue
        is_site = e.path in sites or e.real in sites
        if not is_site and any(under(e.path, s) or under(e.real, s) for s in facts.stdlib):
            continue  # the standard library: basedpyright has typeshed for it
        if e.real in seen:
            continue
        seen.add(e.real)
        out.append(RootFacts(e.path, e.real, e.files, e.bytes))
    return out


def total_size(roots: Iterable[RootFacts]) -> tuple[int | None, int | None]:
    """(files, bytes) of all roots, ``None`` when any root was not counted."""
    files = bytes_ = 0
    for r in roots:
        if r.files is None or r.bytes is None:
            return None, None
        files += r.files
        bytes_ += r.bytes
    return files, bytes_


def platform_label(sys_platform: str) -> str:
    """``sys.platform`` → basedpyright's ``pythonPlatform`` spelling."""
    if sys_platform.startswith("linux"):
        return "Linux"
    if sys_platform == "darwin":
        return "Darwin"
    if sys_platform in ("win32", "cygwin"):
        return "Windows"
    return sys_platform or "Linux"


# --------------------------------------------------------------------------------- services
_PYTHON_IMAGE = re.compile(r"(^|[/_.-])(python|pypy)", re.IGNORECASE)


def looks_like_python(service: ComposeService) -> bool:
    """A service built from a Dockerfile, or from an image whose name says Python
    (``python:3.12-slim``, ``ghcr.io/x/python-base``, ``pypy:3``)."""
    if service.build:
        return True
    name = service.image.split("@", 1)[0].rsplit(":", 1)[0] if service.image else ""
    return bool(_PYTHON_IMAGE.search(name.rsplit("/", 1)[-1]))


@dataclass(frozen=True, slots=True)
class ServicePick:
    service: str | None  # the Python service, None = ask among ``candidates`` / none
    candidates: tuple[str, ...] = ()
    problem: str = ""  # why there is none (for the status / details)


def pick_service(project: ComposeProject, configured: str | None = None) -> ServicePick:
    """The configured service (``.untitled/project.json`` ``"docker": {"service": …}``, the
    ``docker.service`` setting or the one the user picked before), else the single service
    with a build section or a Python image, else the candidates to ask about."""
    names = project.service_names
    if configured:
        if configured in names:
            return ServicePick(configured)
        return ServicePick(None, tuple(names), f"service {configured!r} is not in the compose file")
    python = tuple(s.name for s in project.services if looks_like_python(s))
    if len(python) == 1:
        return ServicePick(python[0])
    if python:
        return ServicePick(None, python)
    if not names:
        return ServicePick(None, (), "the compose file has no services")
    return ServicePick(None, tuple(names), "no service builds an image or uses a Python image")


def image_ref(project: ComposeProject, service: ComposeService) -> str:
    """The image compose runs for ``service``: its ``image`` (also the tag of a build), else
    compose's default name for a built image, ``<project>-<service>``."""
    if service.image:
        return service.image
    return f"{project.name}-{service.name}"


# ------------------------------------------------------------------------------ cache layout
def project_key(root: str | Any) -> str:
    """Stable folder name for a project: every spelling of the same folder (case on
    Windows, ``\\wsl$`` vs ``\\wsl.localhost``) gives the same key."""
    import hashlib  # ~10 ms (OpenSSL): not at import time

    return hashlib.sha256(path_key(root).encode("utf-8")).hexdigest()[:16]


def image_key(image_id: str) -> str:
    """``sha256:36b42da15077…`` → ``36b42da15077`` (12 hex digits, like ``docker images``)."""
    return image_id.split(":", 1)[-1][:12] or "unknown"


def copy_dir_name(image_id: str, existing: Iterable[str]) -> str:
    """A new copy's folder: the image key, or ``<key>-2``, ``-3`` … when that image was
    copied before (a manual refresh). Short on purpose: Windows paths are limited."""
    taken = {n.removesuffix(PARTIAL_SUFFIX) for n in existing}
    base = image_key(image_id)
    if base not in taken:
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


@dataclass(frozen=True, slots=True)
class CopiedRoot:
    container: str  # the folder as on the container's sys.path
    real: str  # its resolved path (what was copied)
    dir: str  # sub-folder of the copy ("0", "1" …)
    files: int = 0
    bytes: int = 0


@dataclass(frozen=True, slots=True)
class Manifest:
    """``manifest.json`` of one copy (written last: a copy without it is incomplete)."""

    service: str
    image_id: str
    image_ref: str = ""
    source: str = ""  # "image" or "container <name>" (a running container: pip installs too)
    python: str = ""  # "3.12.16"
    platform: str = "linux"  # sys.platform
    roots: tuple[CopiedRoot, ...] = ()
    copied_at: float = 0.0  # time.time()
    skipped: int = 0  # archive members not written (links, names Windows cannot store)
    name: str = ""  # the copy's folder name (not stored; filled in when read)

    @property
    def files(self) -> int:
        return sum(r.files for r in self.roots)

    @property
    def bytes(self) -> int:
        return sum(r.bytes for r in self.roots)

    def to_json(self) -> dict[str, Any]:
        return {
            "version": MANIFEST_VERSION,
            "service": self.service,
            "image_id": self.image_id,
            "image_ref": self.image_ref,
            "source": self.source,
            "python": self.python,
            "platform": self.platform,
            "roots": [
                {
                    "container": r.container,
                    "real": r.real,
                    "dir": r.dir,
                    "files": r.files,
                    "bytes": r.bytes,
                }
                for r in self.roots
            ],
            "copied_at": self.copied_at,
            "skipped": self.skipped,
        }

    @classmethod
    def from_json(cls, data: Any, name: str = "") -> Manifest:
        if not isinstance(data, dict) or data.get("version") != MANIFEST_VERSION:
            raise PackagesError("unknown manifest version")
        roots: list[CopiedRoot] = []
        for r in data.get("roots") or ():
            if not isinstance(r, dict) or not isinstance(r.get("container"), str):
                continue
            d = str(r.get("dir") or "")
            if not d or "/" in d or "\\" in d or d in (".", ".."):
                raise PackagesError(f"bad copy folder {d!r}")
            roots.append(
                CopiedRoot(
                    posixpath.normpath(r["container"]),
                    posixpath.normpath(str(r.get("real") or r["container"])),
                    d,
                    _int(r.get("files")) or 0,
                    _int(r.get("bytes")) or 0,
                )
            )
        copied = data.get("copied_at")
        return cls(
            service=str(data.get("service") or ""),
            image_id=str(data.get("image_id") or ""),
            image_ref=str(data.get("image_ref") or ""),
            source=str(data.get("source") or ""),
            python=str(data.get("python") or ""),
            platform=str(data.get("platform") or "linux"),
            roots=tuple(roots),
            copied_at=float(copied) if isinstance(copied, int | float) else 0.0,
            skipped=_int(data.get("skipped")) or 0,
            name=name,
        )


@dataclass(frozen=True, slots=True)
class ProjectState:
    """``project.json`` in the project's cache folder."""

    root: str = ""  # the project folder (for people looking into the cache)
    enabled: bool = False  # the user asked for a copy once (consent for automatic refreshes)
    # the user does not want the offer (Clear, or Docker: Stop Offering…); the old "hinted"
    # key (set when the transient hint fired, even unseen) is ignored on purpose
    dismissed: bool = False
    service: str = ""  # the service the user picked (when several qualify)

    def to_json(self) -> dict[str, Any]:
        return {
            "root": self.root,
            "enabled": self.enabled,
            "dismissed": self.dismissed,
            "service": self.service,
        }

    @classmethod
    def from_json(cls, data: Any) -> ProjectState:
        if not isinstance(data, dict):
            return cls()
        return cls(
            root=str(data.get("root") or ""),
            enabled=bool(data.get("enabled")),
            dismissed=bool(data.get("dismissed")),
            service=str(data.get("service") or ""),
        )

    def with_(self, **kw: Any) -> ProjectState:
        return replace(self, **kw)


def choose_active(manifests: Iterable[Manifest], image_id: str | None = None) -> Manifest | None:
    """The copy basedpyright should use: the newest one of ``image_id`` (the service's
    current image), or the newest one at all when the image is unknown (engine down)."""
    ms = [m for m in manifests if image_id is None or m.image_id == image_id]
    return max(ms, key=lambda m: (m.copied_at, m.name), default=None)


@dataclass(frozen=True, slots=True)
class CacheEntry:
    name: str  # folder name in the project's cache folder
    manifest: Manifest | None  # None = incomplete / unreadable
    mtime: float = 0.0


def prune_plan(
    entries: Sequence[CacheEntry],
    keep: int,
    *,
    protect: Iterable[str] = (),
    now: float | None = None,
    partial_grace: float = 3600.0,
) -> list[str]:
    """Folders to delete: older copies of an image that has a newer one, every image beyond
    the ``keep`` newest (≥ 1), incomplete copies and leftovers of interrupted copies
    (``*.partial`` older than ``partial_grace`` seconds — a younger one may still be
    written). ``protect`` (the copy in use) is never deleted."""
    keep = max(1, int(keep))
    now = time.time() if now is None else now
    protected = set(protect)
    doomed: list[str] = []
    newest: dict[str, CacheEntry] = {}
    for e in entries:
        if e.name.endswith(PARTIAL_SUFFIX):
            if now - e.mtime > partial_grace:
                doomed.append(e.name)
            continue
        m = e.manifest
        if m is None:
            doomed.append(e.name)
            continue
        best = newest.get(m.image_id)
        if best is None or (m.copied_at, m.name) > (best.manifest.copied_at, best.name):  # type: ignore[union-attr]
            if best is not None:
                doomed.append(best.name)
            newest[m.image_id] = e
        else:
            doomed.append(e.name)
    by_time = sorted(newest.values(), key=lambda e: e.manifest.copied_at, reverse=True)  # type: ignore[union-attr]
    doomed += [e.name for e in by_time[keep:]]
    return [n for n in doomed if n not in protected]


# ---------------------------------------------------------------------------- using a copy
def root_dirs(copy_dir: Path, manifest: Manifest) -> list[Path]:
    return [copy_dir / r.dir for r in manifest.roots]


def lsp_overlay(copy_dir: Path, manifest: Manifest) -> dict[str, Any]:
    """The settings overlay that points basedpyright at a copy: its folders as
    ``basedpyright.analysis.extraPaths`` (searched before the interpreter's own
    site-packages, so a host ``.venv`` does not shadow the container's packages).

    ``pythonVersion`` / ``pythonPlatform`` cannot be set this way — basedpyright reads them
    only from a configuration file or the interpreter (docs/user/docker.md says how)."""
    return {
        "basedpyright": {
            "analysis": {"extraPaths": [str(p) for p in root_dirs(copy_dir, manifest)]}
        }
    }


def local_path(copy_dir: Path, manifest: Manifest, container_path: str) -> Path | None:
    """The cached copy of a file (or folder) inside the container, ``None`` when no copied
    root covers it. Both spellings of a root (``sys.path`` and resolved) are accepted; the
    most specific root wins. Does not check that the file exists (``*.pyc`` were skipped)."""
    if not container_path.startswith("/"):
        return None
    p = posixpath.normpath(container_path)
    best: tuple[int, CopiedRoot, str] | None = None
    for r in manifest.roots:
        for base in {r.container, r.real}:
            if under(p, base) and (best is None or len(base) > best[0]):
                best = (len(base), r, base)
    if best is None:
        return None
    _, root, base = best
    rest = p[len(base) :].lstrip("/") if p != base else ""
    out = copy_dir / root.dir
    return out.joinpath(*rest.split("/")) if rest else out


# ------------------------------------------------------------------------------- the hint
MISSING_IMPORT_CODES = frozenset({"reportMissingImports", "reportMissingModuleSource"})


def wants_hint(
    *,
    has_compose: bool,
    has_venv: bool,
    state: ProjectState,
    has_copy: bool,
    codes: Iterable[str],
    enabled: bool = True,
) -> bool:
    """Offer to copy the container's packages: a compose project without a local virtual
    environment, without a copy, not dismissed, with an unresolved import (basedpyright's
    ``reportMissingImports`` / ``reportMissingModuleSource``)."""
    if not enabled or not has_compose or has_venv or has_copy or state.enabled or state.dismissed:
        return False
    return any(c in MISSING_IMPORT_CODES for c in codes)


# ---------------------------------------------------------------------------- the archive
_WIN_BAD = re.compile(r'[<>:"\\|?*\x00-\x1f]')
_WIN_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?$", re.IGNORECASE)
SKIP_DIRS = frozenset({"__pycache__"})
SKIP_SUFFIXES = (".pyc", ".pyo")


def windows_safe(part: str) -> bool:
    """A file / folder name Windows can store (no ``<>:"\\|?*``, control characters, device
    names such as ``nul.txt``, trailing dots or spaces)."""
    return bool(part) and not (
        _WIN_BAD.search(part) or _WIN_RESERVED.match(part) or part[-1] in ". "
    )


def tar_target(name: str, *, windows: bool, strip: int = 1) -> tuple[str, ...] | None:
    """Where an archive member goes, as path parts relative to the root's copy folder, or
    ``None`` to skip it: ``__pycache__`` folders and ``*.pyc`` / ``*.pyo`` (basedpyright
    reads sources and stubs only), names escaping the folder (``..``, absolute), and on
    Windows names it cannot store. ``strip`` leading parts are dropped (``docker cp
    <ctr>:/x/site-packages -`` puts everything under ``site-packages/``); the stripped
    member itself gives ``()``."""
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
    if name.startswith("/") or ".." in parts:
        return None
    if len(parts) < strip:
        return None
    rest = tuple(parts[strip:])
    if any(p in SKIP_DIRS for p in rest) or (rest and rest[-1].endswith(SKIP_SUFFIXES)):
        return None
    if windows and not all(windows_safe(p) for p in rest):
        return None
    return rest


# ------------------------------------------------------------------------------ describing
def human_size(n: int) -> str:
    if n < 1000 * 1000:
        return f"{n / 1000:.0f} kB"
    if n < 1000 * 1000 * 1000:
        return f"{n / 1e6:.1f} MB"
    return f"{n / 1e9:.2f} GB"


def when(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "?"


@dataclass(frozen=True, slots=True)
class PackagesStatus:
    """What the Language Servers details tab says about a project's container packages."""

    service: str = ""
    active: Manifest | None = None
    copy_dir: Path | None = None
    current_image: str | None = None  # None = not checked / engine not reachable
    copying: str = ""  # progress text while a copy runs
    problem: str = ""  # last failure
    enabled: bool = False
    host_python: str = ""  # "3.13" — the interpreter basedpyright analyses with, if known
    host_platform: str = ""  # "Windows" / "Linux" / "Darwin" — the editor's platform
    extra: tuple[str, ...] = field(default_factory=tuple)

    @property
    def stale(self) -> bool:
        return (
            self.active is not None
            and self.current_image is not None
            and self.active.image_id != self.current_image
        )


def config_snippet(m: Manifest, *, host_python: str = "", host_platform: str = "") -> str:
    """``pythonVersion = "3.12"; pythonPlatform = "Linux"`` — the basedpyright options that
    differ between the container and the editor's side ("" = nothing to change; an unknown
    ``host_python`` counts as different). Only a configuration file can set them; editor
    settings cannot."""
    short = ".".join(m.python.split(".")[:2])
    plat = platform_label(m.platform)
    parts: list[str] = []
    if short and host_python != short:
        parts.append(f'pythonVersion = "{short}"')
    if host_platform and host_platform != plat:
        parts.append(f'pythonPlatform = "{plat}"')
    return "; ".join(parts)


def status_lines(st: PackagesStatus, *, refresh_command: str) -> list[str]:
    """Lines for the Language Servers details tab."""
    out: list[str] = []
    m = st.active
    if m is None:
        if st.copying:
            out.append(f"container packages: {st.copying}")
        elif st.problem:
            out.append(f"container packages: not copied — {st.problem}")
        else:
            out.append(f"container packages: not copied — run {refresh_command}")
        return out
    head = (
        f"container packages: {m.service} @ image {image_key(m.image_id)}, copied "
        f"{when(m.copied_at)} ({m.files} files, {human_size(m.bytes)}"
        + (f", from {m.source}" if m.source and m.source != "image" else "")
        + ")"
    )
    out.append(head)
    if st.copying:
        out.append(f"  refreshing: {st.copying}")
    elif st.stale:
        out.append(
            f"  stale — the image changed (now {image_key(st.current_image or '')}): "
            f"run {refresh_command}"
        )
    if st.problem:
        out.append(f"  last refresh failed: {st.problem}")
    out.append(f"  container Python {m.python} on {platform_label(m.platform)}")
    snippet = config_snippet(m, host_python=st.host_python, host_platform=st.host_platform)
    if snippet:
        out.append(
            "  basedpyright analyses for the editor's Python / platform; to match the "
            f"container add to [tool.basedpyright] in pyproject.toml: {snippet}"
        )
    if st.copy_dir is not None:
        out.extend(f"  extraPaths: {p}" for p in root_dirs(st.copy_dir, m))
    out.extend(st.extra)
    return out


COPY_LABEL = "Copy Python packages for code intelligence"


@dataclass(frozen=True, slots=True)
class PaneLine:
    """The container packages line of the Docker pane: its text and its button."""

    text: str
    button: str  # COPY_LABEL / "Refresh Python Packages" / "Cancel Copying"
    copying: bool = False


def pane_line(st: PackagesStatus, *, unresolved: bool = False) -> PaneLine:
    """What the Docker pane shows about the copy: the progress while copying, the copy in
    use (stale or not), the last failure, or that nothing is copied (``unresolved``: the
    language server reported unresolved imports)."""
    m = st.active
    if st.copying:
        return PaneLine(f"Python packages: copying {st.copying}", "Cancel Copying", True)
    if m is not None:
        text = (
            f"Python packages of {m.service} copied {when(m.copied_at)} ({m.files} files, "
            f"{human_size(m.bytes)}) — the language server uses them"
        )
        if st.stale:
            text += "; stale: the image changed"
        if st.problem:
            text += f"; last refresh failed: {st.problem}"
        return PaneLine(text, "Refresh Python Packages")
    if st.problem:
        return PaneLine(f"Python packages: copying failed — {st.problem}", COPY_LABEL)
    if unresolved:
        return PaneLine(
            "Imports unresolved: the project's Python packages live in the image. Copy them so "
            "the language server (and go to definition) sees them.",
            COPY_LABEL,
        )
    return PaneLine(
        "Python packages: not copied — imports from the image do not resolve in the editor",
        COPY_LABEL,
    )


def removed_message(service: str, size: int) -> str:
    """What *Docker: Clear Container Python Packages* says."""
    of = f" of {service}" if service else ""
    return (
        f"Removed the copied Python packages{of} ({human_size(size)}); the language server "
        "no longer uses them"
    )
