"""Failed Code Review operations as Problems pane entries (pure logic; no wx, no I/O).

A forge operation the user started (approve, submit a review, comment, merge, check out …)
that fails used to leave only a status-bar message that vanished after a few seconds. Now it
also becomes an *entry* here, shown in the Problems pane under the source ``Code Review``:

* an **operation** entry: what failed, the host's message, the hint and the change request it
  was about (``!330 title``). It leaves when the same kind of operation on the same change
  request succeeds, or on a user refresh (:meth:`ReviewProblemLog.clear_operations`).
* a **load** entry: the periodic background reload could not reach the host. At most one per
  repository, replaced in place (a later failure does not add another), removed by the next
  successful load. It never piles up while the user does nothing.

The list is capped (:data:`MAX_ENTRIES`, oldest dropped first). Messages are the ones the
forge errors already redact; nothing here ever sees argv, stdin or tokens.

:func:`diagnostic_for` / :func:`uri_for` turn an entry into a
:class:`~untitled3000.core.diagnostics.Diagnostic` of a ``DiagnosticStore`` (a pseudo URI per
entry; the Problems pane recognises the scheme and activates the change request instead of
opening a file).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from untitled3000.core.diagnostics import Diagnostic, Severity
from untitled3000.core.textpos import Pos, Span

SOURCE = "Code Review"
SCHEME = "forge-review:"
MAX_ENTRIES = 50

type Kind = Literal["operation", "load"]


@dataclass(frozen=True, slots=True)
class ReviewProblem:
    id: int
    kind: Kind
    repo: str  # the repository's key (one forge state)
    what: str  # "Submitting the review" (operations); "" for a load
    message: str
    hint: str = ""
    number: int | None = None  # the change request's number
    ref: str = ""  # "!330"
    title: str = ""  # the change request's title

    @property
    def subject(self) -> str:
        """``!330 title`` (``""`` when the operation was not about one change request)."""
        return f"{self.ref} {self.title}".strip()


def uri_of_id(entry_id: int) -> str:
    """Zero-padded: the Problems pane sorts rows by URI, so entries stay in order."""
    return f"{SCHEME}{entry_id:06d}"


def uri_for(p: ReviewProblem) -> str:
    return uri_of_id(p.id)


def is_review_uri(uri: str) -> bool:
    return uri.startswith(SCHEME)


def id_of(uri: str) -> int | None:
    """The entry id of a pseudo URI (None when it is not one of ours)."""
    if not is_review_uri(uri):
        return None
    try:
        return int(uri[len(SCHEME) :])
    except ValueError:
        return None


def text_for(p: ReviewProblem) -> str:
    """The one-line message shown in the Problems pane."""
    if p.kind == "load":
        head = "Cannot load the pull / merge requests"
    else:
        head = f"{p.what} failed" if p.what else "Code review operation failed"
    if p.subject:
        head = f"{p.subject}: {head}"
    out = f"{head}: {p.message}" if p.message else head
    if p.hint:
        out += f" — {p.hint}"
    return out


def diagnostic_for(p: ReviewProblem) -> Diagnostic:
    sev = Severity.WARNING if p.kind == "load" else Severity.ERROR
    return Diagnostic(Span(Pos(0, 0), Pos(0, 0)), text_for(p), sev, source=SOURCE, server=SOURCE)


def short_pointer(text: str) -> str:
    """A status-bar message ending with the pointer to the Problems pane."""
    return f"{text} (see Problems)"


def operation_key(what: str) -> str:
    """A label such as ``"Submitting the review…"`` → the kind of operation it names."""
    return what.strip().rstrip("….").strip()


class RepoViewers:
    """Which repository each window shows (a window is any hashable id).

    Problems entries belong to a repository: they are visible only in windows that show it
    (:meth:`shows`) and leave when the last such window closes or moves to another repository
    (:meth:`set` / :meth:`drop` return the repositories that lost their last viewer)."""

    def __init__(self) -> None:
        self._of: dict[int, str | None] = {}

    def key_of(self, viewer: int) -> str | None:
        return self._of.get(viewer)

    def shows(self, viewer: int, repo: str) -> bool:
        return bool(repo) and self._of.get(viewer) == repo

    def set(self, viewer: int, key: str | None) -> list[str]:
        """``viewer`` now shows ``key`` (None = no repository). Returns the repositories
        nobody shows any more."""
        old = self._of.get(viewer)
        self._of[viewer] = key
        return self._released(old)

    def drop(self, viewer: int) -> list[str]:
        """The window is gone."""
        if viewer not in self._of:
            return []
        old = self._of.pop(viewer)
        return self._released(old)

    def _released(self, old: str | None) -> list[str]:
        if old is None or old in self._of.values():
            return []
        return [old]


class ReviewProblemLog:
    """The entries, newest last. Mutators return True when the list changed."""

    def __init__(self, max_entries: int = MAX_ENTRIES) -> None:
        self.max = max_entries
        self._entries: list[ReviewProblem] = []
        self._next = 1

    def entries(self) -> list[ReviewProblem]:
        return list(self._entries)

    def __len__(self) -> int:
        return len(self._entries)

    def add_operation(
        self,
        repo: str,
        what: str,
        message: str,
        hint: str = "",
        *,
        number: int | None = None,
        ref: str = "",
        title: str = "",
    ) -> ReviewProblem:
        """A failed operation. The same operation failing again on the same change request
        replaces its earlier entry (it moves to the end) instead of adding a copy."""
        what = operation_key(what)
        self._entries = [
            e
            for e in self._entries
            if not (
                e.kind == "operation" and e.repo == repo and e.what == what and e.number == number
            )
        ]
        p = ReviewProblem(self._take(), "operation", repo, what, message, hint, number, ref, title)
        self._entries.append(p)
        self._trim()
        return p

    def set_load_failure(self, repo: str, message: str, hint: str = "") -> ReviewProblem:
        """The background load of ``repo`` failed: one entry per repository, replaced in
        place (same id and position when there already is one)."""
        for i, e in enumerate(self._entries):
            if e.kind == "load" and e.repo == repo:
                p = ReviewProblem(e.id, "load", repo, "", message, hint)
                self._entries[i] = p
                return p
        p = ReviewProblem(self._take(), "load", repo, "", message, hint)
        self._entries.append(p)
        self._trim()
        return p

    def clear_operation(self, repo: str, what: str, number: int | None = None) -> bool:
        """The same kind of operation on the same change request succeeded."""
        what = operation_key(what)
        return self._drop(
            lambda e: (
                e.kind == "operation" and e.repo == repo and e.what == what and e.number == number
            )
        )

    def clear_operations(self, repo: str) -> bool:
        """A user refresh: every operation entry of ``repo`` (load entries stay until a load
        succeeds)."""
        return self._drop(lambda e: e.kind == "operation" and e.repo == repo)

    def clear_load(self, repo: str) -> bool:
        """A load of ``repo`` succeeded."""
        return self._drop(lambda e: e.kind == "load" and e.repo == repo)

    def clear_repo(self, repo: str) -> bool:
        return self._drop(lambda e: e.repo == repo)

    def get(self, entry_id: int) -> ReviewProblem | None:
        return next((e for e in self._entries if e.id == entry_id), None)

    # -- internals --------------------------------------------------------------------------
    def _take(self) -> int:
        n = self._next
        self._next += 1
        return n

    def _trim(self) -> None:
        extra = len(self._entries) - self.max
        if extra > 0:
            del self._entries[:extra]

    def _drop(self, match: Callable[[ReviewProblem], bool]) -> bool:
        keep = [e for e in self._entries if not match(e)]
        changed = len(keep) != len(self._entries)
        self._entries = keep
        return changed
