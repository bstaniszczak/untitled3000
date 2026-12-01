r"""Copy a compose service's Python packages into the local cache (no wx; AsyncRuntime).

The pure rules (what to copy, cache layout, manifests, pruning, path mapping) are in
:mod:`untitled3000.core.docker_packages`; this module runs the docker CLI
(:class:`~untitled3000.services.docker.cli.DockerCli`, so a WSL project's commands run
inside its distribution) and writes the files:

* :func:`current_image` — the image id of an image name (``docker image inspect``): the
  cheap "did the image change?" check;
* :func:`discover` — the interpreter facts from ``compose exec`` (service running) or
  ``compose run --rm --no-deps`` (not running);
* :func:`copy_root` — ``docker cp <container>:<folder> -`` streams a tar archive that is
  unpacked here, in a worker thread, without ``__pycache__`` / ``*.pyc`` (measured on the
  Django sample, Docker Desktop 28.4 on Windows 11: 5001 files / 53.5 MB in ≈ 3.2 s, the
  same through ``wsl.exe`` for a WSL project — ``exec … tar`` was ≈ 4.2 s, needs ``tar`` in
  the image and a running container);
* :func:`refresh` — the whole job: the service's image → its container (the running one
  when it runs that image: packages ``pip install``\ ed into it are copied too; else a
  temporary ``docker create``\ d one, removed afterwards) → discovery → copy into
  ``<copy>.partial`` → ``manifest.json`` → rename → prune old copies;
* :class:`PackagesCache` — the folder ``<user cache>/docker-sitepackages`` (blocking file
  operations: call them through ``asyncio.to_thread`` / the executor).

Cancelling the task (``future.cancel()``) kills the docker processes, removes the partial
copy and the temporary container; the previous copy stays in use.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import os
import queue
import shutil
import tarfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from untitled3000.core import docker_packages as dp
from untitled3000.core.docker_packages import (
    CopiedRoot,
    InterpreterFacts,
    Manifest,
    PackagesError,
    ProjectState,
)
from untitled3000.core.jsonstore import atomic_write_json, load_json
from untitled3000.services.docker.cli import DockerCli, DockerError

log = logging.getLogger(__name__)

IS_WINDOWS = os.name == "nt"
DISCOVER_TIMEOUT = 120.0  # compose run may have to create the network / container
CHECK_TIMEOUT = 15.0
CONTAINER_LABEL = "untitled3000.purpose=python-packages-copy"
PYTHONS = ("python3", "python")

#: ``progress(done_files, done_bytes, total_files, total_bytes)`` — from a worker thread.
type ProgressFn = Callable[[int, int, int | None, int | None], None]


def _long(path: Path | str) -> str:
    r"""``\\?\`` form on Windows so deep package trees pass the 260-character limit
    (whatever the LongPathsEnabled policy says)."""
    s = os.fspath(path)
    if not IS_WINDOWS or s.startswith("\\\\?\\"):
        return s
    s = os.path.abspath(s)
    return "\\\\?\\UNC\\" + s[2:] if s.startswith("\\\\") else "\\\\?\\" + s


def _rmtree(path: Path) -> None:
    shutil.rmtree(_long(path), ignore_errors=True)


# ================================================================================ the cache
class PackagesCache:
    """``<base>/<project key>/{project.json, <copy>/manifest.json, <copy>/<n>/…}``."""

    def __init__(self, base: Path) -> None:
        self.base = base  # <user cache>/docker-sitepackages

    def project_dir(self, root: str | os.PathLike[str]) -> Path:
        return self.base / dp.project_key(root)

    # -- project state ---------------------------------------------------------------------
    def read_state(self, root: str | os.PathLike[str]) -> ProjectState:
        return ProjectState.from_json(load_json(self.project_dir(root) / dp.PROJECT_FILE))

    def write_state(self, root: str | os.PathLike[str], state: ProjectState) -> None:
        state = state.with_(root=os.fspath(root))
        atomic_write_json(self.project_dir(root) / dp.PROJECT_FILE, state.to_json())

    # -- copies ----------------------------------------------------------------------------
    def entries(self, root: str | os.PathLike[str]) -> list[dp.CacheEntry]:
        d = self.project_dir(root)
        out: list[dp.CacheEntry] = []
        try:
            items = list(os.scandir(d))
        except OSError:
            return out
        for it in items:
            if not it.is_dir(follow_symlinks=False):
                continue
            manifest: Manifest | None = None
            if not it.name.endswith(dp.PARTIAL_SUFFIX):
                try:
                    data = json.loads(Path(it.path, dp.MANIFEST_FILE).read_text(encoding="utf-8"))
                    manifest = Manifest.from_json(data, it.name)
                except OSError, ValueError, PackagesError:
                    manifest = None
            try:
                mtime = it.stat(follow_symlinks=False).st_mtime
            except OSError:
                mtime = 0.0
            out.append(dp.CacheEntry(it.name, manifest, mtime))
        return out

    def manifests(self, root: str | os.PathLike[str]) -> list[Manifest]:
        return [e.manifest for e in self.entries(root) if e.manifest is not None]

    def copy_dir(self, root: str | os.PathLike[str], manifest: Manifest) -> Path:
        return self.project_dir(root) / manifest.name

    def active(
        self, root: str | os.PathLike[str], image_id: str | None = None
    ) -> tuple[Manifest, Path] | None:
        m = dp.choose_active(self.manifests(root), image_id)
        return (m, self.copy_dir(root, m)) if m is not None else None

    def begin(self, root: str | os.PathLike[str], image_id: str) -> tuple[str, Path]:
        """``(final name, partial folder)`` for a new copy of ``image_id``."""
        d = self.project_dir(root)
        d.mkdir(parents=True, exist_ok=True)
        name = dp.copy_dir_name(image_id, (e.name for e in os.scandir(d)))
        partial = d / (name + dp.PARTIAL_SUFFIX)
        _rmtree(partial)
        partial.mkdir()
        return name, partial

    def finish(self, root: str | os.PathLike[str], partial: Path, name: str, m: Manifest) -> Path:
        """Write the manifest (last: it marks the copy complete) and rename the folder."""
        Path(_long(partial / dp.MANIFEST_FILE)).write_text(
            json.dumps(m.to_json(), indent=1), encoding="utf-8"
        )
        final = self.project_dir(root) / name
        os.replace(_long(partial), _long(final))
        return final

    def prune(
        self, root: str | os.PathLike[str], keep: int, *, protect: Sequence[str] = ()
    ) -> list[str]:
        """Delete the copies :func:`~untitled3000.core.docker_packages.prune_plan` names;
        a folder that cannot be deleted now (Windows: a file still open) is tried again
        next time."""
        doomed = dp.prune_plan(self.entries(root), keep, protect=protect)
        for name in doomed:
            _rmtree(self.project_dir(root) / name)
        return doomed

    def clear(self, root: str | os.PathLike[str]) -> None:
        """Delete everything of the project (copies and the consent in ``project.json``)."""
        _rmtree(self.project_dir(root))

    def size(self, root: str | os.PathLike[str] | None = None) -> int:
        """Bytes on disk (one project, or the whole cache)."""
        top = self.project_dir(root) if root is not None else self.base
        total = 0
        for d, _dirs, files in os.walk(_long(top)):
            for f in files:
                with contextlib.suppress(OSError):
                    total += os.lstat(os.path.join(d, f)).st_size
        return total


# ============================================================================= docker calls
async def current_image(cli: DockerCli, ref: str) -> str | None:
    """The id of image ``ref`` (``sha256:…``), ``None`` when there is no such image (not
    built yet). Raises :class:`DockerError` when docker itself fails (engine down)."""
    out = await cli.run(
        ["image", "inspect", "--format", "{{.Id}}", ref], timeout=CHECK_TIMEOUT, check=False
    )
    text = out.stdout.decode("utf-8", "replace").strip()
    if out.returncode == 0 and text.startswith("sha256:"):
        return text.splitlines()[0].strip()
    err = out.stderr.decode("utf-8", "replace")
    if "no such image" in err.lower() or "not found" in err.lower():
        return None
    reason = err.strip().splitlines()[0] if err.strip() else f"exit code {out.returncode}"
    raise DockerError(
        f"docker image inspect failed: {reason}", returncode=out.returncode, stderr=err
    )


async def container_image(cli: DockerCli, container: str) -> str | None:
    out = await cli.run(
        ["inspect", "--format", "{{.Image}}", container], timeout=CHECK_TIMEOUT, check=False
    )
    text = out.stdout.decode("utf-8", "replace").strip()
    return text if out.returncode == 0 and text else None


def _missing_python(e: DockerError) -> bool:
    text = (e.stderr or str(e)).lower()
    return e.returncode in (126, 127) or "executable file not found" in text or "not found" in text


async def discover(
    cli: DockerCli, service: str, mounts: Sequence[str], *, running: bool
) -> InterpreterFacts:
    """Run :data:`~untitled3000.core.docker_packages.DISCOVER_SCRIPT` with the service's
    ``python3`` (else ``python``): ``compose exec -T`` in the running container, or
    ``compose run --rm --no-deps -T --entrypoint <python>`` (its environment and mounts,
    without starting the services it depends on)."""
    from untitled3000.core.docker import valid_service_name

    if not valid_service_name(service):  # never an option on the command line
        raise PackagesError(f"not a compose service name: {service!r}")
    last: DockerError | None = None
    for py in PYTHONS:
        if running:
            args = ["exec", "-T", service, py, "-c", dp.DISCOVER_SCRIPT, *mounts]
        else:
            args = ["run", "--rm", "--no-deps", "-T", "--entrypoint", py, service]
            args += ["-c", dp.DISCOVER_SCRIPT, *mounts]
        try:
            out = await cli.compose(*args, timeout=DISCOVER_TIMEOUT)
        except DockerError as e:
            if _missing_python(e):
                last = e
                continue
            raise
        return dp.parse_facts(out.stdout)
    raise PackagesError(
        f"no python in service {service!r} ({last})" if last else f"no python in {service!r}"
    )


# =============================================================================== unpacking
class CopyCancelled(Exception):
    pass


class _Feed(io.RawIOBase):
    """Bytes handed over from the asyncio side to the unpacking thread (bounded)."""

    def __init__(self, maxsize: int = 32) -> None:
        self._q: queue.Queue[bytes | None] = queue.Queue(maxsize)
        self._buf = b""
        self._pos = 0
        self._eof = False
        self.cancelled = threading.Event()
        self.broken = threading.Event()  # the reader stopped (error / done)

    def readable(self) -> bool:
        return True

    def readinto(self, b: Any) -> int:
        while self._pos >= len(self._buf):
            if self._eof:
                return 0
            try:
                item = self._q.get(timeout=0.2)
            except queue.Empty:
                if self.cancelled.is_set():
                    raise CopyCancelled from None
                continue
            if item is None:
                self._eof = True
                return 0
            self._buf, self._pos = item, 0
        if self.cancelled.is_set():
            raise CopyCancelled
        n = min(len(b), len(self._buf) - self._pos)
        b[:n] = self._buf[self._pos : self._pos + n]
        self._pos += n
        return n

    def try_put(self, item: bytes | None) -> bool:
        try:
            self._q.put_nowait(item)
            return True
        except queue.Full:
            return False

    def put(self, item: bytes | None) -> None:
        """Blocking put (worker thread); gives up when the reader is gone."""
        while not (self.broken.is_set() or self.cancelled.is_set()):
            try:
                self._q.put(item, timeout=0.2)
                return
            except queue.Full:
                continue


@dataclass(slots=True)
class _Counts:
    files: int = 0
    bytes: int = 0
    skipped: int = 0


def _is_bytecode(name: str) -> bool:
    parts = name.replace("\\", "/").split("/")
    return any(p in dp.SKIP_DIRS for p in parts) or name.endswith(dp.SKIP_SUFFIXES)


def _unpack(
    fileobj: Any,
    dest: Path,
    counts: _Counts,
    report: Callable[[], None],
    cancelled: threading.Event,
) -> None:
    """Write the archive's regular files under ``dest`` (worker thread)."""
    windows = IS_WINDOWS
    made: set[str] = set()
    last_report = time.monotonic()

    def ensure_dir(d: Path) -> None:
        key = os.fspath(d)
        if key not in made:
            os.makedirs(_long(d), exist_ok=True)
            made.add(key)

    ensure_dir(dest)
    with tarfile.open(fileobj=fileobj, mode="r|") as tf:
        for m in tf:
            if cancelled.is_set():
                raise CopyCancelled
            parts = dp.tar_target(m.name, windows=windows)
            if parts is None:
                if not _is_bytecode(m.name):
                    counts.skipped += 1
                continue
            target = dest.joinpath(*parts) if parts else dest
            if m.isdir():
                ensure_dir(target)
                continue
            if m.islnk():  # a hard link to a file written before: copy it
                src = dp.tar_target(m.linkname, windows=windows)
                if src:
                    with contextlib.suppress(OSError):
                        ensure_dir(target.parent)
                        shutil.copyfile(_long(dest.joinpath(*src)), _long(target))
                        counts.files += 1
                        continue
                counts.skipped += 1
                continue
            if not m.isfile() or not parts:
                counts.skipped += 1  # symlinks, devices
                continue
            ensure_dir(target.parent)
            src_f = tf.extractfile(m)
            if src_f is None:
                counts.skipped += 1
                continue
            try:
                with src_f, open(_long(target), "wb") as out:
                    shutil.copyfileobj(src_f, out, 1 << 16)
            except OSError as e:
                raise PackagesError(f"cannot write {target}: {e}") from None
            counts.files += 1
            counts.bytes += m.size
            now = time.monotonic()
            if now - last_report > 0.1:
                last_report = now
                report()
    report()


async def copy_root(
    cli: DockerCli,
    container: str,
    src: str,
    dest: Path,
    *,
    progress: Callable[[_Counts], None] | None = None,
) -> _Counts:
    """``docker cp <container>:<src> -`` unpacked into ``dest`` (see the module doc)."""
    loop = asyncio.get_running_loop()
    feed = _Feed()
    counts = _Counts()

    def report() -> None:
        if progress is not None:
            progress(counts)

    reader = io.BufferedReader(feed, 1 << 16)
    unpack = loop.run_in_executor(None, _unpack, reader, dest, counts, report, feed.cancelled)

    def reader_done(_f: Any) -> None:
        feed.broken.set()

    unpack.add_done_callback(reader_done)
    try:
        stream = cli.stream_bytes(["cp", f"{container}:{src}", "-"])
        async with contextlib.aclosing(stream) as chunks:  # leaving it kills docker
            async for chunk in chunks:
                if feed.broken.is_set():
                    break
                if not feed.try_put(chunk):
                    await asyncio.to_thread(feed.put, chunk)
        if not feed.try_put(None):
            await asyncio.to_thread(feed.put, None)
        await unpack
    except BaseException:
        feed.cancelled.set()
        with contextlib.suppress(BaseException):
            await asyncio.shield(unpack)  # the thread must stop before the folder goes
        raise
    return counts


# ================================================================================ a refresh
@dataclass(frozen=True, slots=True)
class RefreshResult:
    manifest: Manifest
    copy_dir: Path
    pruned: tuple[str, ...] = ()


async def refresh(
    cli: DockerCli,
    root: str | os.PathLike[str],
    cache: PackagesCache,
    service: str,
    *,
    keep: int = 2,
    progress: ProgressFn | None = None,
    stage: Callable[[str], None] | None = None,
) -> RefreshResult:
    """Copy ``service``'s packages for the project at ``root`` (see the module doc).
    ``stage(text)`` reports the step ("checking the image" …), ``progress`` the copy."""

    def say(text: str) -> None:
        if stage is not None:
            stage(text)

    say("reading the compose file")
    project = await cli.config()
    svc = project.service(service)
    if svc is None:
        raise PackagesError(f"service {service!r} is not in the compose file")
    ref = dp.image_ref(project, svc)
    say(f"checking the image {ref}")
    image = await current_image(cli, ref)
    if image is None:
        raise PackagesError(
            f"the image {ref} is not built yet — build or start the service first "
            f"(docker compose build {service})"
        )
    mounts = [b.target for b in svc.binds]
    running = next((c for c in await cli.ps() if c.service == service and c.running), None)
    temp: str | None = None
    partial: Path | None = None
    try:
        if (
            running is not None
            and running.container_id
            and await container_image(cli, running.container_id) == image
        ):
            say(f"asking python in {running.name}")
            facts = await discover(cli, service, mounts, running=True)
            container, source = running.container_id, f"container {running.name}"
        else:
            say(f"asking python in a new {service} container")
            facts = await discover(cli, service, mounts, running=False)
            out = await cli.run(["create", "--label", CONTAINER_LABEL, image, "true"])
            temp = out.stdout.decode("utf-8", "replace").strip().splitlines()[-1]
            container, source = temp, "image"
        roots = dp.package_roots(facts, mounts)
        if not roots:
            raise PackagesError(
                "no package folders in the container (its sys.path has only the standard "
                "library and mounted project code)"
            )
        total_files, total_bytes = dp.total_size(roots)
        name, partial = await asyncio.to_thread(cache.begin, root, image)
        copied: list[CopiedRoot] = []
        done = _Counts()  # the roots copied so far

        def on_counts(now: _Counts) -> None:
            if progress is not None:
                progress(done.files + now.files, done.bytes + now.bytes, total_files, total_bytes)

        for i, r in enumerate(roots):
            say(f"copying {r.path}")
            got = await copy_root(cli, container, r.real, partial / str(i), progress=on_counts)
            copied.append(CopiedRoot(r.path, r.real, str(i), got.files, got.bytes))
            done.files += got.files
            done.bytes += got.bytes
            done.skipped += got.skipped
        skipped = done.skipped
        manifest = Manifest(
            service=service,
            image_id=image,
            image_ref=ref,
            source=source,
            python=facts.version_str,
            platform=facts.platform,
            roots=tuple(copied),
            copied_at=time.time(),
            skipped=skipped,
            name=name,
        )
        copy_dir = await asyncio.to_thread(cache.finish, root, partial, name, manifest)
        partial = None
        pruned = await asyncio.to_thread(cache.prune, root, keep, protect=[name])
        log.info(
            "docker packages: %s @ %s copied (%d files, %d bytes, %d skipped) to %s",
            service,
            dp.image_key(image),
            manifest.files,
            manifest.bytes,
            skipped,
            copy_dir,
        )
        return RefreshResult(manifest, copy_dir, tuple(pruned))
    finally:
        if partial is not None:
            await asyncio.shield(asyncio.to_thread(_rmtree, partial))
        if temp is not None:
            with contextlib.suppress(Exception):
                await asyncio.shield(cli.run(["rm", "-f", temp], check=False))
