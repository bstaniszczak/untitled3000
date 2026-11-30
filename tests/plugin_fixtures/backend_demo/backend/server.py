"""The fixture's backend: runs in its own Python (3.10+, standard library only here)."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from typing import Any

if os.environ.get("U3K_TEST_BACKEND_SETUP_FAIL"):
    raise ImportError("the fixture was asked to fail on import")


def setup(server: Any) -> None:
    calls = {"n": 0}

    @server.method("echo")
    def echo(params: Any) -> Any:
        calls["n"] += 1
        return params

    @server.method()
    def calls_so_far() -> int:
        return calls["n"]

    @server.method("args")
    def args() -> Any:
        return {"args": server.args, "name": server.name, "cwd": os.getcwd()}

    @server.method("pid")
    def pid() -> int:
        return os.getpid()

    @server.method("python")
    def python() -> str:
        return sys.executable

    @server.method("slow")
    async def slow(params: Any) -> str:
        try:
            await asyncio.sleep(float(params["seconds"]))
        except asyncio.CancelledError:
            server.notify("slow_cancelled", params)
            raise
        return "slept"

    @server.method("slow_sync")
    def slow_sync(params: Any) -> Any:
        end = time.monotonic() + float(params["seconds"])
        while time.monotonic() < end:
            if server.cancelled():
                server.notify("slow_sync_cancelled", params)
                return "cancelled"
            time.sleep(0.01)
        return "slept"

    @server.method("crash")
    def crash(params: Any) -> None:
        sys.stderr.write("about to crash\n")
        sys.stderr.flush()
        os._exit(int((params or {}).get("code", 1)))

    @server.method("boom")
    def boom() -> None:
        raise ValueError("bad value")

    @server.method("custom_error")
    def custom_error() -> None:
        raise server.Error(42, "custom", {"x": 1})

    @server.method("stream")
    async def stream(params: Any) -> int:
        n = int(params["n"])
        for i in range(n):
            server.progress({"i": i})
            await asyncio.sleep(0)
        return n

    @server.method("stream_sync")
    def stream_sync(params: Any) -> int:
        n = int(params["n"])
        for i in range(n):
            server.progress(i)
        return n

    @server.method("noisy")
    def noisy() -> str:
        print("printed to stdout")
        sys.stdout.write("written to sys.stdout\n")
        os.write(1, b"written to fd 1\n")
        subprocess.run([sys.executable, "-c", "print('child stdout')"], check=False)
        server.log("a log line")
        return "still framed"

    @server.method("not_json")
    def not_json() -> Any:
        return {1, 2}

    @server.method("spawn_child")
    def spawn_child() -> int:
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        return child.pid

    @server.method("ping")
    def ping(params: Any) -> None:  # a notification handler too
        server.notify("pong", params)

    @server.on_shutdown
    def bye() -> None:
        server.log("shutting down")
