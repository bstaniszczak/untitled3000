"""Hand-written ``TypedDict``\\ s for the Debug Adapter Protocol subset we use.

Shapes copied from https://microsoft.github.io/debug-adapter-protocol/specification (only the
fields we read or send). Plain dicts at runtime. Lines/columns here are DAP's (1-based, we
announce ``linesStartAt1``/``columnsStartAt1``); :mod:`~untitled3000.services.dap.models`
converts to the editor's 0-based values.
"""

from __future__ import annotations

from typing import Any, Literal, NotRequired, TypedDict


class Source(TypedDict, total=False):
    name: str
    path: str
    sourceReference: int
    presentationHint: Literal["normal", "emphasize", "deemphasize"]
    origin: str


class SourceBreakpoint(TypedDict):
    line: int
    column: NotRequired[int]
    condition: NotRequired[str]
    hitCondition: NotRequired[str]
    logMessage: NotRequired[str]


class FunctionBreakpoint(TypedDict):
    name: str
    condition: NotRequired[str]
    hitCondition: NotRequired[str]


class Breakpoint(TypedDict):
    verified: bool
    id: NotRequired[int]
    message: NotRequired[str]
    source: NotRequired[Source]
    line: NotRequired[int]
    column: NotRequired[int]
    endLine: NotRequired[int]
    endColumn: NotRequired[int]
    reason: NotRequired[Literal["pending", "failed"]]


class ExceptionBreakpointsFilter(TypedDict):
    filter: str
    label: str
    description: NotRequired[str]
    default: NotRequired[bool]
    supportsCondition: NotRequired[bool]
    conditionDescription: NotRequired[str]


class ExceptionFilterOptions(TypedDict):
    filterId: str
    condition: NotRequired[str]


class Capabilities(TypedDict, total=False):
    supportsConfigurationDoneRequest: bool
    supportsFunctionBreakpoints: bool
    supportsConditionalBreakpoints: bool
    supportsHitConditionalBreakpoints: bool
    supportsEvaluateForHovers: bool
    exceptionBreakpointFilters: list[ExceptionBreakpointsFilter]
    supportsStepBack: bool
    supportsSetVariable: bool
    supportsRestartFrame: bool
    supportsGotoTargetsRequest: bool
    supportsStepInTargetsRequest: bool
    supportsCompletionsRequest: bool
    supportsModulesRequest: bool
    supportsRestartRequest: bool
    supportsExceptionOptions: bool
    supportsValueFormattingOptions: bool
    supportsExceptionInfoRequest: bool
    supportTerminateDebuggee: bool
    supportsTerminateDebuggee: bool  # debugpy's spelling (the spec says supportTerminateDebuggee)
    supportsDelayedStackTraceLoading: bool
    supportsLoadedSourcesRequest: bool
    supportsLogPoints: bool
    supportsTerminateThreadsRequest: bool
    supportsSetExpression: bool
    supportsTerminateRequest: bool
    supportsCancelRequest: bool
    supportsExceptionFilterOptions: bool
    supportsSingleThreadExecutionRequests: bool
    supportsClipboardContext: bool


class InitializeRequestArguments(TypedDict, total=False):
    clientID: str
    clientName: str
    adapterID: str
    locale: str
    linesStartAt1: bool
    columnsStartAt1: bool
    pathFormat: Literal["path", "uri"]
    supportsVariableType: bool
    supportsVariablePaging: bool
    supportsRunInTerminalRequest: bool
    supportsMemoryReferences: bool
    supportsProgressReporting: bool
    supportsInvalidatedEvent: bool
    supportsMemoryEvent: bool
    supportsArgsCanBeInterpretedByShell: bool
    supportsStartDebuggingRequest: bool


class Thread(TypedDict):
    id: int
    name: str


class StackFrame(TypedDict):
    id: int
    name: str
    line: int
    column: int
    source: NotRequired[Source]
    endLine: NotRequired[int]
    endColumn: NotRequired[int]
    moduleId: NotRequired[int | str]
    presentationHint: NotRequired[Literal["normal", "label", "subtle"]]


class StackTraceResponseBody(TypedDict):
    stackFrames: list[StackFrame]
    totalFrames: NotRequired[int]


class Scope(TypedDict):
    name: str
    variablesReference: int
    expensive: bool
    presentationHint: NotRequired[str]
    namedVariables: NotRequired[int]
    indexedVariables: NotRequired[int]
    source: NotRequired[Source]
    line: NotRequired[int]


class VariablePresentationHint(TypedDict, total=False):
    kind: str
    attributes: list[str]
    visibility: str
    lazy: bool


class Variable(TypedDict):
    name: str
    value: str
    variablesReference: int
    type: NotRequired[str]
    presentationHint: NotRequired[VariablePresentationHint]
    evaluateName: NotRequired[str]
    namedVariables: NotRequired[int]
    indexedVariables: NotRequired[int]


class EvaluateResponseBody(TypedDict):
    result: str
    variablesReference: int
    type: NotRequired[str]
    presentationHint: NotRequired[VariablePresentationHint]
    namedVariables: NotRequired[int]
    indexedVariables: NotRequired[int]


class ExceptionDetails(TypedDict, total=False):
    message: str
    typeName: str
    fullTypeName: str
    evaluateName: str
    stackTrace: str


class ExceptionInfoResponseBody(TypedDict):
    exceptionId: str
    breakMode: Literal["never", "always", "unhandled", "userUnhandled"]
    description: NotRequired[str]
    details: NotRequired[ExceptionDetails]


class CompletionItem(TypedDict):
    label: str
    text: NotRequired[str]
    sortText: NotRequired[str]
    type: NotRequired[str]
    start: NotRequired[int]
    length: NotRequired[int]


class StoppedEventBody(TypedDict):
    reason: str
    description: NotRequired[str]
    threadId: NotRequired[int]
    preserveFocusHint: NotRequired[bool]
    text: NotRequired[str]
    allThreadsStopped: NotRequired[bool]
    hitBreakpointIds: NotRequired[list[int]]


class OutputEventBody(TypedDict):
    output: str
    category: NotRequired[str]
    group: NotRequired[Literal["start", "startCollapsed", "end"]]
    variablesReference: NotRequired[int]
    source: NotRequired[Source]
    line: NotRequired[int]
    column: NotRequired[int]
    data: NotRequired[Any]
