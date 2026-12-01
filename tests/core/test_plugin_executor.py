"""Plugins have their own worker pool: a hung plugin function does not stall the editor's."""

from __future__ import annotations

import threading

from untitled3000.core.async_bridge import AsyncRuntime


def test_hung_plugin_work_does_not_block_the_default_pool() -> None:
    rt = AsyncRuntime("t-plugin-pool").start()
    release = threading.Event()
    try:
        started = []
        for _ in range(8):  # the whole plugin pool
            rt.plugin_executor.submit(lambda: (started.append(1), release.wait(10)))
        assert rt.run_blocking(lambda: 42).result(timeout=5) == 42
        assert rt.plugin_executor is not rt.executor
    finally:
        release.set()
        rt.shutdown()
