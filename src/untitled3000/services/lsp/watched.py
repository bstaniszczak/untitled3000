"""File watcher events → ``workspace/didChangeWatchedFiles`` changes.

The project's tree watch (``ui/project_index.py``) reports what changed on disk; the LSP hub
batches the changes per project and hands them to ``LspManager.files_changed``, which sends
each server the ones its registered watchers' globs match.
"""

from __future__ import annotations

from collections.abc import Iterable

from untitled3000.core.watch import Changed, Created, Deleted, Moved, TreeEvent
from untitled3000.services.lsp import types as T
from untitled3000.services.lsp.uris import path_to_uri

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
