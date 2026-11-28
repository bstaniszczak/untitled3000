"""Fixtures for the debugger tests: a running AsyncRuntime, a recorder, the fake adapter."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from dap_helpers import FakeAdapter, Recorder

from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.core.launch import LaunchConfig
from untitled3000.services.dap.adapters import register_adapter
from untitled3000.services.dap.config import DebugSettings
from untitled3000.services.dap.manager import DebugManager

register_adapter(FakeAdapter())


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "dap_integration: tests against the real debugpy adapter (deselect with -m)"
    )


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("U3K_HOME", str(tmp_path / "u3k-home"))


@pytest.fixture
def runtime() -> Iterator[AsyncRuntime]:
    rt = AsyncRuntime("dap-test").start()
    yield rt
    rt.shutdown()


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()


@pytest.fixture
def make_manager(
    runtime: AsyncRuntime, recorder: Recorder, tmp_path: Path
) -> Iterator[Callable[..., DebugManager]]:
    managers: list[DebugManager] = []

    def make(**kw: Any) -> DebugManager:
        kw.setdefault("settings", DebugSettings(adapter_timeout_s=10, request_timeout_s=5))
        kw.setdefault("root", tmp_path)
        m = DebugManager(runtime, recorder, **kw)
        managers.append(m)
        return m

    yield make
    for m in managers:
        m.shutdown().result(15)


@pytest.fixture
def fake_config(tmp_path: Path) -> Callable[..., LaunchConfig]:
    """``fake_config(name="fake", request="launch", **adapter_config)`` → a LaunchConfig for
    the fake adapter; ``log`` defaults to ``tmp_path / "<name>.jsonl"``."""

    def make(name: str = "fake", request: str = "launch", **cfg: Any) -> LaunchConfig:
        cfg.setdefault("log", str(tmp_path / f"{name}.jsonl"))
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(cfg), encoding="utf-8")
        return LaunchConfig(
            name,
            type="fake",
            request="attach" if request == "attach" else "launch",
            program=str(tmp_path / "prog.py"),
            port=1 if request == "attach" else None,
            extra={"fake_config": str(path)},
        )

    return make
