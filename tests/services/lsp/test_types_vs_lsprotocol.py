"""Our hand-written TypedDicts vs lsprotocol (dev-only reference generated from the spec).

The rule for the LSP client: shapes are copied from the spec, never guessed. For every
TypedDict in ``services/lsp/types.py`` with a same-named lsprotocol class:

* our keys ⊆ lsprotocol's (camelCase) field names;
* a key we declare required is required in lsprotocol, and every key lsprotocol requires is
  declared (and required) by us — so a payload we build is never missing a required field.

Plus round trips of real payloads through lsprotocol's cattrs converter.
"""

from __future__ import annotations

from typing import Any, is_typeddict

import pytest

attrs = pytest.importorskip("attrs")
lsp = pytest.importorskip("lsprotocol.types")
converters = pytest.importorskip("lsprotocol.converters")

from untitled3000.services.lsp import types as ours  # noqa: E402

# TypedDicts that intentionally have no lsprotocol class of the same name.
NO_COUNTERPART: set[str] = set()


def _camel(name: str) -> str:
    name = name.removesuffix("_")
    head, *rest = name.split("_")
    return head + "".join(p.title() for p in rest)


def _typeddicts() -> dict[str, Any]:
    return {
        name: obj
        for name, obj in vars(ours).items()
        if is_typeddict(obj) and obj.__module__ == ours.__name__
    }


def _fields(cls: type) -> dict[str, bool]:
    """camelCase field name → required?"""
    out: dict[str, bool] = {}
    for f in attrs.fields(cls):
        # "Special" properties are serialised even at their default: literal ``kind`` tags
        # (required) and nullable fields (``processId: integer | null``, default None),
        # which we declare NotRequired and always send explicitly.
        special = lsp.is_special_property(cls, f.name)
        required = f.default is attrs.NOTHING or (special and f.default is not None)
        out[_camel(f.name)] = required
    return out


def test_every_typeddict_has_a_counterpart() -> None:
    missing = sorted(n for n in _typeddicts() if not attrs.has(getattr(lsp, n, None) or object))
    assert set(missing) == NO_COUNTERPART


@pytest.mark.parametrize("name", sorted(_typeddicts()))
def test_shape_matches_lsprotocol(name: str) -> None:
    td = _typeddicts()[name]
    ref = getattr(lsp, name, None)
    if ref is None or not attrs.has(ref):
        pytest.skip("no lsprotocol counterpart")
    theirs = _fields(ref)
    keys = set(td.__required_keys__) | set(td.__optional_keys__)
    assert keys <= set(theirs), f"{name}: unknown keys {sorted(keys - set(theirs))}"
    wrongly_required = {k for k in td.__required_keys__ if not theirs[k]}
    assert not wrongly_required, f"{name}: optional in the spec: {sorted(wrongly_required)}"
    their_required = {k for k, req in theirs.items() if req}
    not_required = their_required - set(td.__required_keys__)
    assert not not_required, f"{name}: required in the spec: {sorted(not_required)}"


def test_constants_match_lsprotocol_enums() -> None:
    pairs = [
        (ours.DiagnosticSeverity, lsp.DiagnosticSeverity),
        (ours.DiagnosticTag, lsp.DiagnosticTag),
        (ours.CompletionItemKind, lsp.CompletionItemKind),
        (ours.CompletionItemTag, lsp.CompletionItemTag),
        (ours.CompletionTriggerKind, lsp.CompletionTriggerKind),
        (ours.SignatureHelpTriggerKind, lsp.SignatureHelpTriggerKind),
        (ours.InsertTextFormat, lsp.InsertTextFormat),
        (ours.InsertTextMode, lsp.InsertTextMode),
        (ours.SymbolKind, lsp.SymbolKind),
        (ours.SymbolTag, lsp.SymbolTag),
        (ours.FileChangeType, lsp.FileChangeType),
        (ours.WatchKind, lsp.WatchKind),
        (ours.MessageType, lsp.MessageType),
        (ours.MarkupKind, lsp.MarkupKind),
        (ours.CodeActionTriggerKind, lsp.CodeActionTriggerKind),
        (ours.PrepareSupportDefaultBehavior, lsp.PrepareSupportDefaultBehavior),
    ]
    for mine, theirs in pairs:
        values = {k: v for k, v in vars(mine).items() if not k.startswith("_")}
        by_name = {m.name.lower(): m.value for m in theirs}  # lsprotocol: AsIs for asIs
        for k, v in values.items():
            assert by_name[k.lower()] == v, f"{mine.__name__}.{k}"
    errors = {m.name: m.value for m in [*lsp.ErrorCodes, *lsp.LSPErrorCodes]}
    for k, v in vars(ours.LSPErrorCodes).items():
        if not k.startswith("_"):
            assert errors[k] == v, k
    sync = {k: v for k, v in vars(ours.TextDocumentSyncKind).items() if not k.startswith("_")}
    assert sync == {m.name: m.value for m in lsp.TextDocumentSyncKind}
    kinds = {v for k, v in vars(ours.CodeActionKind).items() if not k.startswith("_")}
    assert kinds <= {m.value for m in lsp.CodeActionKind}


def _round_trip(cls: type, payload: dict[str, Any]) -> None:
    conv = converters.get_converter()
    obj = conv.structure(payload, cls)
    assert conv.unstructure(obj, unstructure_as=cls) == payload


def test_round_trip_diagnostics() -> None:
    payload: ours.PublishDiagnosticsParams = {
        "uri": "file:///c%3A/p/a.py",
        "version": 3,
        "diagnostics": [
            {
                "range": {"start": {"line": 0, "character": 4}, "end": {"line": 0, "character": 9}},
                "severity": ours.DiagnosticSeverity.Error,
                "code": "reportUndefinedVariable",
                "codeDescription": {"href": "https://example.com/rule"},
                "source": "basedpyright",
                "message": '"x" is not defined',
                "tags": [ours.DiagnosticTag.Unnecessary],
                "relatedInformation": [
                    {
                        "location": {
                            "uri": "file:///c%3A/p/b.py",
                            "range": {
                                "start": {"line": 1, "character": 0},
                                "end": {"line": 1, "character": 1},
                            },
                        },
                        "message": "here",
                    }
                ],
            }
        ],
    }
    _round_trip(lsp.PublishDiagnosticsParams, dict(payload))


def test_round_trip_completion_list() -> None:
    rng: ours.Range = {"start": {"line": 2, "character": 0}, "end": {"line": 2, "character": 3}}
    payload: ours.CompletionList = {
        "isIncomplete": False,
        "items": [
            {
                "label": "print",
                "labelDetails": {"detail": "(*values)", "description": "builtins"},
                "kind": ours.CompletionItemKind.Function,
                "detail": "def print(...)",
                "documentation": {"kind": "markdown", "value": "Prints."},
                "sortText": "09",
                "insertTextFormat": ours.InsertTextFormat.Snippet,
                "textEdit": {"range": rng, "newText": "print($1)"},
                "additionalTextEdits": [{"range": rng, "newText": ""}],
                "data": {"opaque": [1, 2]},
            }
        ],
    }
    _round_trip(lsp.CompletionList, dict(payload))


def test_round_trip_workspace_edit() -> None:
    rng: ours.Range = {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 1}}
    payload: ours.WorkspaceEdit = {
        "documentChanges": [
            {
                "textDocument": {"uri": "file:///a.py", "version": 2},
                "edits": [{"range": rng, "newText": "y"}],
            },
            {"kind": "create", "uri": "file:///b.py", "options": {"overwrite": True}},
            {"kind": "rename", "oldUri": "file:///b.py", "newUri": "file:///c.py"},
            {"kind": "delete", "uri": "file:///c.py"},
        ]
    }
    _round_trip(lsp.WorkspaceEdit, dict(payload))


def test_round_trip_did_change() -> None:
    payload: ours.DidChangeTextDocumentParams = {
        "textDocument": {"uri": "file:///a.py", "version": 7},
        "contentChanges": [
            {
                "range": {"start": {"line": 0, "character": 1}, "end": {"line": 0, "character": 2}},
                "text": "ż",
            },
            {"text": "whole\n"},
        ],
    }
    _round_trip(lsp.DidChangeTextDocumentParams, dict(payload))


def test_round_trip_client_capabilities() -> None:
    """The capabilities we announce are valid spec shapes (catches typos in nested keys)."""
    from untitled3000.services.lsp.capabilities import client_capabilities

    caps = client_capabilities()
    conv = converters.get_converter()
    obj = conv.structure(caps, lsp.ClientCapabilities)
    assert conv.unstructure(obj, unstructure_as=lsp.ClientCapabilities) == caps


def test_round_trip_initialize_params(tmp_path: Any) -> None:
    from untitled3000.services.lsp.capabilities import initialize_params

    params = initialize_params(tmp_path, initialization_options={"a": 1})
    conv = converters.get_converter()
    obj = conv.structure(params, lsp.InitializeParams)
    back = conv.unstructure(obj, unstructure_as=lsp.InitializeParams)
    # lsprotocol always emits nullable fields; we leave out the deprecated rootPath.
    assert back.pop("rootPath") is None
    assert back == params


def test_lsprotocol_is_not_imported_at_runtime() -> None:
    """lsprotocol is dev-only: no runtime module may import it."""
    import ast
    import pathlib

    import untitled3000

    root = pathlib.Path(untitled3000.__file__).parent
    offenders = []
    for p in root.rglob("*.py"):
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else []
            )
            if any(n.split(".")[0] in ("lsprotocol", "cattrs", "attrs") for n in names):
                offenders.append(str(p.relative_to(root)))
    assert offenders == []
