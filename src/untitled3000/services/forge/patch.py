"""Review comments in a change request's diff as text (the diff tab): new comments from
selected rows, existing threads placed on rows. Pure; the git lookups GitLab's threads of
other versions need are in :meth:`ForgeRepo.threads_in_patch
<untitled3000.services.forge.provider.ForgeRepo.threads_in_patch>`.

The rows come from :mod:`untitled3000.core.patch_lines` (the text of the tab, built from the
change request's :class:`ChangedFile` patches in order, so ``PatchMap.files[i]`` is
``files[i]``).

* **New comment** (:func:`position_from_patch`): the range's two ends with their own sides
  — a removed row is the old side (GitHub ``LEFT``, GitLab ``old_line``), an added row the
  new side (``RIGHT`` / ``new_line``), a context row the new side with both numbers.
* **Existing thread** (:func:`place_threads`): the row that shows the thread's line on its
  side (the last line of a range). A thread is placed only where this diff still shows the
  commented line: GitHub threads carry the diff excerpt they were made on (``diff_hunk``),
  whose last line must equal the row's text; a GitLab thread made on this very version
  (``position.head_sha`` = the diff's head) is placed as it is; one made on another version
  only when the commented line's text (from git, ``texts``) equals the row's. Everything
  else stays in the pane only.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from untitled3000.core.gitdiff import DiffLine
from untitled3000.core.patch_lines import PatchLine, PatchMap, PatchRange
from untitled3000.services.forge.models import (
    ChangedFile,
    ChangeRequest,
    DiffPosition,
    ReviewThread,
)
from untitled3000.services.forge.provider import position_from_diff


@dataclass(frozen=True, slots=True)
class PatchThread:
    """A review thread on a row of the diff text (``row`` None: not shown in this diff)."""

    thread: ReviewThread
    row: int | None
    reason: str = ""  # why there is no row


def file_index(files: Sequence[ChangedFile], path: str | None) -> int | None:
    """The index of the changed file shown under ``path`` (new or old path)."""
    if path is None:
        return None
    for i, f in enumerate(files):
        if path in (f.path, f.old_path):
            return i
    return None


def patch_text(files: Sequence[ChangedFile]) -> str:
    """The diff tab's text: each file's headers + hunks as a unified diff, in order (a
    binary file / one without a patch gets a note row instead of hunks)."""
    out: list[str] = []
    for f in files:
        old = f.old_path or f.path
        a = "/dev/null" if f.status == "added" else f"a/{old}"
        b = "/dev/null" if f.status == "deleted" else f"b/{f.path}"
        out.append(f"diff --git a/{old} b/{f.path}\n--- {a}\n+++ {b}\n")
        if f.binary:
            out.append("(binary file)\n")
        elif f.patch is None:
            out.append("(the diff is too large to show — open the change request in the browser)\n")
        else:
            out.append(f.patch if f.patch.endswith("\n") else f.patch + "\n")
    return "".join(out)


def suggestion_allowed(rng: PatchRange) -> bool:
    """A suggested change replaces lines of the new version: only when both ends of the
    comment are on the new side."""
    return rng.start.side == "new" and rng.end.side == "new"


def _diff_line(pl: PatchLine) -> DiffLine:
    return DiffLine(pl.kind, pl.text.encode("utf-8", "surrogateescape"), pl.old_line, pl.new_line)


def position_from_patch(cr: ChangeRequest, file: ChangedFile, rng: PatchRange) -> DiffPosition:
    """The position of a new comment on ``rng`` (rows of ``file`` in a diff tab), with the
    diff refs of ``cr`` — the version the diff was read from."""
    start = _diff_line(rng.start) if rng.is_range else None
    return position_from_diff(cr, file, _diff_line(rng.end), start)


def commented_text(thread: ReviewThread) -> str | None:
    """The commented line's text as the host stored it: the last line of GitHub's
    ``diff_hunk`` (without its ``+`` / ``-`` / `` `` prefix); None when there is none."""
    rows = [r.removesuffix("\r") for r in thread.diff_hunk.split("\n")]
    while rows and (rows[-1] == "" or rows[-1].startswith("\\")):
        rows.pop()
    if not rows or rows[-1].startswith("@@"):
        return None
    return rows[-1][1:]


def needs_text(thread: ReviewThread, head_sha: str) -> bool:
    """A GitLab thread of another version of the change request: placing it needs the
    commented line's text from git (:func:`place_threads` ``texts``)."""
    p = thread.position
    return (
        thread.path is not None
        and commented_text(thread) is None
        and p is not None
        and bool(p.head_sha)
        and p.head_sha != head_sha
    )


def place_threads(
    pmap: PatchMap,
    files: Sequence[ChangedFile],
    threads: Sequence[ReviewThread],
    *,
    head_sha: str,
    texts: Mapping[str, str | None] | None = None,
) -> list[PatchThread]:
    """Every thread with its row in the diff text (see the module docstring); ``head_sha``
    = the head commit the diff was read at, ``texts`` = thread id → the commented line's
    text (GitLab threads of other versions)."""
    out: list[PatchThread] = []
    for t in threads:
        out.append(_place(pmap, files, t, head_sha, texts or {}))
    return out


def _place(
    pmap: PatchMap,
    files: Sequence[ChangedFile],
    t: ReviewThread,
    head_sha: str,
    texts: Mapping[str, str | None],
) -> PatchThread:
    fi = file_index(files, t.path)
    if fi is None:
        return PatchThread(t, None, "the thread is not on a file of this diff")
    line = t.line if t.line is not None else t.original_line
    if not line:
        return PatchThread(t, None, "the comment is on the whole file")
    pl = pmap.find(fi, t.side, line)
    if pl is None:
        return PatchThread(t, None, "the commented line is not in this diff")
    expect = commented_text(t)
    if expect is None and t.id in texts:
        expect = texts[t.id]
        if expect is None:
            return PatchThread(t, None, "the commented version is not available locally")
    if expect is not None:
        if pl.text != expect:
            return PatchThread(t, None, "the commented line is not in this diff any more")
        return PatchThread(t, pl.row)
    p = t.position
    if p is not None and p.head_sha and head_sha and p.head_sha != head_sha:
        return PatchThread(t, None, "made on another version of the change request")
    if p is None and t.outdated:
        return PatchThread(t, None, "outdated")
    return PatchThread(t, pl.row)
