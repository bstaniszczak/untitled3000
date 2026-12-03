"""Ignore rules for a project root (file index, find in files, file watcher).

Sources, strongest first:

1. **Built-in names** (:data:`BUILTIN_IGNORES`): ``.git``, ``__pycache__``, tool caches —
   matched against every path component; and **built-in paths** (:data:`BUILTIN_PATHS`,
   consecutive components at any depth): ``.untitled/local``, the editor's own per-project
   state (``core/project_state.py``) — never indexed, searched, watched or synced.
2. **Project excludes** (``"exclude"`` in the project config): gitignore-syntax patterns
   anchored at the project root — ``node_modules`` (any depth), ``*.min.js``, ``build/``
   (directories only), ``/out`` (root only). Negations (``!x``) are not supported here.
3. **Ignore files** with git semantics: ``.gitignore`` (plus ripgrep's ``.ignore`` /
   ``.rgignore``, which take precedence in the same directory) in the root and every
   subdirectory, and in the parent directories up to the enclosing git work tree; the
   deepest file with a matching pattern decides, the last matching line within a file wins,
   ``!pattern`` re-includes. Then ``.git/info/exclude`` of the enclosing repository.
   A path inside an ignored directory is always ignored (git cannot re-include it either).

Like ``rg --no-require-git``, ignore files apply even outside a git repository. The global
git excludes file (``core.excludesFile``) is not read (rg is run with ``--no-ignore-global``
so both index backends agree).

Paths are relative to the root with ``/`` separators. Matching is case-sensitive (as in git
and ripgrep defaults, even on Windows). Ignore files are read lazily and cached; call
:meth:`IgnoreRules.invalidate` when one changes on disk. Thread-safe for concurrent readers
(caches are plain dicts filled idempotently).
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterable, Sequence

from pathspec import GitIgnoreSpec

log = logging.getLogger(__name__)

BUILTIN_IGNORES: tuple[str, ...] = (
    ".git",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
)
#: folders the editor writes itself, matched as consecutive components at any depth
#: (``core/project_state.LOCAL_REL``)
BUILTIN_PATHS: tuple[str, ...] = (".untitled/local",)
IGNORE_FILES: tuple[str, ...] = (".gitignore", ".ignore", ".rgignore")  # increasing precedence


#: ``files.tree_ignored``: what the Files tree does with ignored entries (the default first)
TREE_IGNORED_MODES: tuple[str, ...] = ("dim", "hide", "show")


def tree_ignored_mode(value: object) -> str:
    """The ``files.tree_ignored`` mode for a setting value (unknown values → the default)."""
    v = str(value).strip().lower() if isinstance(value, str) else ""
    return v if v in TREE_IGNORED_MODES else TREE_IGNORED_MODES[0]


def tree_visibility(mode: str, *, always_hidden: bool, ignored: bool) -> str | None:
    """How the Files tree shows an entry: ``None`` = not at all, ``"dim"`` = greyed out,
    ``"normal"``. ``always_hidden``: built-in names (``.git``, caches) and hidden files with
    ``files.show_hidden`` off — never shown; ``ignored``: the project's ignore rules
    (.gitignore, .ignore / .rgignore, .git/info/exclude, project excludes; an entry inside an
    ignored folder counts as ignored)."""
    if always_hidden:
        return None
    if not ignored:
        return "normal"
    mode = tree_ignored_mode(mode)
    if mode == "hide":
        return None
    return "dim" if mode == "dim" else "normal"


def clean_excludes(patterns: Iterable[str]) -> tuple[str, ...]:
    """Normalise project ``exclude`` entries: strip, ``\\`` → ``/``, drop empty/negated/comments."""
    out: list[str] = []
    for p in patterns:
        p = p.strip().replace("\\", "/")
        if not p or p.startswith(("#", "!")):
            if p.startswith("!"):
                log.warning("negated project exclude %r is not supported, ignored", p)
            continue
        if p not in out:
            out.append(p)
    return tuple(out)


def find_git_dir(start: str) -> tuple[str, str] | None:
    """Find the enclosing work tree of ``start``: ``(work_tree_top, common_git_dir)``.

    Handles ``.git`` *files* (worktrees, submodules: ``gitdir: …`` + ``commondir``).
    """
    cur = os.path.abspath(start)
    while True:
        dotgit = os.path.join(cur, ".git")
        if os.path.isdir(dotgit):
            return cur, dotgit
        if os.path.isfile(dotgit):
            gitdir = _read_gitdir_file(dotgit, cur)
            if gitdir is not None:
                return cur, _common_dir(gitdir)
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def _read_gitdir_file(dotgit: str, base: str) -> str | None:
    try:
        with open(dotgit, encoding="utf-8", errors="replace") as f:
            first = f.readline().strip()
    except OSError:
        return None
    if not first.startswith("gitdir:"):
        return None
    gitdir = first[len("gitdir:") :].strip()
    return os.path.normpath(os.path.join(base, gitdir))


def _common_dir(gitdir: str) -> str:
    try:
        with open(os.path.join(gitdir, "commondir"), encoding="utf-8", errors="replace") as f:
            common = f.readline().strip()
    except OSError:
        return gitdir
    return os.path.normpath(os.path.join(gitdir, common)) if common else gitdir


def _read_lines(path: str) -> list[str] | None:
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    return data.decode("utf-8", errors="replace").splitlines()


def compile_lines(lines: Sequence[str], source: str = "") -> GitIgnoreSpec:
    """Compile gitignore lines, skipping (and logging) the ones ``pathspec`` rejects.

    A single bad line (a lone ``!``, a trailing backslash as in a Windows-style ``bin\\``,
    a reversed range ``[z-a]``) made ``GitIgnoreSpec.from_lines`` raise, and with it every
    file-list and index query of the whole project. Git itself skips such lines.
    """
    return GitIgnoreSpec.from_lines(valid_lines(lines, source))


def valid_lines(lines: Sequence[str], source: str = "") -> Sequence[str]:
    """``lines`` without the ones :func:`compile_lines` would skip (each one logged)."""
    try:
        GitIgnoreSpec.from_lines(lines)
    except ValueError, re.error:
        pass
    else:
        return lines
    good: list[str] = []
    for n, line in enumerate(lines, 1):
        try:
            GitIgnoreSpec.from_lines([line])
        except (ValueError, re.error) as e:
            log.warning("ignoring invalid pattern %r (%s line %d): %s", line, source or "?", n, e)
            continue
        good.append(line)
    return good


class IgnoreRules:
    def __init__(
        self,
        root: str | os.PathLike[str],
        excludes: Iterable[str] = (),
        *,
        builtin: Sequence[str] = BUILTIN_IGNORES,
        builtin_paths: Sequence[str] = BUILTIN_PATHS,
        use_ignore_files: bool = True,
        git: tuple[str, str] | None = None,
    ) -> None:
        self.root = os.path.abspath(os.fspath(root))
        self.builtin = frozenset(builtin)
        self.builtin_paths = tuple(p.strip("/") for p in builtin_paths if p.strip("/"))
        self.excludes = clean_excludes(excludes)
        self.use_ignore_files = use_ignore_files
        self._exclude_spec = (
            compile_lines(self.excludes, "project exclude") if self.excludes else None
        )
        # (prefix to prepend to root-relative paths, spec) for ignore files *above* the root,
        # deepest first, then .git/info/exclude
        self._outer: list[tuple[str, GitIgnoreSpec]] = []
        self._specs: dict[str, GitIgnoreSpec | None] = {}
        self._dir_cache: dict[str, bool] = {}
        if use_ignore_files:
            self._load_outer(git if git is not None else find_git_dir(self.root))

    @classmethod
    def for_root(
        cls,
        root: str | os.PathLike[str],
        extra_excludes: Iterable[str] = (),
        *,
        use_ignore_files: bool = True,
    ) -> IgnoreRules:
        return cls(root, extra_excludes, use_ignore_files=use_ignore_files)

    # -- loading -----------------------------------------------------------------------

    def _load_outer(self, git: tuple[str, str] | None) -> None:
        if git is None:
            return
        top, common = git
        top = os.path.abspath(top)
        try:
            rel_root = os.path.relpath(self.root, top)
        except ValueError:  # different drive
            return
        if rel_root.startswith(".."):
            return
        rel_root = "" if rel_root == "." else rel_root.replace(os.sep, "/")
        parts = rel_root.split("/") if rel_root else []
        # parent dirs from the root's parent up to the work tree top (deepest first)
        for depth in range(len(parts) - 1, -1, -1):
            d = os.path.join(top, *parts[:depth])
            spec = self._read_dir_spec(d)
            if spec is not None:
                prefix = "/".join(parts[depth:]) + "/"
                self._outer.append((prefix, spec))
        exclude = os.path.join(common, "info", "exclude")
        lines = _read_lines(exclude)
        if lines:
            spec = compile_lines(lines, exclude)
            if spec.patterns:
                self._outer.append((rel_root + "/" if rel_root else "", spec))

    @staticmethod
    def _read_dir_spec(abs_dir: str) -> GitIgnoreSpec | None:
        lines: list[str] = []
        for name in IGNORE_FILES:
            path = os.path.join(abs_dir, name)
            got = _read_lines(path)
            if got:
                lines.extend(valid_lines(got, path))
        if not lines:
            return None
        spec = GitIgnoreSpec.from_lines(lines)
        return spec if spec.patterns else None

    def _spec(self, rel_dir: str) -> GitIgnoreSpec | None:
        try:
            return self._specs[rel_dir]
        except KeyError:
            pass
        abs_dir = os.path.join(self.root, *rel_dir.split("/")) if rel_dir else self.root
        spec = self._read_dir_spec(abs_dir)
        self._specs[rel_dir] = spec
        return spec

    def invalidate(self, rel_dir: str | None = None) -> None:
        """Forget cached ignore files (all, or the one in ``rel_dir``) and cached decisions."""
        if rel_dir is None:
            self._specs.clear()
        else:
            self._specs.pop(rel_dir.strip("/"), None)
        self._dir_cache.clear()

    # -- queries ---------------------------------------------------------------------------

    def _builtin_path(self, rel: str) -> bool:
        """``rel`` is a built-in path or below one, at any depth (a nested project's
        ``.untitled/local`` is editor state too)."""
        if not self.builtin_paths:
            return False
        wrapped = f"/{rel}/"
        return any(f"/{p}/" in wrapped for p in self.builtin_paths)

    def is_excluded(self, rel: str, is_dir: bool) -> bool:
        """Built-in names and paths + project excludes only (what ``rg --glob !…``
        receives)."""
        rel = rel.strip("/")
        if not rel:
            return False
        if self.builtin and not self.builtin.isdisjoint(rel.split("/")):
            return True
        if self._builtin_path(rel):
            return True
        spec = self._exclude_spec
        return spec is not None and spec.match_file(rel + "/" if is_dir else rel)

    def is_ignored(self, rel: str, is_dir: bool) -> bool:
        """Full decision for a root-relative path (``/`` separators), ancestors included."""
        rel = rel.strip("/")
        if not rel:
            return False
        if self.is_excluded(rel, is_dir):
            return True
        if not self.use_ignore_files:
            return False
        cut = rel.rfind("/")
        if cut >= 0 and self._dir_ignored(rel[:cut]):
            return True
        return self._decide(rel, is_dir)

    def is_ignored_entry(self, parent_rel: str, name: str, is_dir: bool) -> bool:
        """Fast path for walkers: ``parent_rel`` is known not to be ignored."""
        if name in self.builtin:
            return True
        rel = f"{parent_rel}/{name}" if parent_rel else name
        if self._builtin_path(rel):
            return True
        spec = self._exclude_spec
        if spec is not None and spec.match_file(rel + "/" if is_dir else rel):
            return True
        return self.use_ignore_files and self._decide(rel, is_dir)

    def _dir_ignored(self, rel_dir: str) -> bool:
        cached = self._dir_cache.get(rel_dir)
        if cached is not None:
            return cached
        cut = rel_dir.rfind("/")
        result = (cut >= 0 and self._dir_ignored(rel_dir[:cut])) or self._decide(rel_dir, True)
        self._dir_cache[rel_dir] = result
        return result

    def _decide(self, rel: str, is_dir: bool) -> bool:
        target = rel + "/" if is_dir else rel
        # ignore files inside the root, deepest directory first
        cut = rel.rfind("/")
        while True:
            d = rel[:cut] if cut >= 0 else ""
            spec = self._spec(d)
            if spec is not None:
                sub = target[cut + 1 :] if cut >= 0 else target
                verdict = spec.check_file(sub).include
                if verdict is not None:
                    return verdict
            if cut < 0:
                break
            cut = rel.rfind("/", 0, cut)
        for prefix, spec in self._outer:
            verdict = spec.check_file(prefix + target).include
            if verdict is not None:
                return verdict
        return False

    def rg_globs(self) -> list[str]:
        """``--glob`` arguments for ripgrep implementing built-ins + project excludes (a
        built-in path at any depth: ``**/``)."""
        paths = [f"**/{p}" for p in self.builtin_paths]
        return [f"!{p}" for p in (*sorted(self.builtin), *paths, *self.excludes)]
