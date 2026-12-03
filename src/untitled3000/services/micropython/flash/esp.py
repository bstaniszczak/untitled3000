"""Flashing an ESP32-family board with esptool (run from the managed environment)."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from untitled3000.core import mpy_flash
from untitled3000.core.mpy_boards import Board
from untitled3000.core.mpy_flash import DEFAULT_BAUD, EsptoolProgress, FlashStep, ProgressEvent
from untitled3000.services import process
from untitled3000.services.micropython.flash.env import EsptoolEnv, FlashEnvError
from untitled3000.services.micropython.flash.firmware import validate_firmware
from untitled3000.services.micropython.flash.models import (
    FlashCancel,
    FlashProgress,
    FlashResult,
    ProgressCallback,
    SessionHook,
)

log = logging.getLogger(__name__)

CANCEL_KEEP = (
    "Cancelled while writing: the board may be left without working firmware. "
    "Flash it again before using it."
)
CANCEL_SAFE = "Cancelled: nothing was written to the board."
CANCEL_PREPARING = "Cancelled while preparing esptool: the board was not touched."
#: Variables of the editor's environment that would send esptool's Python elsewhere.
_DROP_ENV = ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "UV_PROJECT_ENVIRONMENT")

_busy_ports: set[str] = set()  # accessed on the loop thread only


def _port_key(port: str) -> str:
    return port.strip().casefold()


def esptool_env() -> dict[str, str]:
    """The environment of an esptool run: unbuffered UTF-8 output, no colour."""
    env = {k: v for k, v in os.environ.items() if k not in _DROP_ENV}
    env.update(PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8", PYTHONUTF8="1", NO_COLOR="1")
    return env


class _Cancelled(Exception):
    pass


async def flash_esp(
    board: Board,
    port: str,
    firmware: Path,
    *,
    env: EsptoolEnv,
    progress: ProgressCallback | None = None,
    erase: bool = False,
    baud: int = DEFAULT_BAUD,
    cancel: FlashCancel | None = None,
    before: SessionHook | None = None,
    after: SessionHook | None = None,
    esptool_cmd: Sequence[str] | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> FlashResult:
    """Flash ``firmware`` to ``board`` on ``port`` (runs on the AsyncRuntime loop; nothing
    blocks). In order: check the file, prepare the esptool environment (its progress is
    ``phase="preparing"``), ``await before()`` (close the device session), run
    ``[erase-flash,] write-flash`` streaming esptool's output through
    :class:`~untitled3000.core.mpy_flash.EsptoolProgress` to ``progress``, then — always —
    ``await after()`` (reopen the session).

    Returns a :class:`FlashResult`; never raises for flashing problems. ``cancel.cancel()``
    (any thread) kills esptool's process tree and returns ``status="cancelled"``; cancelling
    the task does the same and re-raises. One flash per port at a time (a second gets a
    failed result). ``esptool_cmd`` replaces ``[python, -m, esptool]`` (tests)."""
    key = _port_key(port)
    if key in _busy_ports:
        return FlashResult("failed", f"{port} is already being flashed.")
    _busy_ports.add(key)
    try:
        return await _flash(
            board,
            port,
            firmware,
            env,
            progress,
            erase,
            baud,
            cancel,
            before,
            after,
            esptool_cmd,
            extra_env,
        )
    finally:
        _busy_ports.discard(key)


def _report(progress: ProgressCallback | None, event: FlashProgress) -> None:
    if progress is not None:
        try:
            progress(event)
        except Exception:
            log.exception("flash progress callback failed")


async def _flash(
    board: Board,
    port: str,
    firmware: Path,
    env: EsptoolEnv,
    progress: ProgressCallback | None,
    erase: bool,
    baud: int,
    cancel: FlashCancel | None,
    before: SessionHook | None,
    after: SessionHook | None,
    esptool_cmd: Sequence[str] | None,
    extra_env: Mapping[str, str] | None,
) -> FlashResult:
    check = await validate_firmware(board, firmware)
    if not check.ok:
        return FlashResult("failed", " ".join(check.errors))
    warnings = check.warnings
    try:
        steps = mpy_flash.plan_esptool(board, port, str(firmware), erase=erase, baud=baud)
    except ValueError as e:
        return FlashResult("failed", str(e), warnings=warnings)

    def prep(text: str) -> None:
        _report(progress, FlashProgress("preparing", None, text, 1, len(steps)))

    if esptool_cmd is None:
        try:
            built = await _ensure_env(env, prep, cancel)
        except FlashEnvError as e:
            return FlashResult("failed", str(e), warnings=warnings)
        if built is None:
            return FlashResult("cancelled", CANCEL_PREPARING, warnings=warnings)
        cmd = built
    else:
        cmd = list(esptool_cmd)
    if cancel is not None and cancel.cancelled:
        return FlashResult("cancelled", CANCEL_SAFE, warnings=warnings)

    try:  # ``after`` runs whenever ``before`` was started, even if it failed half-way
        if before is not None:
            try:
                await before()
            except Exception as e:
                log.exception("flash: closing the device session failed")
                return FlashResult(
                    "failed", f"Could not release the serial port: {e}", warnings=warnings
                )
        return await _run_steps(steps, cmd, progress, cancel, extra_env, warnings)
    finally:
        if after is not None:
            try:
                await asyncio.shield(after())
            except Exception:
                log.exception("flash: reopening the device session failed")


async def _ensure_env(
    env: EsptoolEnv, prep: Callable[[str], None], cancel: FlashCancel | None
) -> list[str] | None:
    """``env.ensure`` raced against the cancel token: None when cancelled first (the build
    is cancelled — the env code removes the half-built folder)."""
    if cancel is None:
        return await env.ensure(prep)
    if cancel.cancelled:
        return None
    building = asyncio.ensure_future(env.ensure(prep))
    cancelling = asyncio.ensure_future(cancel.wait())
    try:
        await asyncio.wait([building, cancelling], return_when=asyncio.FIRST_COMPLETED)
        if building.done():
            return building.result()
        return None
    finally:
        for t in (building, cancelling):
            t.cancel()
        await asyncio.gather(building, cancelling, return_exceptions=True)


async def _run_steps(
    steps: list[FlashStep],
    cmd: Sequence[str],
    progress: ProgressCallback | None,
    cancel: FlashCancel | None,
    extra_env: Mapping[str, str] | None,
    warnings: tuple[str, ...],
) -> FlashResult:
    run_env = esptool_env()
    if extra_env:
        run_env.update(extra_env)
    parser = EsptoolProgress()
    touched = False  # esptool started erasing / writing: the board's flash is in flux
    total = len(steps)
    for index, step in enumerate(steps, start=1):
        if cancel is not None and cancel.cancelled:  # e.g. during the erase: do not write
            return FlashResult(
                "cancelled", CANCEL_KEEP if touched else CANCEL_SAFE, parser.tail, warnings
            )

        def emit(events: list[ProgressEvent], index: int = index) -> None:
            nonlocal touched
            for ev in events:
                touched = touched or ev.phase in ("erasing", "writing")
                _report(progress, FlashProgress(ev.phase, ev.percent, ev.text, index, total))

        parser.next_step()
        argv = [*cmd, *step.args]
        log.info("flash: %s", " ".join(argv))
        emit([ProgressEvent("connecting", None, step.label)])
        try:
            rc = await _run_one(argv, run_env, parser, emit, cancel)
        except _Cancelled:
            return FlashResult(
                "cancelled", CANCEL_KEEP if touched else CANCEL_SAFE, parser.tail, warnings
            )
        except OSError as e:
            return FlashResult("failed", f"Could not start esptool: {e}", parser.tail, warnings)
        if rc != 0:
            problem = mpy_flash.classify_failure(parser.tail, rc)
            return FlashResult("failed", problem.message, parser.tail, warnings)
    return FlashResult("ok", "Firmware written. The board restarts.", parser.tail, warnings)


async def _run_one(
    argv: Sequence[str],
    env: Mapping[str, str],
    parser: EsptoolProgress,
    emit: Callable[[list[ProgressEvent]], None],
    cancel: FlashCancel | None,
) -> int:
    """Run one esptool command; stdout and stderr go through ``parser`` to ``emit``. Raises
    :class:`_Cancelled` (esptool's process tree is killed first) and :class:`OSError`
    (cannot start)."""
    async with process.running(argv, env=env) as proc:

        async def pump(stream: asyncio.StreamReader | None, name: str) -> None:
            # one parser, one line assembler per stream: no interleaving inside a line
            while stream is not None and (chunk := await stream.read(4096)):
                emit(parser.feed(chunk, name))

        pumps = [
            asyncio.ensure_future(pump(proc.stdout, "stdout")),
            asyncio.ensure_future(pump(proc.stderr, "stderr")),
        ]
        waiting = asyncio.ensure_future(proc.wait())
        cancelling = asyncio.ensure_future(cancel.wait()) if cancel is not None else None
        every = [*pumps, waiting, *([cancelling] if cancelling else [])]
        try:
            while not (waiting.done() and all(p.done() for p in pumps)):
                if cancelling is not None and cancelling.done():
                    raise _Cancelled
                await asyncio.wait(
                    [t for t in every if not t.done()], return_when=asyncio.FIRST_COMPLETED
                )
            for t in pumps:
                t.result()
            emit(parser.finish())
        finally:
            for t in every:
                t.cancel()
            await asyncio.gather(*every, return_exceptions=True)
        return waiting.result()
