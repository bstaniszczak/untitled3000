"""The LSP hub's documents (ui/lsp/hub.py; no wx needed): one document shown in two views
stays open on the servers until the last view closes; a server's edit request goes to a
window that shows the project."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from untitled3000.services.lsp.uris import path_to_uri
from untitled3000.ui.lsp.hub import LspHub, ProjectLsp


class _Manager:
    def __init__(self) -> None:
        self.closed: list[str] = []
        self.stopped = False

    def close(self, uri: str) -> None:
        self.closed.append(uri)

    def stop(self) -> None:
        self.stopped = True


class _Frame:
    def __init__(self, name: str) -> None:
        self.name = name
        self.lsp = object()


class _View:
    def __init__(self, frame: _Frame) -> None:
        self.frame = frame

    def GetTopLevelParent(self) -> _Frame:
        return self.frame


class _App:
    def __init__(self, active: _Frame | None) -> None:
        self.active = active

    def active_window(self) -> _Frame | None:
        return self.active


def _hub(tmp_path: Path, active: _Frame | None = None) -> tuple[LspHub, ProjectLsp, _Manager]:
    hub = LspHub(_App(active))  # type: ignore[arg-type]
    manager = _Manager()
    proj = ProjectLsp(tmp_path, manager)  # type: ignore[arg-type]
    hub.projects[str(tmp_path).casefold()] = proj
    return hub, proj, manager


def test_a_document_in_two_views_closes_with_the_last(tmp_path: Path) -> None:
    hub, proj, manager = _hub(tmp_path)
    uri = path_to_uri(tmp_path / "a.py")
    first, second = _View(_Frame("w1")), _View(_Frame("w2"))
    hub.doc_opened(proj, uri, first)  # type: ignore[arg-type]
    hub.doc_opened(proj, uri, second)  # type: ignore[arg-type]
    hub.doc_closed(proj, uri, first)  # type: ignore[arg-type]
    # before: didClose went out and the project's servers stopped with the other tab open
    assert manager.closed == [] and not manager.stopped
    assert list(proj.docs.values()) == [second]
    hub.doc_closed(proj, uri, second)  # type: ignore[arg-type]
    assert manager.closed == [uri] and manager.stopped


def test_edit_requests_go_to_a_window_showing_the_project(tmp_path: Path) -> None:
    active = _Frame("active")
    hub, proj, _ = _hub(tmp_path, active)
    assert hub._window_for(proj) is active  # pyright: ignore[reportPrivateUsage]
    shown = _Frame("shown")
    hub.doc_opened(proj, path_to_uri(tmp_path / "a.py"), _View(shown))  # type: ignore[arg-type]
    assert hub._window_for(proj) is shown  # pyright: ignore[reportPrivateUsage]


def test_no_window_left_refuses_the_edit(tmp_path: Path) -> None:
    from untitled3000.services.lsp.events import ApplyEditRequest

    hub, proj, _ = _hub(tmp_path, None)
    replies: list[Any] = []
    ev = ApplyEditRequest("fake", {}, _reply=lambda *a: replies.append(a))
    hub._on_event(proj, ev)  # pyright: ignore[reportPrivateUsage]
    assert replies == [(False, "no window to apply the edit")]


def test_servers_of_a_loose_file_outlive_its_tab_for_a_while(tmp_path: Path) -> None:
    # browsing files without a project started and killed a set of servers per file (W-20)
    from untitled3000.core.async_bridge import ManualDispatcher
    from untitled3000.ui.lsp import hub as hub_mod

    hub, proj, manager = _hub(tmp_path)
    disp = ManualDispatcher()
    hub.app.dispatcher = disp  # type: ignore[attr-defined]
    proj.loose = True
    uri = path_to_uri(tmp_path / "a.py")
    view = _View(_Frame("w"))
    hub.doc_opened(proj, uri, view)  # type: ignore[arg-type]
    hub.doc_closed(proj, uri, view)  # type: ignore[arg-type]
    assert manager.closed == [uri] and not manager.stopped
    disp.advance(hub_mod.LOOSE_RELEASE_S / 2)
    hub.doc_opened(proj, path_to_uri(tmp_path / "b.py"), view)  # type: ignore[arg-type]
    disp.advance(hub_mod.LOOSE_RELEASE_S)  # the timer was cancelled by the new document
    assert not manager.stopped
    hub.doc_closed(proj, path_to_uri(tmp_path / "b.py"), view)  # type: ignore[arg-type]
    disp.advance(hub_mod.LOOSE_RELEASE_S + 1)
    assert manager.stopped and str(tmp_path).casefold() not in hub.projects


def test_single_file_servers_are_kept_apart_from_a_project_in_that_folder(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """W-20: a loose file in the home folder gets servers without a workspace; a project
    opened at that folder gets its own (with the workspace)."""
    from untitled3000.services.lsp import manager as manager_mod

    made: list[dict[str, Any]] = []

    class _Recording(_Manager):
        def __init__(self, *_args: Any, **kwargs: Any) -> None:
            super().__init__()
            made.append(kwargs)

        def set_overlay(self, *_args: Any, **_kwargs: Any) -> None:
            pass

    monkeypatch.setattr(manager_mod, "LspManager", _Recording)

    class _Trust:
        def is_trusted(self, _root: Path) -> bool:
            return False

    hub = LspHub(_App(None))  # type: ignore[arg-type]
    hub.app.trust = _Trust()  # type: ignore[attr-defined]
    hub.app.runtime = hub.app.dispatcher = None  # type: ignore[attr-defined]
    hub._specs_cache = []  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(LspHub, "_timing", lambda _self: (0.1, 10.0))
    single = hub.project(tmp_path, loose=True, single_file=True)
    assert single.single_file and made[-1]["single_file"] is True
    assert hub.project(tmp_path, loose=True, single_file=True) is single
    proj = hub.project(tmp_path)
    assert proj is not single and not proj.single_file and made[-1]["single_file"] is False
    assert hub.project_of(tmp_path) is proj
    hub.release(single)
    assert hub.project_of(tmp_path) is proj and single.key not in hub.projects


def test_servers_root_of_outside_files(tmp_path: Path) -> None:
    """W-20: an outside file in a project of its own talks to that project's servers."""
    from untitled3000.ui.lsp.hub import servers_root

    proj, other = tmp_path / "proj", tmp_path / "other"
    # no project: the file's folder, loose
    assert servers_root(other / "a.py", None, None) == (other, True)
    # the window's project: its own files, outside files without a project of their own
    assert servers_root(proj / "src" / "a.py", proj, None) == (proj, False)
    assert servers_root(tmp_path / "notes" / "a.py", proj, None) == (proj, False)
    # an outside file in another project: that project's servers, released a while later
    assert servers_root(other / "src" / "a.py", proj, other) == (other, True)
    # a folder holding the window's project (an outer repository) is not another project
    assert servers_root(tmp_path / "b.py", proj, tmp_path) == (proj, False)
    assert servers_root(proj / "a.py", proj, proj) == (proj, False)


def test_a_moved_view_takes_the_old_views_place_and_keeps_the_document_open(
    tmp_path: Path,
) -> None:
    """A tab moved to another window is a new view of the same document: the servers see
    nothing (no close), and closing the new view later closes the document."""
    hub, proj, manager = _hub(tmp_path)
    uri = path_to_uri(tmp_path / "a.py")
    assert not proj.views
    old, new = _View(_Frame("main")), _View(_Frame("floating"))
    hub.doc_opened(proj, uri, old)  # type: ignore[arg-type]
    hub.doc_moved(proj, uri, old, new)  # type: ignore[arg-type]
    (key,) = proj.views
    assert proj.views[key] == [new] and proj.docs[key] is new
    assert manager.closed == []
    hub.doc_moved(proj, uri, old, new)  # type: ignore[arg-type]  # idempotent
    assert proj.views[key] == [new]
    hub.doc_closed(proj, uri, new)  # type: ignore[arg-type]
    assert manager.closed == [uri]


def test_moving_one_of_two_views_keeps_the_other(tmp_path: Path) -> None:
    hub, proj, manager = _hub(tmp_path)
    uri = path_to_uri(tmp_path / "a.py")
    a, b, c = _View(_Frame("w1")), _View(_Frame("w2")), _View(_Frame("w3"))
    hub.doc_opened(proj, uri, a)  # type: ignore[arg-type]
    hub.doc_opened(proj, uri, b)  # type: ignore[arg-type]
    hub.doc_moved(proj, uri, a, c)  # type: ignore[arg-type]
    (key,) = proj.views
    assert proj.views[key] == [c, b]
    assert proj.docs[key] is b  # the latest opened one stays the document's view
    assert manager.closed == []
