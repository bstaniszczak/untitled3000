"""Pure-Python find in files (no ripgrep): ``re`` over files in a worker thread.

Same semantics as the rg backend where it matters: per-line matching (a match never spans
lines; ``$`` matches before ``\\r\\n``), binary files (NUL in the first 8 KiB) and files over
``max_filesize`` skipped, ignore rules + include/exclude globs applied. Differences: Python
``re`` syntax instead of Rust regex/PCRE2; files are decoded like the editor does (BOM → UTF-8
→ system code page) and lines split on ``\\n`` only.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterable

from pathspec import GitIgnoreSpec

from untitled3000.core.file_index import list_files_walk
from untitled3000.core.textfile import decode_bytes, looks_binary
from untitled3000.services.search.model import LineMatch, SearchQuery, SearchScope, make_line


class FallbackStats:
    __slots__ = ("errors", "files_searched")

    def __init__(self) -> None:
        self.files_searched = 0
        self.errors: list[str] = []


def _candidate_files(
    scope: SearchScope, query: SearchQuery, cancel: threading.Event
) -> Iterable[str]:
    files = scope.files
    if files is None:
        files = list_files_walk(scope.root, scope.rules, cancel=cancel)
    inc = GitIgnoreSpec.from_lines(query.include) if query.include else None
    exc = GitIgnoreSpec.from_lines(query.exclude) if query.exclude else None
    for rel in files:
        if inc is not None and not inc.match_file(rel):
            continue
        if exc is not None and exc.match_file(rel):
            continue
        yield rel


def search_python(
    scope: SearchScope,
    query: SearchQuery,
    emit: Callable[[LineMatch], bool],
    *,
    cancel: threading.Event,
    stats: FallbackStats,
    after_file: Callable[[], None] | None = None,
) -> bool:
    """Blocking search of one scope. ``emit`` returns False to stop. Returns True if stopped
    early (by ``emit`` or ``cancel``)."""
    rx = query.python_regex()
    # Whole-file prefilter: with re.M every per-line match is also a whole-text match (only
    # \A / \Z differ), so files without a hit are skipped without splitting lines.
    pre = query.python_regex(multiline=True)
    ctx = max(0, query.context)
    for rel in _candidate_files(scope, query, cancel):
        if cancel.is_set():
            return True
        path = os.path.join(scope.root, *rel.split("/"))
        try:
            if os.path.getsize(path) > query.max_filesize:
                continue
            with open(path, "rb") as f:
                data = f.read(query.max_filesize + 1)
        except OSError as e:
            stats.errors.append(f"{rel}: {e.strerror or e}")
            continue
        stats.files_searched += 1
        if len(data) > query.max_filesize or looks_binary(data):
            continue
        text = decode_bytes(data)[0]
        if "\r\n" in text:
            text = text.replace("\r\n", "\n")
        if pre.search(text) is None:
            continue
        lines = text.split("\n")
        if len(lines) > 1 and lines[-1] == "":
            lines.pop()  # a trailing newline does not start another line
        hits: list[tuple[int, list[tuple[int, int]]]] = []
        for i, line in enumerate(lines):
            spans = [m.span() for m in rx.finditer(line)]
            if spans:
                hits.append((i, spans))
        if not hits:
            continue
        if _emit_file(scope.root, rel, lines, hits, ctx, emit):
            return True
        if after_file is not None:
            after_file()
    return False


def _emit_file(
    root: str,
    rel: str,
    lines: list[str],
    hits: list[tuple[int, list[tuple[int, int]]]],
    ctx: int,
    emit: Callable[[LineMatch], bool],
) -> bool:
    """Emit matches (+ context lines) in line order. Returns True if ``emit`` said stop."""
    last = len(lines) - 1
    done = -1  # highest line index already emitted
    hit_at = {i: spans for i, spans in hits}
    for i, _ in hits:
        for j in range(max(done + 1, i - ctx), min(last, i + ctx) + 1):
            spans = hit_at.get(j)
            if spans is None:
                if not emit(make_line(root, rel, j + 1, lines[j], (), is_context=True)):
                    return True
            elif not emit(make_line(root, rel, j + 1, lines[j], spans)):
                return True
            done = j
    return False
