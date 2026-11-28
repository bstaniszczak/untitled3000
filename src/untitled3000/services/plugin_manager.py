r"""Plugin manager service: install / update / check / remove user plugins (ARCHITECTURE §10).

Git is the mechanism, there is no marketplace:

* **install** — ``git clone --depth 1 --branch <ref>`` into a staging folder inside
  ``<user data>/plugins/``; ``ref`` = the **newest semver tag** by default (``v1.2.3`` /
  ``1.2.3``, pre-releases skipped), an explicit tag or branch only when asked for — never
  the moving HEAD of the default branch. Without git: the tag / branch **zip archive** of a
  GitHub / GitLab repository (or a direct ``….zip`` URL) is downloaded and unpacked. The
  staging folder is validated (manifest, name, ``min_editor_version``, entry module) and
  only then renamed to ``plugins/<name>``; on any failure it is deleted — nothing is left
  behind.
* **update** — the same into a fresh staging folder (validated first), then swapped with
  the old folder: a broken update never replaces a working plugin.
* **check** — ``git ls-remote --tags`` (no working tree is touched) and a semver compare
  with the pinned tag; a branch install compares the branch's remote commit with the local
  ``HEAD``. Zip installs ask the GitHub / GitLab tags API (anonymous HTTPS).

Everything here is ``async`` and runs on the AsyncRuntime loop (blocking file work goes to
the loop's executor); the UI (``ui/plugins/manager.py``) delivers results to the GUI
thread. wx-free.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import io
import json
import logging
import os
import re
import secrets
import shutil
import stat
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from untitled3000.core import semver
from untitled3000.core.plugin_imports import ForbiddenImport, scan_plugin
from untitled3000.core.plugin_manifest import Manifest, ManifestError, validate_plugin_dir
from untitled3000.core.plugin_store import InstalledPlugin, RefKind
from untitled3000.services.git import GitError, GitNotFound, GitRunner
from untitled3000.services.git.runner import NETWORK_TIMEOUT

log = logging.getLogger(__name__)

STAGING_PREFIX = ".staging-"
OLD_PREFIX = ".old-"
MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
HTTP_TIMEOUT = 60.0


class PluginInstallError(Exception):
    """An install / update failed; ``str()`` is a readable reason for the UI."""


@dataclass(frozen=True, slots=True)
class InstallResult:
    entry: InstalledPlugin
    manifest: Manifest
    warnings: tuple[str, ...] = ()  # forbidden imports, manifest warnings


@dataclass(frozen=True, slots=True)
class UpdateInfo:
    name: str
    current: str  # pinned tag, or the short local commit of a branch install
    latest: str  # newest tag, or the short remote commit of the branch
    kind: RefKind = "tag"


type Fetch = Callable[[str], bytes]  # blocking download (tests inject one)


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


# -- URLs ------------------------------------------------------------------------------------
_HOSTED_RE = re.compile(
    r"^(?:https?://|git@)(?P<host>github\.com|gitlab\.com)[/:](?P<path>[^?#]+?)(?:\.git)?/?$"
)


def hosted_repo(url: str) -> tuple[str, str] | None:
    """``("github.com" | "gitlab.com", "owner/repo")`` for a repository on GitHub / GitLab."""
    m = _HOSTED_RE.match(url.strip())
    if m is None or "/" not in m.group("path"):
        return None
    return m.group("host"), m.group("path").strip("/")


def archive_url(url: str, ref: str, kind: RefKind) -> str | None:
    """The zip archive of ``ref`` of a GitHub / GitLab repository (None: unknown host)."""
    hosted = hosted_repo(url)
    if hosted is None:
        return None
    host, path = hosted
    q = urllib.parse.quote(ref, safe="")
    if host == "github.com":
        where = "tags" if kind != "branch" else "heads"
        return f"https://github.com/{path}/archive/refs/{where}/{q}.zip"
    project = path.rsplit("/", 1)[-1]
    return f"https://gitlab.com/{path}/-/archive/{q}/{project}-{q}.zip"


def tags_api_url(url: str) -> str | None:
    """The anonymous tags API of a GitHub / GitLab repository (update checks without git)."""
    hosted = hosted_repo(url)
    if hosted is None:
        return None
    host, path = hosted
    if host == "github.com":
        return f"https://api.github.com/repos/{path}/tags?per_page=100"
    return (
        f"https://gitlab.com/api/v4/projects/{urllib.parse.quote(path, safe='')}"
        "/repository/tags?per_page=100"
    )


def parse_install_spec(text: str) -> tuple[str, str | None, RefKind | None]:
    """What the user typed into "Install from URL": ``<url>`` (newest tag),
    ``<url> <tag>`` / ``<url> tag:<tag>`` or ``<url> branch:<name>``."""
    parts = text.split()
    if not parts:
        return "", None, None
    url = parts[0]
    if len(parts) == 1:
        return url, None, None
    ref = parts[1]
    if ref.startswith("branch:"):
        return url, ref.removeprefix("branch:") or None, "branch"
    return url, ref.removeprefix("tag:") or None, "tag"


def is_direct_archive(url: str) -> bool:
    return urllib.parse.urlparse(url).path.lower().endswith(".zip")


def default_fetch(url: str) -> bytes:
    """Download ``url`` (http(s) or file://); refuses more than :data:`MAX_ARCHIVE_BYTES`."""
    req = urllib.request.Request(url, headers={"User-Agent": "untitled3000-plugin-manager"})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        data = resp.read(MAX_ARCHIVE_BYTES + 1)
    if len(data) > MAX_ARCHIVE_BYTES:
        raise PluginInstallError(f"download larger than {MAX_ARCHIVE_BYTES // 2**20} MB")
    return data


# -- file helpers (blocking) -----------------------------------------------------------------
def force_rmtree(path: Path) -> None:
    """Delete a folder even with read-only files in it (git objects on Windows)."""

    def onexc(fn: Callable[..., object], p: str, exc: BaseException) -> None:
        if isinstance(exc, FileNotFoundError):
            return
        try:
            os.chmod(p, stat.S_IWRITE)
            fn(p)
        except FileNotFoundError:
            pass

    if path.exists():
        shutil.rmtree(path, onexc=onexc)


def cleanup_staging(plugins_dir: Path) -> None:
    """Remove leftovers of an interrupted install / update (editor killed meanwhile)."""
    try:
        children = list(plugins_dir.iterdir())
    except OSError:
        return
    for p in children:
        if p.is_dir() and p.name.startswith((STAGING_PREFIX, OLD_PREFIX)):
            with contextlib.suppress(OSError):
                force_rmtree(p)


def _staging(plugins_dir: Path) -> Path:
    plugins_dir.mkdir(parents=True, exist_ok=True)
    return plugins_dir / f"{STAGING_PREFIX}{secrets.token_hex(4)}"


def unpack_zip(data: bytes, dest: Path) -> None:
    """Unpack an archive into ``dest``; a single top folder (``repo-1.2.3/``, as GitHub /
    GitLab archives have) is stripped. Paths escaping ``dest`` are refused."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise PluginInstallError(f"not a zip archive: {e}") from None
    names = [n for n in zf.namelist() if n and not n.endswith("/")]
    if not names:
        raise PluginInstallError("the archive is empty")
    tops = {PurePosixPath(n).parts[0] for n in zf.namelist() if n}
    strip = len(tops) == 1 and not any(len(PurePosixPath(n).parts) == 1 for n in names)
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    for info in zf.infolist():
        parts = PurePosixPath(info.filename).parts
        if strip:
            parts = parts[1:]
        if not parts or info.is_dir():
            continue
        if any(p in ("..", "") or ":" in p for p in parts) or info.filename.startswith("/"):
            raise PluginInstallError(f"unsafe path in the archive: {info.filename}")
        target = dest.joinpath(*parts)
        if not target.resolve().is_relative_to(root):
            raise PluginInstallError(f"unsafe path in the archive: {info.filename}")
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as src, open(target, "wb") as out:
            shutil.copyfileobj(src, out)


def _finish(
    staging: Path,
    plugins_dir: Path,
    *,
    editor_version: str,
    expected_name: str | None,
    replace_existing: bool,
) -> tuple[Manifest, list[ForbiddenImport]]:
    """Validate ``staging`` and move it to ``plugins/<name>`` (blocking)."""
    manifest = validate_plugin_dir(
        staging, editor_version=editor_version, expected_name=expected_name
    )
    forbidden = scan_plugin(staging)
    final = plugins_dir / manifest.name
    if final.exists():
        if not replace_existing:
            raise PluginInstallError(
                f"a plugin named {manifest.name!r} is already installed "
                f"(uninstall it first, or update it)"
            )
        old = plugins_dir / f"{OLD_PREFIX}{secrets.token_hex(4)}"
        final.rename(old)
        try:
            staging.rename(final)
        except OSError:
            old.rename(final)  # put the working version back
            raise
        with contextlib.suppress(OSError):
            force_rmtree(old)
    else:
        staging.rename(final)
    return manifest, forbidden


def _warnings(manifest: Manifest, forbidden: list[ForbiddenImport]) -> tuple[str, ...]:
    out = list(manifest.warnings)
    out += [f"{f} — v1 plugins may import only the stdlib and untitled3000.api" for f in forbidden]
    return tuple(out)


# -- the manager -----------------------------------------------------------------------------
class PluginManager:
    """Install / update / check user plugins in ``plugins_dir``. ``runner`` is the app's
    GitRunner (its command log shows what ran); ``fetch`` downloads archives."""

    def __init__(
        self,
        plugins_dir: Path,
        runner: GitRunner,
        *,
        editor_version: str,
        fetch: Fetch = default_fetch,
    ) -> None:
        self.plugins_dir = plugins_dir
        self.runner = runner
        self.editor_version = editor_version
        self.fetch = fetch

    async def _blocking[T](self, fn: Callable[..., T], *args: object) -> T:
        return await asyncio.get_running_loop().run_in_executor(None, fn, *args)

    async def git_available(self) -> bool:
        try:
            self.runner.executable()
        except GitNotFound:
            return False
        return True

    # -- remote queries ----------------------------------------------------------------------
    async def remote_tags(self, url: str) -> list[str]:
        """Tag names of the remote repository (``git ls-remote --tags``)."""
        out = await self.runner.run(
            ["ls-remote", "--tags", "--refs", "--", url], cwd=None, timeout=NETWORK_TIMEOUT
        )
        tags = []
        for line in out.text.splitlines():
            _, _, ref = line.partition("\t")
            if ref.startswith("refs/tags/"):
                tags.append(ref.removeprefix("refs/tags/"))
        return tags

    async def remote_branch_commit(self, url: str, branch: str) -> str | None:
        out = await self.runner.run(
            ["ls-remote", "--heads", "--", url, f"refs/heads/{branch}"],
            cwd=None,
            timeout=NETWORK_TIMEOUT,
        )
        for line in out.text.splitlines():
            sha, _, ref = line.partition("\t")
            if ref == f"refs/heads/{branch}":
                return sha.strip()
        return None

    async def api_tags(self, url: str) -> list[str]:
        """Tag names through the GitHub / GitLab API (zip installs, no git)."""
        api = tags_api_url(url)
        if api is None:
            raise PluginInstallError(f"cannot list the tags of {url} without git")
        data = await self._blocking(self.fetch, api)
        try:
            items = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise PluginInstallError(f"unexpected answer from {api}: {e}") from None
        return [str(i["name"]) for i in items if isinstance(i, dict) and "name" in i]

    async def resolve_ref(
        self, url: str, ref: str | None, kind: RefKind | None, *, use_git: bool
    ) -> tuple[str, RefKind]:
        """What to install: an explicit tag / branch, else the newest semver tag."""
        if ref:
            return ref, kind or "tag"
        tags = await self.remote_tags(url) if use_git else await self.api_tags(url)
        best = semver.newest(tags)
        if best is None:
            raise PluginInstallError(
                f"{url} has no version tags (v1.2.3); give a tag or a branch explicitly"
            )
        return best, "tag"

    # -- install / update --------------------------------------------------------------------
    async def install(
        self,
        url: str,
        *,
        ref: str | None = None,
        kind: RefKind | None = None,
        expected_name: str | None = None,
        replace_existing: bool = False,
    ) -> InstallResult:
        """Install the plugin at ``url`` (git URL, local path, or a ``.zip`` URL)."""
        url = url.strip()
        if not url:
            raise PluginInstallError("no URL given")
        await self._blocking(cleanup_staging, self.plugins_dir)
        if is_direct_archive(url):
            return await self._install_zip(
                url, url, "", "", expected_name=expected_name, replace_existing=replace_existing
            )
        use_git = await self.git_available()
        if not use_git and hosted_repo(url) is None:
            raise PluginInstallError(
                "git was not found (setting git.path / PATH) and the URL is not a GitHub / "
                "GitLab repository or a .zip archive"
            )
        try:
            ref, kind = await self.resolve_ref(url, ref, kind, use_git=use_git)
        except GitError as e:
            raise PluginInstallError(f"cannot read {url}: {_short(e)}") from None
        if not use_git:
            zurl = archive_url(url, ref, kind)
            assert zurl is not None
            return await self._install_zip(
                url, zurl, ref, kind, expected_name=expected_name, replace_existing=replace_existing
            )
        staging = _staging(self.plugins_dir)
        try:
            try:
                await self.runner.run(
                    [
                        "-c",
                        "advice.detachedHead=false",
                        "clone",
                        "--quiet",
                        "--depth",
                        "1",
                        "--branch",
                        ref,
                        "--",
                        url,
                        str(staging),
                    ],
                    cwd=None,
                    write=True,
                    timeout=NETWORK_TIMEOUT,
                )
            except GitError as e:
                raise PluginInstallError(f"git clone of {ref} failed: {_short(e)}") from None
            manifest, forbidden = await self._finish(staging, expected_name, replace_existing)
        except BaseException:
            await self._blocking(force_rmtree, staging)
            raise
        entry = InstalledPlugin(
            manifest.name,
            repo_url=url,
            ref=ref,
            ref_kind=kind,
            version=manifest.version,
            enabled=True,
            source="git",
            installed=_now(),
        )
        return InstallResult(entry, manifest, _warnings(manifest, forbidden))

    async def _finish(
        self, staging: Path, expected_name: str | None, replace_existing: bool
    ) -> tuple[Manifest, list[ForbiddenImport]]:
        try:
            return await self._blocking(
                lambda: _finish(
                    staging,
                    self.plugins_dir,
                    editor_version=self.editor_version,
                    expected_name=expected_name,
                    replace_existing=replace_existing,
                )
            )
        except ManifestError as e:
            raise PluginInstallError("invalid plugin: " + "; ".join(e.problems)) from None

    async def _install_zip(
        self,
        url: str,
        zurl: str,
        ref: str,
        kind: RefKind,
        *,
        expected_name: str | None,
        replace_existing: bool,
    ) -> InstallResult:
        try:
            data = await self._blocking(self.fetch, zurl)
        except PluginInstallError:
            raise
        except Exception as e:
            raise PluginInstallError(f"download of {zurl} failed: {e}") from None
        staging = _staging(self.plugins_dir)
        try:
            await self._blocking(unpack_zip, data, staging)
            manifest, forbidden = await self._finish(staging, expected_name, replace_existing)
        except BaseException:
            await self._blocking(force_rmtree, staging)
            raise
        entry = InstalledPlugin(
            manifest.name,
            repo_url=url,
            ref=ref,
            ref_kind=kind,
            version=manifest.version,
            enabled=True,
            source="zip",
            installed=_now(),
        )
        return InstallResult(entry, manifest, _warnings(manifest, forbidden))

    async def update(self, entry: InstalledPlugin, to_ref: str | None = None) -> InstallResult:
        """Move ``entry`` to ``to_ref`` (default: the newest tag / the branch's tip)."""
        if not entry.repo_url:
            raise PluginInstallError(f"{entry.name} was installed by hand; it has no source URL")
        kind: RefKind = entry.ref_kind or "tag"
        ref = to_ref or (entry.ref if kind == "branch" else None)
        result = await self.install(
            entry.repo_url,
            ref=ref,
            kind=kind,
            expected_name=entry.name,
            replace_existing=True,
        )
        return replace(result, entry=replace(result.entry, enabled=entry.enabled))

    # -- update check ------------------------------------------------------------------------
    async def check(self, entry: InstalledPlugin) -> UpdateInfo | None:
        """An available update of ``entry`` (None: up to date / nothing to compare)."""
        if not entry.repo_url or entry.source == "local" or is_direct_archive(entry.repo_url):
            return None
        if entry.ref_kind == "branch":
            if entry.source != "git":
                return None
            remote = await self.remote_branch_commit(entry.repo_url, entry.ref)
            local = await self.local_commit(entry.name)
            if remote and local and remote != local:
                return UpdateInfo(entry.name, local[:10], remote[:10], "branch")
            return None
        current = semver.parse_tag(entry.ref)
        if current is None:
            return None
        use_git = entry.source == "git" and await self.git_available()
        tags = (
            await self.remote_tags(entry.repo_url)
            if use_git
            else await self.api_tags(entry.repo_url)
        )
        best = semver.newest(tags, include_prerelease=current.is_prerelease)
        if best is not None and semver.is_newer(best, entry.ref):
            return UpdateInfo(entry.name, entry.ref, best, "tag")
        return None

    async def check_all(
        self, entries: list[InstalledPlugin]
    ) -> tuple[list[UpdateInfo], list[tuple[str, str]]]:
        """``(updates, errors)`` for every entry; one failing remote never stops the rest."""

        async def one(e: InstalledPlugin) -> UpdateInfo | BaseException | None:
            try:
                return await self.check(e)
            except Exception as exc:
                return exc

        results = await asyncio.gather(*(one(e) for e in entries))
        updates: list[UpdateInfo] = []
        errors: list[tuple[str, str]] = []
        for e, r in zip(entries, results, strict=True):
            if isinstance(r, BaseException):
                errors.append((e.name, _short(r)))
            elif r is not None:
                updates.append(r)
        return updates, errors

    async def local_commit(self, name: str) -> str | None:
        try:
            out = await self.runner.run(["rev-parse", "HEAD"], cwd=self.plugins_dir / name)
        except (GitError, OSError):
            return None
        return out.text.strip() or None

    # -- removal -----------------------------------------------------------------------------
    async def remove(self, name: str, *, to_trash: Callable[[Path], None] | None) -> None:
        """Delete ``plugins/<name>`` — to the Recycle Bin with ``to_trash`` (falls back to
        deleting it when that fails, e.g. no Recycle Bin on the drive)."""
        path = self.plugins_dir / name
        if not path.exists():
            return

        def work() -> None:
            if to_trash is not None:
                try:
                    to_trash(path)
                    if not path.exists():
                        return
                except OSError as e:
                    log.warning("moving %s to the Recycle Bin failed: %s", path, e)
            force_rmtree(path)

        await self._blocking(work)


def _short(exc: BaseException) -> str:
    text = str(exc).strip()
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return type(exc).__name__
    # git errors: the "fatal: …" line is the useful one
    for ln in lines:
        if ln.lstrip().startswith(("fatal:", "error:")):
            return ln.strip()
    return lines[0] if len(lines) == 1 else " ".join(lines[:3])
