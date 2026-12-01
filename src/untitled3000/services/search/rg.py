"""ripgrep backend: ``rg --json`` streamed and parsed incrementally.

rg JSON quirks handled here (ripgrep 14 to 16, Windows):

* ``path``, ``lines`` and ``submatches[].match`` are ``{"text": …}`` for valid UTF-8 and
  ``{"bytes": <base64>}`` otherwise (e.g. cp1250 files, odd file names).
* ``start``/``end`` of submatches are **byte** offsets into the raw line bytes.
* ``lines.text`` includes the line terminator (``\\n`` or ``\\r\\n``).
* ``--path-separator`` is ignored by ``--json``: on Windows paths come with ``\\`` (and with
  ``/`` for parts given on the command line). We normalise to ``/``.
* Exit code 1 means "no matches", 2 means errors — possibly with partial results (unreadable
  files) or none at all (regex syntax error → stderr).
* Whitelist globs (``-g '*.py'``) override ``.gitignore`` for *files* (ignored directories are
  still pruned), so with includes we re-check matched files against :class:`IgnoreRules`.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import sys
from collections.abc import Callable
from typing import Any

from untitled3000.core.file_index import (
    RG_COMMON_ARGS,
    BatchCallback,
    RgError,
    decode_path,
    norm_rel,
)
from untitled3000.core.ignore import IgnoreRules
from untitled3000.core.textfile import system_encoding
from untitled3000.services.process import iter_lines, read_capped, running
from untitled3000.services.search.model import (
    LineMatch,
    SearchError,
    SearchQuery,
    SearchScope,
    char_offsets,
    make_line,
    strip_eol,
)

IS_WINDOWS = sys.platform == "win32"
MAX_STDERR = 1 << 16

log = logging.getLogger(__name__)


def rg_files_argv(rg: str, rules: IgnoreRules, subdir: str = "") -> list[str]:
    argv = [rg, "--files", *RG_COMMON_ARGS, "--path-separator", "/"]
    if not rules.use_ignore_files:
        argv.append("--no-ignore")
    for g in rules.rg_globs():
        argv += ["--glob", g]
    if subdir:
        argv += ["--", subdir]
    return argv


async def list_files_rg(
    rg: str,
    root: str,
    rules: IgnoreRules,
    *,
    subdir: str = "",
    on_batch: BatchCallback | None = None,
) -> list[str]:
    """``rg --files`` in ``root`` (or its ``subdir``). Raises ``OSError`` if rg cannot start,
    :class:`RgError` if it fails without output."""
    out: list[str] = []
    async with running(rg_files_argv(rg, rules, subdir), cwd=root) as proc:
        assert proc.stdout is not None and proc.stderr is not None
        err_task = asyncio.ensure_future(read_capped(proc.stderr, 1 << 16))
        try:
            async for raw in iter_lines(proc.stdout):
                batch = [norm_rel(decode_path(b)) for b in raw if b]
                out.extend(batch)
                if on_batch is not None and batch:
                    on_batch(batch)
            rc = await proc.wait()
            err = await err_task
        finally:
            err_task.cancel()
    # 0 = files listed, 1 = nothing found, 2 = errors (e.g. unreadable dirs; output is partial)
    if rc == 2:
        msg = err.decode("utf-8", "replace").strip()
        if not out:
            raise RgError(msg or "rg --files failed")
        log.warning("rg --files in %s reported errors: %s", root, msg[:500])
    return out


def rg_search_argv(rg: str, query: SearchQuery, scope: SearchScope) -> list[str]:
    if not query.pattern:
        raise SearchError("empty search pattern")
    argv = [rg, "--json", *RG_COMMON_ARGS, "--crlf", "--max-filesize", str(query.max_filesize)]
    argv.append("--case-sensitive" if query.case_sensitive else "--ignore-case")
    if query.regex:
        argv += ["--engine", "auto"]
    else:
        argv.append("--fixed-strings")
    if query.whole_word:
        argv.append("--word-regexp")
    if query.context > 0:
        argv += ["--context", str(query.context)]
    if not scope.rules.use_ignore_files:
        argv.append("--no-ignore")
    # later globs win: includes first, then excludes so they always take precedence
    globs = [*query.include, *(f"!{g}" for g in query.exclude), *scope.rules.rg_globs()]
    for g in globs:
        argv += ["--glob", g]
    argv += ["--regexp", query.pattern]
    return argv


def _data_text(d: dict[str, Any] | None) -> tuple[str | None, bytes | None]:
    if not d:
        return None, None
    text = d.get("text")
    if text is not None:
        return text, None
    raw = d.get("bytes")
    return None, base64.b64decode(raw) if raw is not None else b""


class RgJsonParser:
    """Turns ``rg --json`` lines into :class:`LineMatch` objects for one :class:`SearchScope`."""

    def __init__(self, scope: SearchScope, query: SearchQuery) -> None:
        self.scope = scope
        self.recheck_ignored = bool(query.include) and scope.rules.use_ignore_files
        self.fallback_encoding = system_encoding()
        self.stats: dict[str, Any] | None = None
        self._ignored: dict[str, bool] = {}

    def _rel(self, d: dict[str, Any]) -> str:
        text, raw = _data_text(d.get("path"))
        p = text if text is not None else decode_path(raw or b"")
        if IS_WINDOWS:
            p = p.replace("\\", "/")
        while p.startswith("./"):
            p = p[2:]
        return p

    def feed(self, raw_line: bytes) -> LineMatch | None:
        if not raw_line:
            return None
        msg = json.loads(raw_line)
        kind = msg.get("type")
        if kind == "match" or kind == "context":
            return self._line(msg["data"], kind == "context")
        if kind == "summary":
            self.stats = msg.get("data", {}).get("stats")
        return None  # begin / end

    def _line(self, d: dict[str, Any], is_context: bool) -> LineMatch | None:
        rel = self._rel(d)
        if self.recheck_ignored:
            ign = self._ignored.get(rel)
            if ign is None:
                ign = self._ignored[rel] = self.scope.rules.is_ignored(rel, False)
            if ign:
                return None
        text, raw = _data_text(d.get("lines"))
        subs = d.get("submatches") or ()
        if text is not None:
            spans = _char_spans_utf8(text, subs)
        else:
            raw = raw or b""
            text = raw.decode(self.fallback_encoding, "replace")
            spans = _char_spans(raw, subs, self.fallback_encoding)
        line = strip_eol(text)
        n = len(line)
        spans = [(min(s, n), min(e, n)) for s, e in spans]
        return make_line(
            self.scope.root,
            rel,
            int(d.get("line_number") or 0),
            line,
            spans,
            is_context=is_context or not spans,
        )


def _char_spans_utf8(text: str, subs: Any) -> list[tuple[int, int]]:
    if text.isascii():
        return [(int(s["start"]), int(s["end"])) for s in subs]
    return _char_spans(text.encode("utf-8", "surrogatepass"), subs, "utf-8")


def _char_spans(raw: bytes, subs: Any, encoding: str) -> list[tuple[int, int]]:
    """rg's byte spans → char spans of ``raw`` decoded (one pass, see ``char_offsets``)."""
    pairs = [(int(s["start"]), int(s["end"])) for s in subs]
    at = char_offsets(raw, (p for pair in pairs for p in pair), encoding)
    return [(at[s], at[e]) for s, e in pairs]


async def search_rg(
    rg: str,
    scope: SearchScope,
    query: SearchQuery,
    emit: Callable[[LineMatch], bool],
    *,
    on_chunk: Callable[[], None] | None = None,
) -> tuple[dict[str, Any] | None, list[str], bool]:
    """Run rg in ``scope.root``; ``emit`` returns False to stop early (rg is killed).

    Returns ``(rg summary stats or None, stderr lines, stopped_early)``. Raises ``OSError``
    if rg cannot start and :class:`SearchError` if it fails without producing results.
    """
    argv = rg_search_argv(rg, query, scope)
    parser = RgJsonParser(scope, query)
    produced = False
    stopped = False
    async with running(argv, cwd=scope.root) as proc:
        assert proc.stdout is not None and proc.stderr is not None
        err_task = asyncio.ensure_future(read_capped(proc.stderr, MAX_STDERR))
        try:
            async for lines in iter_lines(proc.stdout):
                for raw in lines:
                    lm = parser.feed(raw)
                    if lm is None:
                        continue
                    produced = True
                    if not emit(lm):
                        stopped = True
                        break
                if stopped:
                    break
                if on_chunk is not None:
                    on_chunk()
            if stopped:
                rc = None
                err = b""
            else:
                rc = await proc.wait()
                err = await err_task
        finally:
            err_task.cancel()
    errors = [ln for ln in err.decode("utf-8", "replace").splitlines() if ln.strip()]
    if rc == 2 and not produced and parser.stats is None:
        # rg gave up before searching (regex syntax error, bad glob, unknown flag)
        raise SearchError("\n".join(errors) or "rg failed")
    return parser.stats, errors, stopped
