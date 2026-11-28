"""One debug session: handshake, state machine, breakpoints, stepping, inspection.

:class:`DebugSession` runs on the async loop only; :class:`~untitled3000.services.dap.manager.
DebugManager` is its only user and the thread-safe front door.

Handshake (DAP "launch sequence")::

    initialize ─► (capabilities)
    launch/attach ─►                      (response deferred by debugpy until configurationDone)
              ◄─ initialized (event)
    setBreakpoints (per file), setFunctionBreakpoints, setExceptionBreakpoints ─►
    configurationDone ─►
              ◄─ launch/attach response   → state "running" (or "stopped" if it already stopped)

Every phase is bounded by ``DebugSettings.adapter_timeout_s``; other requests by
``request_timeout_s``. A failed start kills the adapter tree, ends in ``terminated`` (with
``error``) and re-raises.

Resume commands (``continue`` / ``next`` / ``stepIn`` / ``stepOut``) switch the state to
``running`` *before* the request goes out — a ``stopped`` event that follows the response in
the same read chunk must win; an error response restores ``stopped``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from untitled3000.core.breakpoints import Breakpoint, BreakpointStatus, FunctionBreakpoint
from untitled3000.core.launch import LaunchConfig
from untitled3000.core.paths import path_key
from untitled3000.services.dap import models as M
from untitled3000.services.dap import types as T
from untitled3000.services.dap.adapters import PreparedLaunch
from untitled3000.services.dap.client import AdapterNotRunning, DebugAdapterClient
from untitled3000.services.dap.config import DebugSettings
from untitled3000.services.dap.events import (
    AdapterEvent,
    BreakpointStatusEvent,
    CapabilitiesEvent,
    ContinuedEvent,
    DebugEvent,
    ExitedEvent,
    InvalidatedEvent,
    OutputEvent,
    ProcessEvent,
    SessionState,
    SessionStateEvent,
    StoppedEvent,
    ThreadEvent,
)
from untitled3000.services.dap.protocol import DapError

log = logging.getLogger(__name__)

CLIENT_ID = "untitled3000"
CLIENT_NAME = "Untitled 3000"
DISCONNECT_TIMEOUT = 3.0
ADAPTER_EXIT_GRACE = 0.3  # s for the adapter to exit by itself before its tree is killed


def initialize_arguments(adapter_id: str) -> T.InitializeRequestArguments:
    """What we tell the adapter about ourselves (honest: only what the UI handles)."""
    return {
        "clientID": CLIENT_ID,
        "clientName": CLIENT_NAME,
        "adapterID": adapter_id,
        "locale": "en-US",
        "linesStartAt1": True,
        "columnsStartAt1": True,
        "pathFormat": "path",
        "supportsVariableType": True,
        "supportsVariablePaging": True,
        "supportsRunInTerminalRequest": False,
        "supportsMemoryReferences": False,
        "supportsProgressReporting": False,
        "supportsInvalidatedEvent": True,
        "supportsMemoryEvent": False,
        "supportsArgsCanBeInterpretedByShell": False,
        "supportsStartDebuggingRequest": False,
    }


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """Thread-safe snapshot of a session (``DebugManager.sessions()``)."""

    id: int
    name: str
    request: str
    state: SessionState
    capabilities: Mapping[str, Any] = field(default_factory=dict)
    exception_filters: tuple[M.ExceptionFilter, ...] = ()
    stopped_thread_id: int | None = None
    exit_code: int | None = None
    debuggee_pid: int | None = None
    adapter_pid: int | None = None
    timings: Mapping[str, float] = field(default_factory=dict)  # seconds since start()

    __hash__ = None  # type: ignore[assignment]

    @property
    def alive(self) -> bool:
        return self.state != "terminated"


class DebugSession:
    def __init__(
        self,
        session_id: int,
        config: LaunchConfig,
        prepared: PreparedLaunch,
        emit: Callable[[DebugEvent], None],
        *,
        settings: DebugSettings,
        adapter_id: str,
        breakpoints: Mapping[str, Sequence[Breakpoint]] | None = None,
        function_breakpoints: Sequence[FunctionBreakpoint] = (),
        exception_filters: Mapping[str, bool] | None = None,
        exception_conditions: Mapping[str, str] | None = None,
        on_change: Callable[[DebugSession], None] | None = None,
    ) -> None:
        self.id = session_id
        self.config = config
        self.prepared = prepared
        self.settings = settings
        self.adapter_id = adapter_id
        self._emit_fn = emit
        self._on_change = on_change
        self.state: SessionState = "initializing"
        self.capabilities: dict[str, Any] = {}
        self.exception_filters: tuple[M.ExceptionFilter, ...] = ()
        self.stopped_thread_id: int | None = None
        self.exit_code: int | None = None
        self.debuggee_pid: int | None = None
        self.timings: dict[str, float] = {}
        self.client = DebugAdapterClient(f"{adapter_id}#{session_id}", prepared.command, self)
        self._breakpoints: dict[str, tuple[str, tuple[Breakpoint, ...]]] = {}
        for path, bps in (breakpoints or {}).items():
            self._breakpoints[path_key(path)] = (path, tuple(bps))
        self._function_bps: tuple[FunctionBreakpoint, ...] = tuple(function_breakpoints)
        self._exc_choices: dict[str, bool] = dict(exception_filters or {})
        self._exc_conditions: dict[str, str] = dict(exception_conditions or {})
        self._adapter_ids: dict[int, int] = {}  # adapter breakpoint id → our Breakpoint.id
        self._bp_tasks: dict[str, asyncio.Task[None]] = {}
        self._bp_dirty: set[str] = set()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._initialized = asyncio.Event()
        self._configured = False
        # "Run Without Debugging": no breakpoints / exception filters are sent at all
        # (lldb-dap 21 ignores "noDebug" and would still stop at them)
        self.no_debug = bool(prepared.arguments.get("noDebug"))
        self._terminate_sent = False
        self._final: asyncio.Task[None] | None = None
        self._t0 = 0.0
        self.closed = asyncio.Event()

    # == snapshot ===========================================================================
    def info(self) -> SessionInfo:
        return SessionInfo(
            id=self.id,
            name=self.config.name,
            request=self.prepared.request,
            state=self.state,
            capabilities=dict(self.capabilities),
            exception_filters=self.exception_filters,
            stopped_thread_id=self.stopped_thread_id,
            exit_code=self.exit_code,
            debuggee_pid=self.debuggee_pid,
            adapter_pid=self.client.pid,
            timings=dict(self.timings),
        )

    def supports(self, capability: str) -> bool:
        return bool(self.capabilities.get(capability))

    @property
    def alive(self) -> bool:
        return self.state != "terminated"

    # == start ==============================================================================
    async def start(self) -> None:
        """Spawn the adapter and run the handshake (see the module docstring)."""
        self._t0 = time.perf_counter()
        self._emit(SessionStateEvent(self.id, "initializing", self.config.name))
        timeout = self.settings.adapter_timeout_s
        launch_task: asyncio.Task[Any] | None = None
        try:
            await self.client.start()
            self._mark("spawned")
            caps = await self.client.request(
                "initialize", initialize_arguments(self.adapter_id), timeout=timeout
            )
            self._mark("initialized_response")
            self._set_capabilities(caps if isinstance(caps, dict) else {})
            launch_task = asyncio.create_task(
                self.client.request(self.prepared.request, self.prepared.arguments, timeout=None)
            )
            await self._wait_initialized(launch_task, timeout)
            self._mark("initialized_event")
            await self._configure()
            self._mark("configured")
            async with asyncio.timeout(timeout):
                await launch_task
            self._mark("launched")
        except BaseException as e:
            if launch_task is not None and not launch_task.done():
                launch_task.cancel()
            if launch_task is not None:
                with contextlib.suppress(BaseException):
                    await launch_task
            message = _describe(e, self.prepared.request)
            tail = self.client.stderr_tail
            if tail and not isinstance(e, DapError):
                message += "\n" + "\n".join(tail)
            await asyncio.shield(self._finalize(message, error=True))
            raise
        if self.state == "initializing":
            self._set_state("running")

    async def _wait_initialized(self, launch_task: asyncio.Task[Any], timeout: float) -> None:
        waiter = asyncio.create_task(self._initialized.wait())
        try:
            async with asyncio.timeout(timeout):
                while not self._initialized.is_set():
                    done, _ = await asyncio.wait(
                        {waiter, launch_task}, return_when=asyncio.FIRST_COMPLETED
                    )
                    if launch_task in done:
                        launch_task.result()  # raises the launch error
                        if not self._initialized.is_set():
                            await waiter  # launched first (allowed): still wait for it
                        break
        except TimeoutError:
            raise TimeoutError("the debug adapter did not send 'initialized'") from None
        finally:
            if not waiter.done():
                waiter.cancel()

    async def _configure(self) -> None:
        self._configured = True
        if self.no_debug:
            if self.supports("supportsConfigurationDoneRequest"):
                await self.client.request(
                    "configurationDone", None, timeout=self.settings.adapter_timeout_s
                )
            return
        for key in list(self._breakpoints):
            self._schedule_breakpoints(key)
        work: list[Any] = list(self._bp_tasks.values())
        if self._function_bps and self.supports("supportsFunctionBreakpoints"):
            work.append(self._send_function_breakpoints())
        if self.exception_filters:
            work.append(self._send_exception_filters())
        if work:
            await asyncio.gather(*work, return_exceptions=True)
        if self.supports("supportsConfigurationDoneRequest"):
            await self.client.request(
                "configurationDone", None, timeout=self.settings.adapter_timeout_s
            )

    def _set_capabilities(self, caps: Mapping[str, Any]) -> None:
        self.capabilities.update(caps)
        self.exception_filters = M.exception_filters_from_caps(self.capabilities)
        self.client.supports_cancel = self.supports("supportsCancelRequest")
        self._emit(CapabilitiesEvent(self.id, dict(self.capabilities), self.exception_filters))
        self._changed()

    # == breakpoints ========================================================================
    def update_breakpoints(self, path: str, bps: Sequence[Breakpoint]) -> None:
        key = path_key(path)
        self._breakpoints[key] = (path, tuple(bps))
        if self._configured and self.alive and not self.no_debug:
            self._schedule_breakpoints(key)

    def update_function_breakpoints(self, bps: Sequence[FunctionBreakpoint]) -> None:
        self._function_bps = tuple(bps)
        if (
            self._configured
            and self.alive
            and not self.no_debug
            and self.supports("supportsFunctionBreakpoints")
        ):
            self._spawn(self._send_function_breakpoints())

    def update_exception_filters(
        self, choices: Mapping[str, bool], conditions: Mapping[str, str] | None = None
    ) -> None:
        self._exc_choices = dict(choices)
        if conditions is not None:
            self._exc_conditions = dict(conditions)
        if self._configured and self.alive and not self.no_debug and self.exception_filters:
            self._spawn(self._send_exception_filters())

    def _schedule_breakpoints(self, key: str) -> None:
        task = self._bp_tasks.get(key)
        if task is not None and not task.done():
            self._bp_dirty.add(key)
            return
        self._bp_tasks[key] = self._spawn(self._breakpoint_worker(key))

    async def _breakpoint_worker(self, key: str) -> None:
        while True:
            self._bp_dirty.discard(key)
            path, bps = self._breakpoints[key]
            await self._send_breakpoints(path, bps)
            if key not in self._bp_dirty or not self.alive:
                return

    async def _send_breakpoints(self, path: str, bps: tuple[Breakpoint, ...]) -> None:
        enabled = [b for b in bps if b.enabled]
        wanted: list[T.SourceBreakpoint] = []
        for b in enabled:
            sb: T.SourceBreakpoint = {"line": b.line + 1}
            if b.condition:
                sb["condition"] = b.condition
            if b.hit_condition:
                sb["hitCondition"] = b.hit_condition
            if b.log_message:
                sb["logMessage"] = b.log_message
            wanted.append(sb)
        args = {
            "source": M.source_to_dap(path),
            "breakpoints": wanted,
            "lines": [w["line"] for w in wanted],
            "sourceModified": False,
        }
        statuses: list[BreakpointStatus] = []
        try:
            body = await self._request("setBreakpoints", args)
        except (DapError, TimeoutError) as e:
            msg = e.message if isinstance(e, DapError) else "no answer from the debug adapter"
            statuses = [BreakpointStatus(b.id, False, None, msg) for b in enabled]
        except AdapterNotRunning:
            return
        else:
            results = body.get("breakpoints") if isinstance(body, dict) else None
            results = results if isinstance(results, list) else []
            for i, b in enumerate(enabled):
                r = results[i] if i < len(results) and isinstance(results[i], dict) else {}
                statuses.append(self._status(b.id, cast(T.Breakpoint, r)))
        statuses += [BreakpointStatus(b.id, False, None, "disabled") for b in bps if not b.enabled]
        if statuses:
            self._emit(BreakpointStatusEvent(self.id, tuple(statuses)))

    def _status(self, our_id: int, r: T.Breakpoint) -> BreakpointStatus:
        aid = r.get("id")
        adapter_id = aid if isinstance(aid, int) and not isinstance(aid, bool) else None
        if adapter_id is not None:
            self._adapter_ids[adapter_id] = our_id
        line = r.get("line")
        return BreakpointStatus(
            our_id,
            bool(r.get("verified", False)),
            line - 1 if isinstance(line, int) and line > 0 else None,
            str(r.get("message") or ""),
            adapter_id,
        )

    async def _send_function_breakpoints(self) -> None:
        wanted: list[T.FunctionBreakpoint] = []
        for f in self._function_bps:
            if not f.enabled:
                continue
            fb: T.FunctionBreakpoint = {"name": f.name}
            if f.condition:
                fb["condition"] = f.condition
            if f.hit_condition:
                fb["hitCondition"] = f.hit_condition
            wanted.append(fb)
        with contextlib.suppress(DapError, TimeoutError, AdapterNotRunning):
            await self._request("setFunctionBreakpoints", {"breakpoints": wanted})

    def active_exception_filters(self) -> list[str]:
        return [
            f.filter for f in self.exception_filters if self._exc_choices.get(f.filter, f.default)
        ]

    async def _send_exception_filters(self) -> None:
        active = self.active_exception_filters()
        args: dict[str, Any] = {"filters": active}
        if self.supports("supportsExceptionFilterOptions"):
            options: list[T.ExceptionFilterOptions] = []
            for fid in active:
                opt: T.ExceptionFilterOptions = {"filterId": fid}
                cond = self._exc_conditions.get(fid)
                if cond:
                    opt["condition"] = cond
                options.append(opt)
            args = {"filters": [], "filterOptions": options}
        with contextlib.suppress(DapError, TimeoutError, AdapterNotRunning):
            await self._request("setExceptionBreakpoints", args)

    # == execution control ==================================================================
    async def resume(
        self,
        command: str,
        thread_id: int | None = None,
        *,
        granularity: M.StepGranularity | None = None,
    ) -> None:
        """``continue`` / ``next`` / ``stepIn`` / ``stepOut`` (see the module docstring)."""
        tid = await self._thread(thread_id)
        args: dict[str, Any] = {"threadId": tid}
        if granularity is not None and command != "continue":
            args["granularity"] = granularity
        previous = self.state
        if self.state == "stopped":
            self._set_state("running")
        try:
            await self._request(command, args)
        except BaseException:
            if self.state == "running" and previous == "stopped":
                self._set_state("stopped")
            raise

    async def pause(self, thread_id: int | None = None) -> None:
        tid = thread_id if thread_id is not None else await self._first_thread_id()
        await self._request("pause", {"threadId": tid})

    async def terminate(self) -> None:
        """Stop the debuggee: ``terminate`` (graceful, if supported) → ``disconnect`` with
        ``terminateDebuggee`` → kill the adapter tree. Attach sessions only disconnect (the
        debuggee keeps running). A second call skips the graceful step."""
        if not self.alive:
            return
        if self.prepared.request == "attach":
            await self.disconnect(terminate_debuggee=False)
            return
        if self.supports("supportsTerminateRequest") and not self._terminate_sent:
            self._terminate_sent = True
            with contextlib.suppress(DapError, TimeoutError, AdapterNotRunning):
                await self._request("terminate", {})
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self.settings.adapter_timeout_s / 3):
                    await self.closed.wait()
            if not self.alive:
                return
        await self.disconnect(terminate_debuggee=True)

    async def disconnect(self, terminate_debuggee: bool | None = None) -> None:
        if not self.alive:
            return
        if self.client.running:
            args: dict[str, Any] = {"restart": False}
            if terminate_debuggee is not None and (
                self.supports("supportTerminateDebuggee")
                or self.supports("supportsTerminateDebuggee")
            ):
                args["terminateDebuggee"] = terminate_debuggee
            with contextlib.suppress(DapError, TimeoutError, AdapterNotRunning):
                await self.client.request("disconnect", args, timeout=DISCONNECT_TIMEOUT)
        await self._finalize()

    async def kill(self, message: str = "") -> None:
        """Kill the adapter tree now (shutdown, unresponsive adapter)."""
        await self._finalize(message)

    # == inspection =========================================================================
    async def threads(self) -> list[M.Thread]:
        body = await self._request("threads", None)
        raw = body.get("threads") if isinstance(body, dict) else None
        return [M.thread_from_dap(t) for t in raw or [] if isinstance(t, dict)]

    async def stack_trace(
        self, thread_id: int | None = None, start: int = 0, levels: int = 20
    ) -> M.StackPage:
        tid = await self._thread(thread_id)
        args: dict[str, Any] = {"threadId": tid, "startFrame": start}
        if levels > 0:
            args["levels"] = levels
        body = await self._request("stackTrace", args)
        return M.stack_page_from_dap(body, start)

    async def scopes(self, frame_id: int) -> list[M.Scope]:
        body = await self._request("scopes", {"frameId": frame_id})
        raw = body.get("scopes") if isinstance(body, dict) else None
        return [M.scope_from_dap(s) for s in raw or [] if isinstance(s, dict)]

    async def variables(
        self,
        variables_reference: int,
        *,
        start: int | None = None,
        count: int | None = None,
        filter: str | None = None,
    ) -> list[M.Variable]:
        args: dict[str, Any] = {"variablesReference": variables_reference}
        if filter in ("indexed", "named"):
            args["filter"] = filter
        if start is not None:
            args["start"] = start
        if count is not None:
            args["count"] = count
        body = await self._request("variables", args)
        raw = body.get("variables") if isinstance(body, dict) else None
        return [M.variable_from_dap(v) for v in raw or [] if isinstance(v, dict)]

    async def evaluate(
        self, expression: str, frame_id: int | None = None, context: M.EvaluateContext = "repl"
    ) -> M.EvaluateResult:
        args: dict[str, Any] = {"expression": expression, "context": context}
        if frame_id is not None:
            args["frameId"] = frame_id
        body = await self._request("evaluate", args)
        return M.evaluate_from_dap(body)

    async def set_variable(self, variables_reference: int, name: str, value: str) -> M.Variable:
        if not self.supports("supportsSetVariable"):
            raise DapError("setVariable", "the debug adapter cannot change variables")
        body = await self._request(
            "setVariable", {"variablesReference": variables_reference, "name": name, "value": value}
        )
        return M.set_variable_from_dap(body, name)

    async def exception_info(self, thread_id: int | None = None) -> M.ExceptionInfo:
        if not self.supports("supportsExceptionInfoRequest"):
            raise DapError("exceptionInfo", "the debug adapter has no exception details")
        tid = await self._thread(thread_id)
        body = await self._request("exceptionInfo", {"threadId": tid})
        return M.exception_info_from_dap(body)

    async def completions(
        self, text: str, column: int, frame_id: int | None = None
    ) -> list[M.Completion]:
        """Debug console completion for ``text`` with the caret at 0-based ``column``."""
        if not self.supports("supportsCompletionsRequest"):
            return []
        args: dict[str, Any] = {"text": text, "column": column + 1}
        if frame_id is not None:
            args["frameId"] = frame_id
        body = await self._request("completions", args)
        raw = body.get("targets") if isinstance(body, dict) else None
        return [M.completion_from_dap(t) for t in raw or [] if isinstance(t, dict)]

    async def source(self, source_reference: int, path: str | None = None) -> str:
        args: dict[str, Any] = {"sourceReference": source_reference}
        if path:
            args["source"] = {"path": path, "sourceReference": source_reference}
        body = await self._request("source", args)
        content = body.get("content") if isinstance(body, dict) else None
        return content if isinstance(content, str) else ""

    # == adapter hooks (called by the client) ===============================================
    def on_event(self, event: str, body: Any) -> None:
        b: dict[str, Any] = body if isinstance(body, dict) else {}
        match event:
            case "initialized":
                self._initialized.set()
            case "stopped":
                self._on_stopped(cast(T.StoppedEventBody, b))
            case "continued":
                tid = _opt_int(b.get("threadId"))
                self._emit(
                    ContinuedEvent(self.id, tid, b.get("allThreadsContinued", True) is not False)
                )
                if self.state == "stopped":
                    self._set_state("running")
            case "exited":
                self.exit_code = _opt_int(b.get("exitCode"))
                code = self.exit_code if self.exit_code is not None else 0
                self._emit(ExitedEvent(self.id, code))
                if self.alive:
                    self._set_state("exited")
            case "terminated":
                self._spawn(self.disconnect())
            case "output":
                self._on_output(cast(T.OutputEventBody, b))
            case "thread":
                tid = _opt_int(b.get("threadId"))
                if tid is not None:
                    self._emit(ThreadEvent(self.id, str(b.get("reason", "")), tid))
            case "breakpoint":
                bp = b.get("breakpoint")
                aid = bp.get("id") if isinstance(bp, dict) else None
                our = self._adapter_ids.get(aid) if isinstance(aid, int) else None
                if our is not None and b.get("reason") != "removed":
                    st = self._status(our, cast(T.Breakpoint, bp))
                    self._emit(BreakpointStatusEvent(self.id, (st,)))
            case "process":
                self.debuggee_pid = _opt_int(b.get("systemProcessId"))
                self._emit(
                    ProcessEvent(
                        self.id,
                        str(b.get("name", "")),
                        self.debuggee_pid,
                        str(b.get("startMethod", "")),
                    )
                )
                self._changed()
            case "capabilities":
                caps = b.get("capabilities")
                if isinstance(caps, dict):
                    self._set_capabilities(caps)
            case "invalidated":
                areas = b.get("areas")
                self._emit(
                    InvalidatedEvent(
                        self.id,
                        tuple(a for a in areas if isinstance(a, str))
                        if isinstance(areas, list)
                        else ("all",),
                        _opt_int(b.get("threadId")),
                        _opt_int(b.get("stackFrameId")),
                    )
                )
            case _:
                self._emit(AdapterEvent(self.id, event, body))

    async def on_reverse_request(self, command: str, arguments: Any) -> Any:
        if command == "runInTerminal":
            raise DapError(command, "running in a terminal is not supported")
        if command == "startDebugging":
            raise DapError(command, "child debug sessions are not supported")
        raise DapError(command, f"unsupported request: {command}")

    def on_exit(self, returncode: int | None, message: str) -> None:
        if self.alive and self._final is None:
            self._spawn(self._finalize(message, error=True))

    # == internals ==========================================================================
    def _on_stopped(self, b: T.StoppedEventBody) -> None:
        tid = _opt_int(b.get("threadId"))
        if tid is not None:
            self.stopped_thread_id = tid
        hits: list[int] = []
        for aid in b.get("hitBreakpointIds") or []:
            our = self._adapter_ids.get(aid)
            if our is not None:
                hits.append(our)
        ev = StoppedEvent(
            self.id,
            str(b.get("reason", "")),
            tid,
            bool(b.get("allThreadsStopped", False)),
            tuple(hits),
            str(b.get("description") or ""),
            str(b.get("text") or ""),
            bool(b.get("preserveFocusHint", False)),
        )
        self._emit(ev)
        if self.alive:
            self._set_state("stopped")

    def _on_output(self, b: T.OutputEventBody) -> None:
        category = b.get("category") or "console"
        if category == "telemetry":
            return
        src = M.source_from_dap(b.get("source"))
        line = b.get("line")
        self._emit(
            OutputEvent(
                self.id,
                category,
                str(b.get("output", "")),
                src.path if src is not None else None,
                line - 1 if isinstance(line, int) and line > 0 else None,
                b.get("group"),
                _opt_int(b.get("variablesReference")) or 0,
            )
        )

    async def _thread(self, thread_id: int | None) -> int:
        if thread_id is not None:
            return thread_id
        if self.stopped_thread_id is not None:
            return self.stopped_thread_id
        return await self._first_thread_id()

    async def _first_thread_id(self) -> int:
        threads = await self.threads()
        if not threads:
            raise DapError("threads", "the debuggee has no threads")
        return threads[0].id

    async def _request(self, command: str, arguments: Any) -> Any:
        if not self.alive:
            raise AdapterNotRunning("the debug session has ended")
        return await self.client.request(
            command, arguments, timeout=self.settings.request_timeout_s
        )

    async def _finalize(self, message: str = "", *, error: bool = False) -> None:
        if self._final is None:
            self._final = asyncio.ensure_future(self._do_finalize(message, error))
        await asyncio.shield(self._final)

    async def _do_finalize(self, message: str, error: bool) -> None:
        try:
            await self.client.stop(timeout=ADAPTER_EXIT_GRACE)
        except Exception:
            log.exception("session %s: stopping the adapter failed", self.id)
        for t in list(self._tasks):
            if t is not asyncio.current_task() and not t.done():
                t.cancel()
        self.state = "terminated"
        self._mark("terminated")
        self._emit(
            SessionStateEvent(
                self.id, "terminated", self.config.name, message, error, self.exit_code
            )
        )
        self._changed()
        self.closed.set()

    def _set_state(self, state: SessionState) -> None:
        if self.state == state or self.state == "terminated":
            return
        self.state = state
        self._emit(
            SessionStateEvent(
                self.id,
                state,
                self.config.name,
                exit_code=self.exit_code if state == "exited" else None,
            )
        )
        self._changed()

    def _emit(self, ev: DebugEvent) -> None:
        try:
            self._emit_fn(ev)
        except Exception:
            log.exception("debug event sink failed for %r", type(ev).__name__)

    def _changed(self) -> None:
        if self._on_change is not None:
            try:
                self._on_change(self)
            except Exception:
                log.exception("session change hook failed")

    def _spawn(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks_done)
        return task

    def _tasks_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.debug("session %s task failed: %r", self.id, task.exception())

    def _mark(self, name: str) -> None:
        self.timings[name] = time.perf_counter() - self._t0


def _opt_int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _describe(e: BaseException, request: str) -> str:
    if isinstance(e, DapError):
        return f"{request} failed: {e.message}"
    if isinstance(e, TimeoutError):
        return str(e) or "the debug adapter did not answer in time"
    if isinstance(e, asyncio.CancelledError):
        return "cancelled"
    if isinstance(e, OSError) and not isinstance(e, ConnectionError):
        return f"cannot start the debug adapter: {e}"
    return str(e) or type(e).__name__
