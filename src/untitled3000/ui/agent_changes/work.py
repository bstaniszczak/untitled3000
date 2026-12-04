"""The runtime side of the "Agent changes" pane (no wx): listing, accepting and reverting
whole files. Coroutines for the ``AsyncRuntime``; the GUI part is ``review.py``.

**Revert** follows the store's one call order (``docs/dev/agent-changes.md``, "Accept and
revert"): :func:`plan_reverts` reads, right before planning, the bytes about to be
overwritten — an open tab's text encoded with its format, else the file (None: absent) —
and asks ``revert_plan``; the caller acts on ``plan.action`` only. A file that is open in
a tab is changed through its buffer on the GUI thread (one undo step, not saved); any other
file through :func:`apply_on_disk`, which checks the file is still what was planned with,
hands the content it replaces to the local history (reason ``revert``) and writes /
deletes it.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from untitled3000.core import agent_review as ar
from untitled3000.core.agent_changes import REASON_STALE, UNHASHED, Change, Checkpoint, RevertPlan
from untitled3000.core.diffdoc import from_texts
from untitled3000.core.textfile import TextFormat, write_bytes_file

if TYPE_CHECKING:
    from untitled3000.core.agent_changes import ChangeSet
    from untitled3000.services.agent_changes import AgentChanges

log = logging.getLogger(__name__)

#: files whose +/- lines are counted per listing (the rest show no counts)
COUNT_FILES = 200


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError, NotADirectoryError:
        return None


async def read(path: Path) -> bytes | None:
    return await asyncio.to_thread(_read, path)


# -- listing ---------------------------------------------------------------------------------
async def _counts(store: AgentChanges, change: Change, fallback: str) -> tuple[int, int] | None:
    before = await store.pre_image_bytes(change)
    if before is None and change.pre_image.exists is not False:
        return None  # unknown: nothing to count against
    now = await read(Path(change.path))
    if max(len(before or b""), len(now or b"")) > ar.COUNT_MAX_BYTES:
        return None

    def count() -> tuple[int, int]:
        fmt = ar.text_format(now, before, fallback)
        old = None if before is None else ar.decode(before, fmt)
        new = None if now is None else ar.decode(now, fmt)
        return ar.line_counts(from_texts(old, new))

    return await asyncio.to_thread(count)


async def list_rows(
    store: AgentChanges, root: Path, chosen: str | None, fallback: str
) -> tuple[list[Checkpoint], ChangeSet | None, list[ar.FileRow]]:
    """The project's checkpoints (newest first), the changes since ``chosen`` (else the
    newest) and the pane's rows."""
    cps = await store.checkpoints(root)
    cp = next((c for c in cps if c.id == chosen), cps[0] if cps else None)
    if cp is None:
        return cps, None, []
    cs = await store.changes(cp)
    rows: list[ar.FileRow] = []
    for i, change in enumerate(cs.changes):
        counts = None
        if i < COUNT_FILES:
            try:
                counts = await _counts(store, change, fallback)
            except Exception:
                log.debug("agent changes: no line counts for %s", change.path, exc_info=True)
        rows.append(ar.row_for(change, str(root), counts))
    return cps, cs, rows


# -- accept ----------------------------------------------------------------------------------
async def accept_files(
    store: AgentChanges, cp: Checkpoint, changes: Sequence[Change]
) -> list[tuple[str, str]]:
    """Accept whole files: the file's bytes now become its baseline, but only when they are
    what was listed (``current_digest``) — a change that arrived since stays in the review.
    Returns the failures ``(path, why)``."""
    failed: list[tuple[str, str]] = []
    for c in changes:
        now = await read(Path(c.path))
        digest = None if now is None else hashlib.sha256(now).hexdigest()
        if c.current_digest != UNHASHED and digest != c.current_digest:
            failed.append((c.path, REASON_STALE))
            continue
        if not await store.accept(cp, c.path, now):
            failed.append((c.path, "not accepted (the checkpoint is gone?)"))
    return failed


# -- revert ----------------------------------------------------------------------------------
@dataclass(slots=True)
class Target:
    """One file to revert; ``buffer``: the text and format of its open tab (None: not
    open, or the file is missing on disk — then the disk is what is replaced)."""

    change: Change
    buffer: tuple[str, TextFormat] | None = None


@dataclass(slots=True)
class Planned:
    target: Target
    plan: RevertPlan
    current: bytes | None  # what the plan was made with


async def plan_reverts(store: AgentChanges, targets: Sequence[Target]) -> list[Planned]:
    """Step 2 of the call order for every target (see the module docstring)."""
    out: list[Planned] = []
    for t in targets:
        current: bytes | None
        if t.buffer is not None:
            text, fmt = t.buffer
            try:
                current = await asyncio.to_thread(ar.encode, text, fmt)
            except UnicodeError:
                current = await read(Path(t.change.path))
        else:
            current = await read(Path(t.change.path))
        out.append(Planned(t, await store.revert_plan(t.change, current), current))
    return out


def _remove(path: Path) -> None:
    from untitled3000.core.fileops import has_recycle_bin, move_to_trash

    if has_recycle_bin(path):
        try:
            move_to_trash(path)
            return
        except Exception:
            log.warning("agent changes: %s not moved to the recycle bin", path, exc_info=True)
    path.unlink()


async def apply_on_disk(p: Planned, record: Callable[[Path, bytes], None]) -> str | None:
    """Write / delete a file that is not open in a tab (``plan.action`` write / delete).
    ``record(path, bytes)`` keeps the replaced content in the local history first. Returns
    why it failed (None: done)."""
    path = Path(p.target.change.path)
    action, data = p.plan.action, p.plan.data
    if action not in ("write", "delete") or (action == "write" and data is None):
        return p.plan.reason or ar.REVERT_NOTHING

    def work() -> str | None:
        now = _read(path)
        if now != p.current:
            return REASON_STALE
        if now is not None:
            record(path, now)
        if action == "delete":
            if now is not None:
                _remove(path)
            return None
        assert data is not None
        path.parent.mkdir(parents=True, exist_ok=True)
        write_bytes_file(path, data, atomic=True)
        return None

    try:
        return await asyncio.to_thread(work)
    except OSError as e:
        return str(e) or type(e).__name__
