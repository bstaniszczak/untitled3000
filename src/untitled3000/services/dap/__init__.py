"""Debugger service: DAP client, sessions, debugpy adapter, the UI-facing manager.

wx-free; everything runs on the AsyncRuntime loop. See ``docs/dev/debugger.md``.
"""

from untitled3000.services.dap.adapters import (
    AdapterCommand,
    AdapterSocket,
    DebugAdapter,
    PreparedLaunch,
    ProjectContext,
    PythonAdapter,
    get_adapter,
    known_types,
    register_adapter,
)
from untitled3000.services.dap.client import AdapterNotRunning, DebugAdapterClient
from untitled3000.services.dap.config import DebugSettings, settings_from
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
from untitled3000.services.dap.manager import DebugManager, NoSession, SessionActive
from untitled3000.services.dap.models import (
    Completion,
    EvaluateContext,
    EvaluateResult,
    ExceptionFilter,
    ExceptionInfo,
    Scope,
    Source,
    StackFrame,
    StackPage,
    StepGranularity,
    Thread,
    Variable,
)
from untitled3000.services.dap.protocol import DapError
from untitled3000.services.dap.python import Interpreter, debuggee_env, resolve_interpreter
from untitled3000.services.dap.session import DebugSession, SessionInfo

__all__ = [
    "AdapterCommand",
    "AdapterEvent",
    "AdapterNotRunning",
    "AdapterSocket",
    "BreakpointStatusEvent",
    "CapabilitiesEvent",
    "Completion",
    "ContinuedEvent",
    "DapError",
    "DebugAdapter",
    "DebugAdapterClient",
    "DebugEvent",
    "DebugManager",
    "DebugSession",
    "DebugSettings",
    "EvaluateContext",
    "EvaluateResult",
    "ExceptionFilter",
    "ExceptionInfo",
    "ExitedEvent",
    "Interpreter",
    "InvalidatedEvent",
    "NoSession",
    "OutputEvent",
    "PreparedLaunch",
    "ProcessEvent",
    "ProjectContext",
    "PythonAdapter",
    "Scope",
    "SessionActive",
    "SessionInfo",
    "SessionState",
    "SessionStateEvent",
    "Source",
    "StackFrame",
    "StackPage",
    "StepGranularity",
    "StoppedEvent",
    "Thread",
    "ThreadEvent",
    "Variable",
    "debuggee_env",
    "get_adapter",
    "known_types",
    "register_adapter",
    "resolve_interpreter",
    "settings_from",
]
