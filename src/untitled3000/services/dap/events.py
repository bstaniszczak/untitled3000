"""Events the debug manager sends to its sink (small frozen dataclasses).

The sink is called **on the async loop thread**; the UI wraps it with ``dispatcher.post``.
Every event carries the ``session_id`` it belongs to. Lines are 0-based.

Order for a normal run: ``SessionStateEvent(initializing)`` → ``CapabilitiesEvent`` →
``BreakpointStatusEvent``\\ s → ``SessionStateEvent(running)`` → (``StoppedEvent`` /
``SessionStateEvent(stopped)`` ⇄ ``ContinuedEvent`` / ``SessionStateEvent(running)``)* →
``ExitedEvent`` / ``SessionStateEvent(exited)`` → ``SessionStateEvent(terminated)``.
``OutputEvent``, ``ThreadEvent``, ``ProcessEvent`` … arrive whenever the adapter sends them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from untitled3000.core.breakpoints import BreakpointStatus
from untitled3000.services.dap.models import ExceptionFilter

type SessionState = Literal["initializing", "running", "stopped", "exited", "terminated"]


@dataclass(frozen=True, slots=True)
class SessionStateEvent:
    """State machine of a session: ``initializing`` (adapter starting, handshake) →
    ``running`` ⇄ ``stopped`` → ``exited`` (debuggee gone, exit code known; may be skipped)
    → ``terminated`` (final; adapter stopped). ``message`` explains a failed start or an
    adapter crash (``error`` True)."""

    session_id: int
    state: SessionState
    name: str = ""  # launch configuration name
    message: str = ""
    error: bool = False
    exit_code: int | None = None


@dataclass(frozen=True, slots=True)
class CapabilitiesEvent:
    """The adapter's capabilities (after ``initialize``; again if it sends ``capabilities``)."""

    session_id: int
    capabilities: dict[str, Any]
    exception_filters: tuple[ExceptionFilter, ...]


@dataclass(frozen=True, slots=True)
class StoppedEvent:
    """``stopped``: reason ``breakpoint`` / ``step`` / ``exception`` / ``pause`` / ``entry`` /
    ``goto`` / ``function breakpoint`` / ``data breakpoint`` / …. ``hit_breakpoint_ids`` are
    *our* :class:`~untitled3000.core.breakpoints.Breakpoint` ids."""

    session_id: int
    reason: str
    thread_id: int | None
    all_threads_stopped: bool = False
    hit_breakpoint_ids: tuple[int, ...] = ()
    description: str = ""
    text: str = ""
    preserve_focus: bool = False


@dataclass(frozen=True, slots=True)
class ContinuedEvent:
    session_id: int
    thread_id: int | None
    all_threads: bool = True


@dataclass(frozen=True, slots=True)
class ThreadEvent:
    """``thread``: reason ``started`` / ``exited``."""

    session_id: int
    reason: str
    thread_id: int


@dataclass(frozen=True, slots=True)
class OutputEvent:
    """``output``: category ``console`` (adapter messages, logpoints in some adapters),
    ``stdout`` / ``stderr`` (the debuggee), ``important``, ``telemetry`` (never sent: dropped
    by the manager). ``output`` usually ends with a newline; join chunks as they come."""

    session_id: int
    category: str
    output: str
    path: str | None = None
    line: int | None = None
    group: str | None = None  # "start" | "startCollapsed" | "end"
    variables_reference: int = 0


@dataclass(frozen=True, slots=True)
class BreakpointStatusEvent:
    """Verification results (``setBreakpoints`` responses / ``breakpoint`` events):
    apply with ``BreakpointStore.apply_status(event.statuses)``."""

    session_id: int
    statuses: tuple[BreakpointStatus, ...]


@dataclass(frozen=True, slots=True)
class ExitedEvent:
    session_id: int
    exit_code: int


@dataclass(frozen=True, slots=True)
class ProcessEvent:
    """``process``: the debuggee process (``pid`` may be None)."""

    session_id: int
    name: str
    pid: int | None
    start_method: str = ""  # "launch" | "attach" | "attachForSuspendedLaunch"


@dataclass(frozen=True, slots=True)
class InvalidatedEvent:
    """``invalidated``: refetch ``areas`` (``all`` / ``stacks`` / ``threads`` / ``variables``)."""

    session_id: int
    areas: tuple[str, ...]
    thread_id: int | None = None
    frame_id: int | None = None


@dataclass(frozen=True, slots=True)
class AdapterEvent:
    """Any other adapter event (``module``, ``loadedSource``, ``debugpySockets`` …), raw."""

    session_id: int
    event: str
    body: Any


type DebugEvent = (
    SessionStateEvent
    | CapabilitiesEvent
    | StoppedEvent
    | ContinuedEvent
    | ThreadEvent
    | OutputEvent
    | BreakpointStatusEvent
    | ExitedEvent
    | ProcessEvent
    | InvalidatedEvent
    | AdapterEvent
)
