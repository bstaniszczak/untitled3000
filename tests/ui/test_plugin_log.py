"""The Plugins log (ui/plugins/log.py): ``ctx.log`` may be written from any thread, the
listeners (the log tab, a Scintilla control) run on the GUI thread only."""

from __future__ import annotations

import threading
from collections.abc import Callable

from untitled3000.ui.plugins.log import LogEntry, PluginLog


def test_listeners_of_a_write_from_another_thread_run_through_post() -> None:
    posted: list[Callable[[], None]] = []
    log = PluginLog(post=posted.append)
    seen: list[tuple[str, str]] = []
    log.listeners.append(lambda e: seen.append((e.message, threading.current_thread().name)))
    log.write("p", "info", "from the GUI thread")
    assert seen == [("from the GUI thread", threading.main_thread().name)] and not posted

    def worker() -> None:
        log.write("p", "info", "from a worker")

    t = threading.Thread(target=worker, name="worker")
    t.start()
    t.join()
    assert len(seen) == 1 and len(posted) == 1  # not called on the worker thread
    assert [e.message for e in log.entries] == ["from the GUI thread", "from a worker"]
    posted[0]()  # the dispatcher runs it on the GUI thread
    assert seen[-1] == ("from a worker", threading.main_thread().name)


def test_without_post_listeners_are_called_at_once() -> None:
    log = PluginLog()
    got: list[LogEntry] = []
    log.listeners.append(got.append)
    t = threading.Thread(target=lambda: log.write("p", "warning", "x"))
    t.start()
    t.join()
    assert [e.message for e in got] == ["x"]


def test_writes_from_other_threads_are_one_post_per_batch() -> None:
    posted: list[Callable[[], None]] = []
    log = PluginLog(post=posted.append)
    singles: list[str] = []
    batches: list[list[str]] = []
    log.listeners.append(lambda e: singles.append(e.message))
    log.batch_listeners.append(lambda es: batches.append([e.message for e in es]))

    def worker() -> None:
        for i in range(500):
            log.write("p", "info", f"line {i}")

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    assert len(posted) == 1  # 500 lines, one GUI call
    posted[0]()
    assert len(singles) == 500 and len(batches) == 1 and len(batches[0]) == 500
    log.write("p", "info", "again")  # on this thread: at once
    assert batches[-1] == ["again"]
