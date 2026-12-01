"""Completion requests against a fake manager (no server process): an incomplete list is not
asked for again without typing (ui/lsp/features.py)."""

from __future__ import annotations

import concurrent.futures
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from tests.ui.conftest import pump
from untitled3000.services.lsp.uris import path_to_uri


class FakeManager:
    """Answers every completion request at once with ``answer(position)``."""

    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.calls: list[tuple[dict[str, int], Any]] = []

    def trigger_characters(self, language: str) -> tuple[frozenset[str], frozenset[str]]:
        return frozenset("."), frozenset()

    def _done(self, value: Any) -> concurrent.futures.Future[Any]:
        f: concurrent.futures.Future[Any] = concurrent.futures.Future()
        f.set_result(value)
        return f

    def completion(
        self, uri: str, pos: dict[str, int], context: Any
    ) -> concurrent.futures.Future[Any]:
        self.calls.append((pos, context))
        return self._done(self.answer(pos))

    def completion_resolve(self, item: Any) -> concurrent.futures.Future[Any]:
        return self._done(item)

    def signature_help(self, *a: Any) -> concurrent.futures.Future[Any]:
        return self._done(None)


def _view(frame: Any, tmp_path: Path, text: str) -> Any:
    p = tmp_path / "a.py"
    p.write_bytes(text.encode("utf-8"))
    frame.open_file(p)
    assert pump(lambda: frame.find_view(p.resolve()) is not None)
    return frame.find_view(p.resolve())


def _attach(view: Any, manager: FakeManager) -> None:
    project = SimpleNamespace(starting=lambda: [], root=view.buffer.path.parent)
    view.lsp_doc = SimpleNamespace(
        manager=manager,
        uri=path_to_uri(view.buffer.path),
        language="python",
        path=view.buffer.path,
        project=project,
    )


def _settle() -> None:
    pump(lambda: False, timeout=0.4)


def test_an_incomplete_list_is_asked_again_only_after_typing(u3k: Any, tmp_path: Path) -> None:
    view = _view(u3k, tmp_path, "foo\n")
    view.SetFocus()
    view.GotoPos(3)

    def answer(pos: dict[str, int]) -> Any:
        rng = {"start": {"line": 0, "character": 0}, "end": pos}
        items = [{"label": w, "textEdit": {"range": rng, "newText": w}} for w in ("foobar", "food")]
        return {"isIncomplete": True, "items": items}

    manager = FakeManager(answer)
    _attach(view, manager)
    feats = u3k.lsp.features
    try:
        feats.complete(view)
        assert pump(feats.completion_visible)
        _settle()
        assert len(manager.calls) == 1  # before: asked again on every answer, forever
        view.AddText("b")
        feats.text_changed(view)
        assert pump(lambda: len(manager.calls) == 2)
        assert manager.calls[1][1] == {"triggerKind": 3}  # TriggerForIncompleteCompletions
        _settle()
        assert len(manager.calls) == 2
    finally:
        feats.completion_cancel()
        view.lsp_doc = None
