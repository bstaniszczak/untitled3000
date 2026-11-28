"""The launch configuration's ``"build"`` step: run a command before the debugger starts.

``"build": "cmake --build build"`` (a string, run by the shell: ``cmd.exe /c`` on Windows,
``/bin/sh -c`` elsewhere) or ``"build": ["ninja", "-C", "build"]`` (a program and its
arguments, no shell). It runs in the configuration's ``cwd`` with its environment; the output
streams into the Debug Console; a non-zero exit code stops the launch (the debugger is not
started). Stopping the session while the build runs kills the build's process tree.

A deliberately small stand-in for VS Code's ``preLaunchTask`` (no task system, no problem
matchers).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from collections.abc import Callable, Mapping, Sequence

from untitled3000.services import process

type Emit = Callable[[str, str], None]  # (category, text)

IS_WINDOWS = sys.platform == "win32"


def build_env(changes: Mapping[str, str | None]) -> dict[str, str]:
    """The editor's environment with the configuration's ``env`` applied (``None`` unsets)."""
    env = dict(os.environ)
    for k, v in changes.items():
        for key in [e for e in env if os.path.normcase(e) == os.path.normcase(k)]:
            del env[key]
        if v is not None:
            env[k] = v
    return env


def describe(command: str | Sequence[str]) -> str:
    return command if isinstance(command, str) else " ".join(command)


def _decode(line: bytes) -> str:
    try:
        return line.decode("utf-8")
    except UnicodeDecodeError:  # e.g. MSVC messages in the console code page
        return line.decode("oem" if IS_WINDOWS else "latin-1", errors="replace")


async def _spawn(
    command: str | Sequence[str], cwd: str | None, env: Mapping[str, str]
) -> process.Process:
    if not isinstance(command, str):
        return await process.spawn(list(command), cwd=cwd, env=env)
    return await process.spawn_shell(command, cwd=cwd, env=env)


async def run_build(
    command: str | Sequence[str],
    *,
    cwd: str | None,
    env: Mapping[str, str],
    emit: Emit,
    stop: asyncio.Event,
) -> int | None:
    """Run ``command``; stream its output with ``emit``. Returns the exit code, or ``None``
    when ``stop`` was set first (the process tree is killed). ``OSError`` when it cannot
    be started."""
    proc = await _spawn(command, cwd, env)

    async def pump(stream: asyncio.StreamReader | None, category: str) -> None:
        if stream is None:
            return
        async for batch in process.iter_lines(stream):
            emit(category, "".join(_decode(ln) + "\n" for ln in batch))

    readers = asyncio.gather(pump(proc.stdout, "stdout"), pump(proc.stderr, "stderr"))
    waiter = asyncio.ensure_future(proc.wait())
    stopper = asyncio.ensure_future(stop.wait())
    try:
        await asyncio.wait({waiter, stopper}, return_when=asyncio.FIRST_COMPLETED)
        if not waiter.done():
            await process.kill_tree(proc)
            return None
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.shield(readers), 5.0)  # the rest of the output
        return waiter.result()
    except BaseException:
        await asyncio.shield(process.kill_tree(proc))
        raise
    finally:
        stopper.cancel()
        if not readers.done():
            readers.cancel()
        with contextlib.suppress(BaseException):
            await readers
