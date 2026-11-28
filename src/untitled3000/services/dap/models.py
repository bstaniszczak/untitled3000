"""Debugger result models (frozen dataclasses, thread-safe) and their conversion from DAP.

Lines and columns are the editor's: **0-based** (DAP's are 1-based; we announce
``linesStartAt1``/``columnsStartAt1``). Columns count characters (DAP does not define the
unit; adapters use code points), not UTF-8 bytes. ``None`` where the adapter gave nothing.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from untitled3000.services.dap import types as T

type EvaluateContext = Literal["watch", "repl", "hover", "clipboard", "variables"]
type StepGranularity = Literal["statement", "line", "instruction"]


@dataclass(frozen=True, slots=True)
class Thread:
    id: int
    name: str


@dataclass(frozen=True, slots=True)
class Source:
    name: str = ""
    path: str | None = None
    source_reference: int = 0  # > 0: content only via DebugManager.source()
    presentation_hint: str = "normal"
    origin: str = ""


@dataclass(frozen=True, slots=True)
class StackFrame:
    id: int
    name: str
    source: Source | None
    line: int  # 0-based (-1: no line, e.g. a native frame)
    column: int  # 0-based
    end_line: int | None = None
    end_column: int | None = None
    presentation_hint: str = "normal"  # "normal" | "label" | "subtle"
    module_id: int | str | None = None

    @property
    def path(self) -> str | None:
        return self.source.path if self.source is not None else None


@dataclass(frozen=True, slots=True)
class StackPage:
    """One ``stackTrace`` page: ``frames[0]`` is frame number ``start``; ``total`` is the
    adapter's ``totalFrames`` (None: unknown — ask for more until a short page)."""

    frames: tuple[StackFrame, ...]
    start: int
    total: int | None


@dataclass(frozen=True, slots=True)
class Scope:
    name: str
    variables_reference: int
    expensive: bool = False
    presentation_hint: str = ""  # "arguments" | "locals" | "registers" | "returnValue" | …
    named_variables: int | None = None
    indexed_variables: int | None = None


@dataclass(frozen=True, slots=True)
class Variable:
    name: str
    value: str
    type: str = ""
    variables_reference: int = 0  # > 0: has children (DebugManager.variables(reference))
    named_variables: int | None = None
    indexed_variables: int | None = None  # set: page children with start/count
    evaluate_name: str | None = None  # expression for "add to watch" / "copy as expression"
    kind: str = ""  # presentationHint.kind: "property", "method", "class", "data", …
    attributes: tuple[str, ...] = ()  # presentationHint.attributes: "readOnly", "rawString", …
    visibility: str = ""  # presentationHint.visibility: "public", "private", …
    lazy: bool = False  # presentationHint.lazy: fetch the value with variables(reference)

    @property
    def expandable(self) -> bool:
        return self.variables_reference > 0


@dataclass(frozen=True, slots=True)
class EvaluateResult:
    result: str
    type: str = ""
    variables_reference: int = 0
    named_variables: int | None = None
    indexed_variables: int | None = None


@dataclass(frozen=True, slots=True)
class ExceptionFilter:
    """One of the adapter's ``exceptionBreakpointFilters`` (debugpy: raised / uncaught /
    userUnhandled)."""

    filter: str
    label: str
    description: str = ""
    default: bool = False
    supports_condition: bool = False
    condition_description: str = ""


@dataclass(frozen=True, slots=True)
class ExceptionInfo:
    exception_id: str
    description: str = ""
    break_mode: str = ""
    type_name: str = ""
    message: str = ""
    stack_trace: str = ""
    evaluate_name: str = ""


@dataclass(frozen=True, slots=True)
class Completion:
    label: str
    text: str = ""
    type: str = ""
    start: int | None = None  # 0-based offset (UTF-16 units) in the text where it starts
    length: int = 0


# == conversion ================================================================================
def _int(v: Any, default: int = 0) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else default


def _opt_int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _str(v: Any) -> str:
    return v if isinstance(v, str) else ""


def _line0(v: Any) -> int | None:
    """DAP 1-based line/column → 0-based (None if absent/invalid)."""
    n = _opt_int(v)
    return n - 1 if n is not None and n > 0 else None


def source_from_dap(d: Any) -> Source | None:
    if not isinstance(d, Mapping):
        return None
    path = d.get("path")
    return Source(
        name=_str(d.get("name")),
        path=path if isinstance(path, str) and path else None,
        source_reference=_int(d.get("sourceReference")),
        presentation_hint=_str(d.get("presentationHint")) or "normal",
        origin=_str(d.get("origin")),
    )


def source_to_dap(path: str) -> T.Source:
    return {"path": path, "name": os.path.basename(path)}


def thread_from_dap(d: Any) -> Thread:
    return (
        Thread(_int(d.get("id")), _str(d.get("name"))) if isinstance(d, Mapping) else Thread(0, "")
    )


def frame_from_dap(d: Mapping[str, Any]) -> StackFrame:
    line = _line0(d.get("line"))
    col = _line0(d.get("column"))
    mid = d.get("moduleId")
    return StackFrame(
        id=_int(d.get("id")),
        name=_str(d.get("name")),
        source=source_from_dap(d.get("source")),
        line=line if line is not None else -1,
        column=col if col is not None else 0,
        end_line=_line0(d.get("endLine")),
        end_column=_line0(d.get("endColumn")),
        presentation_hint=_str(d.get("presentationHint")) or "normal",
        module_id=mid if isinstance(mid, int | str) and not isinstance(mid, bool) else None,
    )


def stack_page_from_dap(body: Any, start: int) -> StackPage:
    body = body if isinstance(body, Mapping) else {}
    frames = tuple(
        frame_from_dap(f) for f in body.get("stackFrames") or [] if isinstance(f, Mapping)
    )
    return StackPage(frames, start, _opt_int(body.get("totalFrames")))


def scope_from_dap(d: Mapping[str, Any]) -> Scope:
    return Scope(
        name=_str(d.get("name")),
        variables_reference=_int(d.get("variablesReference")),
        expensive=bool(d.get("expensive", False)),
        presentation_hint=_str(d.get("presentationHint")),
        named_variables=_opt_int(d.get("namedVariables")),
        indexed_variables=_opt_int(d.get("indexedVariables")),
    )


def variable_from_dap(d: Mapping[str, Any]) -> Variable:
    hint = d.get("presentationHint")
    hint = hint if isinstance(hint, Mapping) else {}
    attrs = hint.get("attributes")
    ename = d.get("evaluateName")
    return Variable(
        name=_str(d.get("name")),
        value=_str(d.get("value")),
        type=_str(d.get("type")),
        variables_reference=_int(d.get("variablesReference")),
        named_variables=_opt_int(d.get("namedVariables")),
        indexed_variables=_opt_int(d.get("indexedVariables")),
        evaluate_name=ename if isinstance(ename, str) and ename else None,
        kind=_str(hint.get("kind")),
        attributes=tuple(a for a in attrs if isinstance(a, str)) if isinstance(attrs, list) else (),
        visibility=_str(hint.get("visibility")),
        lazy=bool(hint.get("lazy", False)),
    )


def evaluate_from_dap(body: Any) -> EvaluateResult:
    body = body if isinstance(body, Mapping) else {}
    return EvaluateResult(
        result=_str(body.get("result")),
        type=_str(body.get("type")),
        variables_reference=_int(body.get("variablesReference")),
        named_variables=_opt_int(body.get("namedVariables")),
        indexed_variables=_opt_int(body.get("indexedVariables")),
    )


def set_variable_from_dap(body: Any, name: str) -> Variable:
    body = body if isinstance(body, Mapping) else {}
    return Variable(
        name=name,
        value=_str(body.get("value")),
        type=_str(body.get("type")),
        variables_reference=_int(body.get("variablesReference")),
        named_variables=_opt_int(body.get("namedVariables")),
        indexed_variables=_opt_int(body.get("indexedVariables")),
    )


def exception_filter_from_dap(d: Mapping[str, Any]) -> ExceptionFilter:
    return ExceptionFilter(
        filter=_str(d.get("filter")),
        label=_str(d.get("label")) or _str(d.get("filter")),
        description=_str(d.get("description")),
        default=bool(d.get("default", False)),
        supports_condition=bool(d.get("supportsCondition", False)),
        condition_description=_str(d.get("conditionDescription")),
    )


def exception_filters_from_caps(caps: Mapping[str, Any]) -> tuple[ExceptionFilter, ...]:
    raw = caps.get("exceptionBreakpointFilters") or []
    return tuple(
        exception_filter_from_dap(f)
        for f in raw
        if isinstance(f, Mapping) and isinstance(f.get("filter"), str)
    )


def exception_info_from_dap(body: Any) -> ExceptionInfo:
    body = body if isinstance(body, Mapping) else {}
    details = body.get("details")
    details = details if isinstance(details, Mapping) else {}
    return ExceptionInfo(
        exception_id=_str(body.get("exceptionId")),
        description=_str(body.get("description")),
        break_mode=_str(body.get("breakMode")),
        type_name=_str(details.get("typeName")) or _str(details.get("fullTypeName")),
        message=_str(details.get("message")),
        stack_trace=_str(details.get("stackTrace")),
        evaluate_name=_str(details.get("evaluateName")),
    )


def completion_from_dap(d: Mapping[str, Any]) -> Completion:
    start = _opt_int(d.get("start"))  # UTF-16 units, 1-based (columnsStartAt1)
    if start is not None and start > 0:
        start -= 1
    return Completion(
        label=_str(d.get("label")),
        text=_str(d.get("text")),
        type=_str(d.get("type")),
        start=start,
        length=_int(d.get("length")),
    )
