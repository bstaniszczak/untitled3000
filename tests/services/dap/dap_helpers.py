"""Helpers shared by the debugger tests (imported by conftest and the test modules)."""

from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from untitled3000.core.launch import LaunchConfig
from untitled3000.services.dap.adapters import (
    AdapterCommand,
    PreparedLaunch,
    ProjectContext,
)
from untitled3000.services.dap.config import DebugSettings
from untitled3000.services.dap.events import DebugEvent

FAKE_ADAPTER = Path(__file__).with_name("fake_adapter.py")


class FakeAdapter:
    """Adapter type ``fake``: runs ``fake_adapter.py`` with ``config.extra["fake_config"]``."""

    type = "fake"
    adapter_id = "fake"
    label = "Fake"

    def prepare(
        self, config: LaunchConfig, settings: DebugSettings, project: ProjectContext
    ) -> PreparedLaunch:
        cfg = str(config.extra["fake_config"])
        command = AdapterCommand((sys.executable, str(FAKE_ADAPTER), cfg))
        args = {"name": config.name, "request": config.request, "program": config.program}
        args["stopOnEntry"] = (
            settings.stop_on_entry if config.stop_on_entry is None else config.stop_on_entry
        )
        if config.extra.get("noDebug"):
            args["noDebug"] = True
        return PreparedLaunch(command, config.request, args)


class Recorder:
    """Thread-safe sink: collects events, lets tests wait for one matching a predicate."""

    def __init__(self) -> None:
        self.events: list[DebugEvent] = []
        self._consumed: set[int] = set()  # indexes of events returned by wait()
        self._cond = threading.Condition()

    def __call__(self, ev: DebugEvent) -> None:
        with self._cond:
            self.events.append(ev)
            self._cond.notify_all()

    def of[E](self, kind: type[E]) -> list[E]:
        with self._cond:
            return [e for e in self.events if isinstance(e, kind)]

    def wait[E](
        self, kind: type[E], pred: Callable[[E], bool] = lambda e: True, timeout: float = 15.0
    ) -> E:
        """The first *unconsumed* event of ``kind`` matching ``pred`` (it is then consumed:
        a second wait returns a later one)."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                for i, e in enumerate(self.events):
                    if i not in self._consumed and isinstance(e, kind) and pred(e):
                        self._consumed.add(i)
                        return e
                left = deadline - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"no {kind.__name__} matching; got {self.events!r}")
                self._cond.wait(left)


def read_log(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def commands(path: Path) -> list[str]:
    return [m["command"] for m in read_log(path) if m.get("type") == "request"]


def wait_until(pred: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.02)
