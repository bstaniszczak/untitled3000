r"""Trusted folders: may a folder's own files choose the programs the editor runs?

A project folder can name programs: settings of the scope ``"machine"`` in its
``.untitled/project.json`` (:mod:`untitled3000.core.settings_scope`), its ``"python"``
interpreter, a ``.venv`` / ``venv`` whose programs (the interpreter, a language server)
the editor would start, a ``launch.json`` a debug session runs. All of that is used only
when the folder is **trusted**; until then the editor runs its own choices (PATH, the
bundled tools) and says what it held back.

:class:`TrustStore` is the list of trusted folders, kept by the editor in its own state file
(``<data>/trusted_folders.json`` — never a setting, so no settings layer can change it). A
folder inside a trusted folder is trusted too. Paths compare normalised
(:func:`~untitled3000.core.paths.path_key`: case-insensitive on Windows, one spelling for
``\\wsl$`` / ``\\wsl.localhost``); a folder reached through a symbolic link also counts when
its real path (the caller resolves it off the GUI thread, :func:`real_path`) is inside a
trusted folder.

:class:`TrustNeeds` says what in a folder would need trust; :meth:`TrustNeeds.fingerprint`
lets the editor ask again only when that changed (a folder kept restricted is not asked
again for the same things).

**Migration**: the first time a store without the ``migrated`` marker is loaded (the first
start of a version with this feature), the folders the editor already knew — the recent
projects and the open ones of the saved session — become trusted, once
(:meth:`TrustStore.migrate`).

Thread safety: reads (:meth:`TrustStore.is_trusted`, :meth:`TrustStore.trusted_root`) see an
immutable snapshot and may run on any thread; changes come from the GUI thread.
"""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from untitled3000.core.jsonstore import atomic_write_json, load_json
from untitled3000.core.paths import normalize_path, path_key

log = logging.getLogger(__name__)

TRUST_FILE = "trusted_folders.json"
VERSION = 1


def _inside(key: str, root_key: str) -> bool:
    """``key`` is ``root_key`` or below it (both :func:`path_key` values)."""
    if key == root_key:
        return True
    sep = "\\" if "\\" in root_key else "/"
    base = root_key if root_key.endswith(sep) else root_key + sep
    return key.startswith(base)


def real_path(path: str | os.PathLike[str]) -> str | None:
    """``path`` with symbolic links resolved, None when that fails (blocking: file system
    access — call it off the GUI thread)."""
    try:
        return os.path.realpath(os.fspath(path), strict=False)
    except OSError, ValueError:
        return None


class TrustStore:
    """The trusted folders (see the module docs). ``path`` None: in memory only (tests)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self._roots: tuple[str, ...] = ()  # normalised spellings, in the order trusted
        self._keys: tuple[str, ...] = ()
        self.migrated = False

    # -- persistence -----------------------------------------------------------------------
    def load(self) -> TrustStore:
        data = load_json(self.path) if self.path is not None else None
        roots: list[str] = []
        if isinstance(data, dict):
            raw = data.get("trusted")
            if isinstance(raw, list):
                roots = [e for e in raw if isinstance(e, str) and e.strip()]
            self.migrated = data.get("migrated") is True
        self._set(roots)
        return self

    def save(self) -> None:
        if self.path is None:
            return
        atomic_write_json(
            self.path,
            {"version": VERSION, "migrated": self.migrated, "trusted": list(self._roots)},
        )

    def _set(self, roots: Iterable[str]) -> None:
        out: list[str] = []
        keys: list[str] = []
        for r in roots:
            k = path_key(r)
            if k not in keys:
                out.append(str(normalize_path(r)))
                keys.append(k)
        self._roots, self._keys = tuple(out), tuple(keys)

    # -- queries ---------------------------------------------------------------------------
    def items(self) -> list[str]:
        """The trusted folders, in the order they were trusted."""
        return list(self._roots)

    def trusted_root(self, path: str | os.PathLike[str], *, real: str | None = None) -> str | None:
        """The trusted folder that contains ``path`` (or its resolved path ``real``); the
        innermost one when several do. None: not trusted."""
        roots, keys = self._roots, self._keys  # one snapshot
        best: tuple[int, str] | None = None
        for candidate in (path, real):
            if candidate is None or not os.fspath(candidate):
                continue
            k = path_key(candidate)
            for root, rk in zip(roots, keys, strict=True):
                if _inside(k, rk) and (best is None or len(rk) > best[0]):
                    best = (len(rk), root)
        return best[1] if best is not None else None

    def is_trusted(self, path: str | os.PathLike[str], *, real: str | None = None) -> bool:
        return self.trusted_root(path, real=real) is not None

    # -- changes (GUI thread) --------------------------------------------------------------
    def trust(self, path: str | os.PathLike[str], *, real: str | None = None) -> bool:
        """Trust ``path`` (and its resolved spelling ``real`` when it differs). False: it was
        trusted already (as itself — a parent's trust is not enough to skip storing it)."""
        new = [os.fspath(path)]
        if real and path_key(real) != path_key(path):
            new.append(real)
        before = self._keys
        self._set([*self._roots, *new])
        return self._keys != before

    def untrust(self, path: str | os.PathLike[str], *, real: str | None = None) -> list[str]:
        """Stop trusting ``path``: every trusted folder that contains it (itself or a parent
        — a folder inside a trusted one cannot be excluded alone) is removed. Returns them."""
        keys = {path_key(path)} | ({path_key(real)} if real else set())
        removed = [
            r
            for r, rk in zip(self._roots, self._keys, strict=True)
            if any(_inside(k, rk) for k in keys)
        ]
        if removed:
            gone = {path_key(r) for r in removed}
            self._set(r for r in self._roots if path_key(r) not in gone)
        return removed

    def migrate(self, folders: Iterable[str | os.PathLike[str]]) -> bool:
        """First start with trusted folders: trust ``folders`` (the projects the editor knew
        before) and set the marker. False: done before — nothing changes."""
        if self.migrated:
            return False
        self._set([*self._roots, *(os.fspath(f) for f in folders if os.fspath(f))])
        self.migrated = True
        return True


# == what a folder needs trust for ============================================================
@dataclass(frozen=True)
class TrustNeeds:
    """What the editor holds back in an untrusted folder (or would, if it is not trusted)."""

    settings: tuple[str, ...] = ()  # machine settings in project.json ("search.rg_path")
    project_keys: tuple[str, ...] = ()  # project.json "python", "claude.config_dir"
    programs: tuple[str, ...] = ()  # project-relative programs: ".venv/Scripts/python.exe"
    launch: bool = False  # .untitled/launch.json (only asked when a debug session starts)

    def __bool__(self) -> bool:
        return bool(self.settings or self.project_keys or self.programs or self.launch)

    def merged(self, other: TrustNeeds) -> TrustNeeds:
        return TrustNeeds(
            tuple(sorted({*self.settings, *other.settings})),
            tuple(sorted({*self.project_keys, *other.project_keys})),
            tuple(sorted({*self.programs, *other.programs})),
            self.launch or other.launch,
        )

    def lines(self) -> list[str]:
        """Human-readable list of what would run, for the trust question."""
        out: list[str] = []
        if self.settings:
            out.append(
                "settings in .untitled/project.json that choose programs: "
                + ", ".join(self.settings)
            )
        if "python" in self.project_keys:
            out.append('the "python" interpreter named in .untitled/project.json')
        if "claude.config_dir" in self.project_keys:
            out.append(
                'the Claude Code configuration folder ("claude": {"config_dir"}) in '
                ".untitled/project.json"
            )
        if self.programs:
            out.append("programs inside the folder: " + ", ".join(self.programs))
        if self.launch:
            out.append(
                "a debug session: the launch configurations in .untitled/launch.json (and "
                "their build steps), the project's interpreter"
            )
        return out

    def fingerprint(self) -> str:
        """Changes when what needs trust changes (ask again only then)."""
        text = "\n".join(
            [*self.settings, "|", *self.project_keys, "|", *self.programs, "|", str(self.launch)]
        )
        return hashlib.sha256(text.encode()).hexdigest()[:16]


#: Programs looked for in a project's ``.venv`` / ``venv`` when it opens (the interpreter;
#: the language servers' programs come from the settings, :func:`venv_programs`).
VENV_DIRS = (".venv", "venv")


def venv_programs(
    root: Path, names: Sequence[str], *, windows: bool = os.name == "nt"
) -> tuple[str, ...]:
    """The programs of ``names`` (``python``, ``ruff`` …: bare names, no extension) that a
    ``.venv`` / ``venv`` of ``root`` holds, as project-relative paths (blocking: file
    checks). Windows also finds ``.exe`` / ``.cmd`` / ``.bat`` / ``.com`` files."""
    bin_name = "Scripts" if windows else "bin"
    exts = ("", ".exe", ".cmd", ".bat", ".com") if windows else ("",)
    out: list[str] = []
    for venv in VENV_DIRS:
        d = root / venv / bin_name
        try:
            if not d.is_dir():
                continue
        except OSError:
            continue
        for n in dict.fromkeys(names):
            for ext in exts:
                p = d / f"{n}{ext}"
                try:
                    if p.is_file():
                        out.append(f"{venv}/{bin_name}/{p.name}")
                        break
                except OSError:
                    continue
    return tuple(out)


@dataclass
class FolderDecision:
    """A folder kept restricted in this session, and what it needed then."""

    fingerprint: str
    asked: bool = True


@dataclass
class SessionDecisions:
    """ "Keep restricted" answers of this session (not saved): a folder is asked again only
    when what it needs changed (:meth:`TrustNeeds.fingerprint`)."""

    restricted: dict[str, FolderDecision] = field(default_factory=dict)

    def should_ask(self, folder: str | os.PathLike[str], needs: TrustNeeds) -> bool:
        if not needs:
            return False
        d = self.restricted.get(path_key(folder))
        return d is None or d.fingerprint != needs.fingerprint()

    def keep_restricted(self, folder: str | os.PathLike[str], needs: TrustNeeds) -> None:
        self.restricted[path_key(folder)] = FolderDecision(needs.fingerprint())

    def forget(self, folder: str | os.PathLike[str]) -> None:
        self.restricted.pop(path_key(folder), None)
