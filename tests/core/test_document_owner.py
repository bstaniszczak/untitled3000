"""DocumentOwner: per-buffer state shared by every view of one document (no wx)."""

from __future__ import annotations

from untitled3000.core.buffer import Buffer
from untitled3000.core.document import DocumentOwner, live_view
from untitled3000.core.undo_journal import Op


class FakeView:
    def __init__(self, modified: bool = False) -> None:
        self.modified = modified

    def GetModify(self) -> bool:
        return self.modified


def test_new_owner_has_no_views_and_a_clean_state() -> None:
    b = Buffer()
    owner = DocumentOwner[FakeView](b)
    assert owner.buffer is b
    assert owner.view is None and owner.views == ()
    assert owner.change_counter == 0
    assert not owner.restored_dirty and not owner.journal_paused
    assert owner.lsp_doc is None and owner.git_doc is None
    assert not owner.records(FakeView())


def test_first_attached_view_records_until_it_detaches() -> None:
    owner = DocumentOwner[FakeView](Buffer())
    a, b = FakeView(), FakeView()
    owner.attach(a)
    owner.attach(b)
    owner.attach(a)  # idempotent
    assert owner.views == (a, b)
    assert owner.view is a
    assert owner.records(a) and not owner.records(b)
    owner.detach(a)
    assert owner.view is b and owner.records(b) and not owner.records(a)
    owner.detach(a)  # not attached: no-op
    owner.detach(b)
    assert owner.view is None and not owner.records(b)


def test_change_counter_counts_modifications_of_the_document() -> None:
    owner = DocumentOwner[FakeView](Buffer())
    assert owner.modified() == 1
    assert owner.modified() == 2
    assert owner.change_counter == 2


def test_journal_asks_the_recording_view_whether_the_document_is_clean() -> None:
    owner = DocumentOwner[FakeView](Buffer())
    assert owner.journal.is_clean is not None
    assert owner.journal.is_clean()  # no view: nothing modified
    a, b = FakeView(modified=True), FakeView(modified=False)
    owner.attach(a)
    owner.attach(b)
    assert not owner.journal.is_clean()  # asks a (the document's modify flag)
    owner.detach(a)
    assert owner.journal.is_clean()


def test_state_survives_a_view_change() -> None:
    """A tab moving to another window = a new view: the history and counters stay."""
    owner = DocumentOwner[FakeView](Buffer())
    old = FakeView()
    owner.attach(old)
    owner.journal.record(Op("i", 0, "abc", 3), start=True)
    owner.modified()
    owner.restored_dirty = True
    owner.lsp_doc, owner.git_doc = object(), object()
    lsp, git = owner.lsp_doc, owner.git_doc
    new = FakeView()
    owner.attach(new)
    owner.detach(old)
    assert owner.view is new
    assert len(owner.journal.steps) == 1
    assert owner.change_counter == 1 and owner.restored_dirty
    assert owner.lsp_doc is lsp and owner.git_doc is git


class _Widget(FakeView):
    """A view whose window can be destroyed (a destroyed wx window is falsy)."""

    def __init__(self, owner: DocumentOwner[_Widget]) -> None:
        super().__init__()
        self.owner = owner
        self.alive = True
        owner.attach(self)

    def __bool__(self) -> bool:
        return self.alive


def test_live_view_follows_a_moved_tab_and_ends_with_the_closed_one() -> None:
    owner = DocumentOwner[_Widget](Buffer())
    old = _Widget(owner)
    assert live_view(old) is old
    new = _Widget(owner)
    owner.detach(old)
    old.alive = False
    assert live_view(old) is new  # a callback that captured the old view
    new.alive = False  # the tab was closed
    assert live_view(old) is None and live_view(new) is None


def test_live_view_of_an_object_without_owner_is_itself() -> None:
    thing = FakeView()
    assert live_view(thing) is thing
