"""File watcher events → ``workspace/didChangeWatchedFiles`` changes.

The project's tree watch (``ui/project_index.py``) reports what changed on disk; the LSP hub
batches the changes per project and hands them to ``LspManager.files_changed``, which sends
each server the ones its registered watchers' globs match.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterable
from pathlib import Path

from untitled3000.core.paths import normalize_path
from untitled3000.core.watch import Changed, Created, Deleted, Moved, TreeEvent
from untitled3000.services.lsp import types as T
from untitled3000.services.lsp.globs import glob_match
from untitled3000.services.lsp.uris import path_to_uri, uri_to_path

type FileChange = tuple[str, int]  # (uri, FileChangeType)


def file_changes(ev: TreeEvent) -> list[FileChange]:
    """The changes one tree event means (a rename: the old file deleted, the new one
    created; a lost-events rescan: none — the servers cannot be told what changed)."""
    match ev:
        case Created(path=path):
            return [(path_to_uri(path), T.FileChangeType.Created)]
        case Changed(path=path):
            return [(path_to_uri(path), T.FileChangeType.Changed)]
        case Deleted(path=path):
            return [(path_to_uri(path), T.FileChangeType.Deleted)]
        case Moved(path=path, dest=dest):
            return [
                (path_to_uri(path), T.FileChangeType.Deleted),
                (path_to_uri(dest), T.FileChangeType.Created),
            ]
        case _:
            return []


def coalesce(changes: Iterable[FileChange]) -> list[FileChange]:
    """One change per file, in the order files were first touched: created then changed is
    created; created then deleted is nothing (the server never saw it); deleted then
    created is changed; otherwise the last kind wins."""
    out: dict[str, int | None] = {}
    for uri, kind in changes:
        before = out.get(uri)
        if before == T.FileChangeType.Created and kind == T.FileChangeType.Changed:
            continue
        if before == T.FileChangeType.Created and kind == T.FileChangeType.Deleted:
            out[uri] = None
        elif before == T.FileChangeType.Deleted and kind == T.FileChangeType.Created:
            out[uri] = T.FileChangeType.Changed
        else:
            out[uri] = kind
    return [(uri, kind) for uri, kind in out.items() if kind is not None]


def watch_match(w: T.FileSystemWatcher, uri: str, typ: int, root: Path) -> bool:
    """Does the server's registered watcher ``w`` want this change of ``uri``? ``root``:
    the project folder (a plain glob pattern is also tried relative to it)."""
    try:
        return _watch_match_unsafe(w, uri, typ, root)
    except KeyError, TypeError, AttributeError, ValueError:
        return False  # a malformed watcher from the server matches nothing


def _watch_match_unsafe(w: T.FileSystemWatcher, uri: str, typ: int, root: Path) -> bool:
    kind = w.get("kind", T.WatchKind.Create | T.WatchKind.Change | T.WatchKind.Delete)
    bit = {
        T.FileChangeType.Created: T.WatchKind.Create,
        T.FileChangeType.Changed: T.WatchKind.Change,
        T.FileChangeType.Deleted: T.WatchKind.Delete,
    }.get(typ, 0)
    if not kind & bit:
        return False
    path = uri_to_path(uri)
    if path is None:
        return False
    pattern = w["globPattern"]
    if isinstance(pattern, str):
        candidates = [path.as_posix()]
        with contextlib.suppress(ValueError):
            candidates.append(normalize_path(path).relative_to(root).as_posix())
        return any(glob_match(pattern, p) for p in candidates)
    base = pattern["baseUri"]
    base_uri = base if isinstance(base, str) else base["uri"]
    base_path = uri_to_path(base_uri)
    if base_path is None:
        return False
    try:
        rel = normalize_path(path).relative_to(normalize_path(base_path))
    except ValueError:
        return False
    return glob_match(pattern["pattern"], rel.as_posix())
