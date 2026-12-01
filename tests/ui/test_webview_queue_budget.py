"""The queue of a web page that is not loaded yet is bounded in count and in bytes."""

from __future__ import annotations

from types import SimpleNamespace

from untitled3000.ui.webview import page as page_mod


def _fake() -> SimpleNamespace:
    return SimpleNamespace(
        built=False,
        web=None,
        ready=False,
        _queue=[],
        _queued_bytes=0,
        _dropped=False,
        site=SimpleNamespace(label="t"),
    )


def test_byte_budget_drops_oldest(monkeypatch) -> None:
    monkeypatch.setattr(page_mod, "MAX_QUEUED_BYTES", 1000)
    p = _fake()
    for i in range(10):
        page_mod.WebPage._call(p, "_receive", str(i) * 200)  # type: ignore[arg-type]
    assert p._queued_bytes == sum(len(s) for s in p._queue) <= 1000
    assert p._queue[-1].endswith(");") and "9" * 200 in p._queue[-1]
    assert p._dropped


def test_oversized_message_refused(monkeypatch) -> None:
    monkeypatch.setattr(page_mod, "MAX_QUEUED_BYTES", 100)
    p = _fake()
    page_mod.WebPage._call(p, "_receive", "x" * 500)  # type: ignore[arg-type]
    assert p._queue == [] and p._queued_bytes == 0
