"""Language server answers in the editor against a fake manager (no server process):
signature help answers are sequenced, a failing answer handler is reported."""

from __future__ import annotations

import concurrent.futures
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.ui.conftest import pump
from untitled3000.services.lsp.uris import path_to_uri


def _view(frame: Any, tmp_path: Path, text: str) -> Any:
    p = tmp_path / "a.py"
    p.write_bytes(text.encode("utf-8"))
    frame.open_file(p)
    assert pump(lambda: frame.find_view(p.resolve()) is not None)
    return frame.find_view(p.resolve())


def _attach(view: Any, manager: Any) -> None:
    project = SimpleNamespace(starting=lambda: [], root=view.buffer.path.parent)
    view.lsp_doc = SimpleNamespace(
        manager=manager,
        uri=path_to_uri(view.buffer.path),
        language="python",
        path=view.buffer.path,
        project=project,
    )


def _done(value: Any) -> concurrent.futures.Future[Any]:
    f: concurrent.futures.Future[Any] = concurrent.futures.Future()
    f.set_result(value)
    return f


def test_an_older_signature_help_answer_never_replaces_a_newer_one(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.ui.editor import tips

    view = _view(u3k, tmp_path, "f(\n")
    view.SetFocus()
    view.GotoPos(2)
    pending: list[concurrent.futures.Future[Any]] = []

    def signature_help(*_a: Any) -> concurrent.futures.Future[Any]:
        f: concurrent.futures.Future[Any] = concurrent.futures.Future()
        pending.append(f)
        return f

    shown: list[str] = []
    monkeypatch.setattr(tips, "show", lambda ed, pos, text, *a, **kw: shown.append(text))
    _attach(view, SimpleNamespace(signature_help=signature_help))
    feats = u3k.lsp.features
    try:
        feats.signature_help(view)
        feats.signature_help(view)
        pending[1].set_result({"signatures": [{"label": "newer(a)"}]})
        assert pump(lambda: bool(shown))
        pending[0].set_result({"signatures": [{"label": "older(b)"}]})
        pump(lambda: False, timeout=0.4)
        assert len(shown) == 1 and "newer" in shown[0]  # before: "older" came last and won
    finally:
        feats.dismiss()
        view.lsp_doc = None


def test_a_failing_answer_is_reported_not_swallowed(u3k: Any, tmp_path: Path) -> None:
    view = _view(u3k, tmp_path, "x = 1\n")
    rng = {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 3}}
    rng2 = {"start": {"line": 0, "character": 1}, "end": {"line": 0, "character": 4}}
    overlapping = [{"range": rng, "newText": "a"}, {"range": rng2, "newText": "b"}]
    _attach(view, SimpleNamespace(formatting=lambda *_a: _done(overlapping)))
    try:
        u3k.lsp.features.format(view)
        # before: "Format" did nothing at all (the error went to the log only)
        assert pump(lambda: "Format failed" in u3k.GetStatusBar().GetStatusText())
        assert view.GetText() == "x = 1\n"
    finally:
        view.lsp_doc = None
