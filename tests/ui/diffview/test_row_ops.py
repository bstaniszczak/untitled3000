"""Row operations (``restore``) through the diff controller without a window: the page's
JSON messages in, a fake host with an in-memory "buffer" out, the real local history store
behind ``HistoryVersion``. The generic part (controller -> source ``apply_rows`` -> host
``apply_buffer`` -> reload) is what the agent review's sources will reuse."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Coroutine, Iterator
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core.async_bridge import AsyncRuntime, ManualDispatcher, run_async
from untitled3000.services.local_history import LocalHistory
from untitled3000.ui.diffview.buffer_op import CHANGED, same_text
from untitled3000.ui.diffview.controller import DiffController, StyleResult
from untitled3000.ui.diffview.history import HistoryVersion
from untitled3000.ui.diffview.sources import BufferEdit

OLD = "".join(f"line {i}\n" for i in range(1, 31))
NEW = OLD.replace("line 3\n", "THREE\n").replace("line 20\n", "TWENTY\nextra\n")


@pytest.fixture(scope="module")
def runtime() -> Iterator[AsyncRuntime]:
    rt = AsyncRuntime("row-ops-tests").start()
    yield rt
    rt.shutdown()


class Host:
    """The window side; its ``buffer`` is the file's editor buffer."""

    def __init__(self, runtime: AsyncRuntime, buffer: str) -> None:
        self.runtime = runtime
        self.dispatcher = ManualDispatcher()
        self.buffer = buffer
        self.statuses: list[str] = []
        self.edits: list[BufferEdit] = []
        self.gui_thread_calls = 0

    def run(
        self,
        coro: Coroutine[Any, Any, Any],
        on_done: Callable[[Any], None],
        on_error: Callable[[BaseException], None],
        *,
        write: bool = False,
    ) -> None:
        run_async(self.runtime, self.dispatcher, coro, on_done=on_done, on_error=on_error)

    def later(self, delay: float, fn: Callable[[], None]) -> Any:
        return self.dispatcher.call_later(delay, fn)

    def setting(self, key: str, default: Any = None, *, syntax: str | None = None) -> Any:
        return default

    def syntax_of(self, path: str) -> str:
        return "plain"

    def encoding_of(self, path: Path | None) -> str | None:
        return None

    def confirm(self, message: str, action: str) -> bool:
        return True

    def status(self, text: str) -> None:
        self.statuses.append(text)

    def copy(self, text: str) -> None: ...

    def open_file(self, path: Path, line: int, column: int) -> None: ...

    def open_text(self, title: str, text: str, syntax: str, line: int) -> None: ...

    def popup_menu(self, items: list[Any], x: int, y: int) -> None:
        self.menu = items

    def apply_buffer(
        self,
        edit: BufferEdit,
        on_done: Callable[[], None],
        on_error: Callable[[BaseException], None],
    ) -> None:
        self.gui_thread_calls += 1
        if edit.base is not None and not same_text(self.buffer, edit.base):
            on_error(ValueError(CHANGED))
            return
        self.edits.append(edit)
        if edit.text is not None:
            self.buffer = edit.text
        on_done()

    def style(
        self,
        syntax: str,
        old: str | None,
        new: str | None,
        done: Callable[[StyleResult | None], None],
    ) -> Any:
        done(None)

    def title_changed(self) -> None: ...


class Harness:
    def __init__(self, runtime: AsyncRuntime, tmp_path: Path, buffer: str = NEW) -> None:
        proj = tmp_path / "proj"
        proj.mkdir()
        self.file = proj / "main.py"
        self.history = LocalHistory(tmp_path / "history", roots=lambda: [proj])
        self.host = Host(runtime, buffer)
        self.sent: list[dict[str, Any]] = []
        entry = asyncio.run(self._snapshot())
        self.source = HistoryVersion(self.history, self.file, entry, buffer)
        self.source.buffer_provider = lambda: self.host.buffer
        self.ctl = DiffController(self.source, self._send, self.host)
        self.ctl.page_ready()
        self.ctl.refresh(keep=False)

    async def _snapshot(self) -> Any:
        sid = await self.history.snapshot(self.file, OLD.encode(), "save")
        assert sid is not None
        entry = await self.history.entry(sid)
        assert entry is not None
        return entry

    def _send(self, msg: dict[str, Any]) -> bool:
        self.sent.append(msg)
        return True

    def pump(self, pred: Callable[[], bool], timeout: float = 15) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.host.dispatcher.run_pending()
            if pred():
                return
            time.sleep(0.01)
        raise AssertionError("timed out")

    def ops(self, op: str) -> list[dict[str, Any]]:
        return [m for m in self.sent if m.get("op") == op]

    def init(self, n: int = 1) -> dict[str, Any]:
        self.pump(lambda: len(self.ops("init")) >= n)
        return self.ops("init")[n - 1]

    def result(self, req: int) -> dict[str, Any]:
        self.pump(lambda: any(m.get("req") == req for m in self.ops("result")))
        return next(m for m in self.ops("result") if m.get("req") == req)

    def page(self, msg: dict[str, Any]) -> None:
        self.ctl.on_message(msg)


def test_the_history_diff_offers_restore(runtime: AsyncRuntime, tmp_path: Path) -> None:
    h = Harness(runtime, tmp_path)
    init = h.init()
    assert init["caps"]["restore"] is True
    assert init["caps"]["stage"] is False
    assert len(init["doc"]["hunks"]) == 2


def test_restore_a_hunk_changes_the_buffer_once(runtime: AsyncRuntime, tmp_path: Path) -> None:
    h = Harness(runtime, tmp_path)
    init = h.init()
    h.page({"op": "restore", "req": 1, "hunk": 0, "version": init["version"]})
    res = h.result(1)
    assert res["ok"] is True, res
    assert h.host.buffer == NEW.replace("THREE\n", "line 3\n")  # only the first hunk
    assert len(h.host.edits) == 1 and h.host.gui_thread_calls == 1  # one buffer operation
    assert "Restored" in h.host.statuses[-1]
    again = h.init(2)  # reloaded from the new buffer text
    assert again["keepPosition"] is True
    assert len(again["doc"]["hunks"]) == 1
    assert h.ops("busy")[0]["text"] == "Restoring…" and h.ops("busy")[-1]["text"] is None


def test_restore_selected_rows_only(runtime: AsyncRuntime, tmp_path: Path) -> None:
    h = Harness(runtime, tmp_path)
    init = h.init()
    rows = init["doc"]["rows"]
    extra = next(i for i, r in enumerate(rows) if r[5] == "extra")
    h.page({"op": "restore", "req": 2, "rows": [extra], "version": init["version"]})
    assert h.result(2)["ok"] is True
    assert h.host.buffer == NEW.replace("extra\n", "")
    # context rows alone are not a restore
    ctx = next(i for i, r in enumerate(h.init(2)["doc"]["rows"]) if r[0] == " ")
    h.page({"op": "restore", "req": 3, "rows": [ctx]})
    res = h.result(3)
    assert res["ok"] is False and "No changed lines" in res["error"]


def test_a_stale_document_or_unknown_hunk_is_refused(runtime: AsyncRuntime, tmp_path: Path) -> None:
    h = Harness(runtime, tmp_path)
    init = h.init()
    h.page({"op": "restore", "req": 1, "hunk": 0, "version": init["version"] + 5})
    assert "changed" in h.result(1)["error"]
    h.page({"op": "restore", "req": 2, "hunk": 99, "version": init["version"]})
    assert h.result(2)["ok"] is False
    h.page({"op": "restore", "req": 3, "hunk": "x"})
    assert h.result(3)["ok"] is False
    assert h.host.edits == []


def test_a_changed_buffer_is_refused_and_the_diff_reloads(
    runtime: AsyncRuntime, tmp_path: Path
) -> None:
    h = Harness(runtime, tmp_path)
    init = h.init()
    h.host.buffer = NEW + "typed after the diff was built\n"  # an edit the diff does not know
    h.page({"op": "restore", "req": 1, "hunk": 0, "version": init["version"]})
    res = h.result(1)
    assert res["ok"] is False and res["error"] == CHANGED
    assert h.host.edits == [] and h.host.buffer.endswith("built\n")
    again = h.init(2)  # sync_buffer ran: the new document shows the typed line
    assert any(r[5] == "typed after the diff was built" for r in again["doc"]["rows"])
    assert h.ctl.busy is False


def test_cannot_restore_without_the_cap_or_while_busy(
    runtime: AsyncRuntime, tmp_path: Path
) -> None:
    h = Harness(runtime, tmp_path)
    init = h.init()
    h.ctl.caps["restore"] = False
    h.page({"op": "restore", "req": 1, "hunk": 0, "version": init["version"]})
    assert "Cannot restore" in h.result(1)["error"]
    h.ctl.caps["restore"] = True
    h.ctl.busy = True
    h.page({"op": "restore", "req": 2, "hunk": 0, "version": init["version"]})
    assert "busy" in h.result(2)["error"]


def test_the_command_acts_on_the_selection_else_the_hunk_at_the_cursor(
    runtime: AsyncRuntime, tmp_path: Path
) -> None:
    h = Harness(runtime, tmp_path)
    init = h.init()
    h.ctl.apply_selection("restore")  # no cursor, no selection
    assert "Click a line" in h.host.statuses[-1]
    row = next(i for i, r in enumerate(init["doc"]["rows"]) if r[5] == "TWENTY")
    h.page({"op": "cursor", "row": row, "version": init["version"]})
    h.ctl.apply_selection("restore")
    h.pump(lambda: len(h.host.edits) == 1)
    assert h.host.buffer == NEW.replace("TWENTY\nextra\n", "line 20\n")


def test_the_menu_lists_restore(runtime: AsyncRuntime, tmp_path: Path) -> None:
    h = Harness(runtime, tmp_path)
    init = h.init()
    row = next(i for i, r in enumerate(init["doc"]["rows"]) if r[5] == "THREE")
    h.page({"op": "cursor", "row": row, "version": init["version"]})
    labels = [(label, fn is not None) for label, fn in h.ctl.menu_items()]
    assert ("Restore Hunk", True) in labels
    h.page({"op": "selection", "rows": [row, row + 1], "version": init["version"]})
    assert ("Restore Selected Lines", True) in [(x, f is not None) for x, f in h.ctl.menu_items()]


def test_a_source_without_apply_rows_cannot_restore(runtime: AsyncRuntime, tmp_path: Path) -> None:
    h = Harness(runtime, tmp_path)
    init = h.init()

    class Plain:  # a source that never heard of row operations
        kind = "plain"
        path = "a.py"
        live = False

    ctl = DiffController(Plain(), h._send, h.host)  # pyright: ignore[reportArgumentType]
    ctl.caps = {"restore": True}
    ctl.doc, ctl.loaded = h.ctl.doc, h.ctl.loaded
    assert init
    ctl.apply_rows("restore", hunk=0, req=None)
    assert "Cannot restore" in h.host.statuses[-1]
