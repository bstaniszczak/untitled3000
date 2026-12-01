"""Position conversion of LSP shapes between the UI (UTF-8 bytes) and a server's encoding.

Each function takes a :class:`PositionMapper` and returns a *new* structure (shallow copies
along the converted path; inputs are never mutated, so the manager can keep the server's
originals for ``completionItem/resolve`` / ``codeAction/resolve``). Opaque fields (``data``,
``command.arguments``) are never touched.

The manager runs every conversion twice when the server does not speak UTF-8: first with a
:class:`UriCollector` to learn which files are needed (files that are not open are then read
in the executor), then with the real mapper.

Normalisations happen here too, so the UI sees one shape per request:

* definition-like results → ``list[Location]`` (``LocationLink`` → ``targetSelectionRange``);
* completion → ``CompletionList`` with ``itemDefaults`` folded into the items and any
  ``InsertReplaceEdit`` turned into a ``TextEdit`` (insert range);
* ``ParameterInformation.label`` offsets → UTF-8 byte offsets into the signature label
  (what Scintilla's call tip highlighting takes).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from untitled3000.core import positions as P
from untitled3000.core.positions import Encoding
from untitled3000.services.lsp import types as T

type LineSource = Callable[[str, int], str | None]  # (uri, line) → line text or None

_UNSEEN: Any = object()


class PositionMapper:
    """Converts ``Position``\\ s of one server: ``to_utf8`` (results) or from UTF-8 (params)."""

    def __init__(
        self,
        encoding: Encoding,
        *,
        to_utf8: bool,
        lines: LineSource,
        uris: Callable[[str], str] | None = None,
    ) -> None:
        """``uris`` (results only) rewrites URIs to one spelling: servers answer with their
        own (basedpyright: ``file:///c%3A/…``); the UI gets the URI it opened the document
        with."""
        self.encoding: Encoding = encoding
        self.to_utf8 = to_utf8
        self._lines = lines
        self._uris = uris
        # (uri, line) → None (missing / ASCII: nothing to convert), the line text (used
        # once so far) or its LineColumns (used again: many positions on one long line)
        self._cols: dict[tuple[str, int], str | P.LineColumns | None] = {}

    def uri(self, uri: str) -> str:
        return self._uris(uri) if self._uris is not None else uri

    @property
    def identity(self) -> bool:
        return self.encoding == "utf-8"

    def pos(self, uri: str, p: T.Position) -> T.Position:
        if self.identity:
            return p
        key = (uri, p["line"])
        src, dst = (self.encoding, "utf-8") if self.to_utf8 else ("utf-8", self.encoding)
        seen = self._cols.get(key, _UNSEEN)
        if seen is _UNSEEN:
            line = self._lines(uri, p["line"])
            if line is None or line.isascii():
                self._cols[key] = None
                return p
            self._cols[key] = line  # first position on it: convert directly
            return {"line": p["line"], "character": P.convert(line, p["character"], src, dst)}
        if seen is None:
            return p
        if isinstance(seen, str):
            if len(seen) < 256:  # a short line: converting directly is as cheap
                return {"line": p["line"], "character": P.convert(seen, p["character"], src, dst)}
            seen = self._cols[key] = P.LineColumns(seen)
        assert isinstance(seen, P.LineColumns)
        return {"line": p["line"], "character": seen.convert(p["character"], src, dst)}

    def offset_in(self, text: str, units: int) -> int:
        """A string offset into ``text`` (e.g. a signature label) → UTF-8 bytes / back."""
        if text.isascii():
            return max(0, min(units, len(text)))
        if self.to_utf8:
            return P.to_utf8(text, units, self.encoding)
        return P.from_utf8(text, units, self.encoding)


class UriCollector(PositionMapper):
    """Dry run: records the URIs whose lines a conversion would need."""

    def __init__(self, encoding: Encoding, *, to_utf8: bool = True) -> None:
        super().__init__(encoding, to_utf8=to_utf8, lines=lambda _u, _n: None)
        self.uris: set[str] = set()

    def pos(self, uri: str, p: T.Position) -> T.Position:
        self.uris.add(uri)
        return p


# -- basic shapes ----------------------------------------------------------------------------
def range_(m: PositionMapper, uri: str, r: T.Range) -> T.Range:
    if m.identity:
        return r
    return {"start": m.pos(uri, r["start"]), "end": m.pos(uri, r["end"])}


def location(m: PositionMapper, loc: T.Location) -> T.Location:
    return {**loc, "uri": m.uri(loc["uri"]), "range": range_(m, loc["uri"], loc["range"])}


def location_link(m: PositionMapper, link: T.LocationLink) -> T.Location:
    uri = link["targetUri"]
    return {"uri": m.uri(uri), "range": range_(m, uri, link["targetSelectionRange"])}


def locations(m: PositionMapper, result: Any) -> list[T.Location]:
    """``Location | Location[] | LocationLink[] | null`` → ``list[Location]``."""
    if result is None:
        return []
    items = result if isinstance(result, list) else [result]
    out: list[T.Location] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        if "targetUri" in it:
            out.append(location_link(m, cast(T.LocationLink, it)))
        elif "uri" in it and "range" in it:
            out.append(location(m, cast(T.Location, it)))
    return out


def text_edit(m: PositionMapper, uri: str, e: T.TextEdit) -> T.TextEdit:
    return {**e, "range": range_(m, uri, e["range"])}


def text_edits(m: PositionMapper, uri: str, result: Any) -> list[T.TextEdit]:
    if not isinstance(result, list):
        return []
    return [text_edit(m, uri, e) for e in cast(list[T.TextEdit], result)]


# -- diagnostics -----------------------------------------------------------------------------
def diagnostic(m: PositionMapper, uri: str, d: T.Diagnostic) -> T.Diagnostic:
    out: T.Diagnostic = {**d, "range": range_(m, uri, d["range"])}
    related = d.get("relatedInformation")
    if related:
        out["relatedInformation"] = [
            {**ri, "location": location(m, ri["location"])} for ri in related
        ]
    return out


def diagnostics(m: PositionMapper, uri: str, ds: list[T.Diagnostic]) -> list[T.Diagnostic]:
    return [diagnostic(m, uri, d) for d in ds]


# -- workspace edits -------------------------------------------------------------------------
def workspace_edit(m: PositionMapper, edit: T.WorkspaceEdit) -> T.WorkspaceEdit:
    out: T.WorkspaceEdit = {**edit}
    changes = edit.get("changes")
    if changes:
        out["changes"] = {
            m.uri(uri): [text_edit(m, uri, e) for e in es] for uri, es in changes.items()
        }
    doc_changes = edit.get("documentChanges")
    if doc_changes:
        new: list[T.DocumentChange] = []
        for ch in doc_changes:
            if "textDocument" in ch:
                tde = cast(T.TextDocumentEdit, ch)
                uri = tde["textDocument"]["uri"]
                edits = [{**e, "range": range_(m, uri, e["range"])} for e in tde["edits"]]
                ident = {**tde["textDocument"], "uri": m.uri(uri)}
                new.append(cast(T.TextDocumentEdit, {"textDocument": ident, "edits": edits}))
            elif ch.get("kind") == "rename":
                rf = cast(T.RenameFile, ch)
                new.append({**rf, "oldUri": m.uri(rf["oldUri"]), "newUri": m.uri(rf["newUri"])})
            else:
                fo = cast(T.CreateFile | T.DeleteFile, ch)
                new.append(cast(T.DocumentChange, {**fo, "uri": m.uri(fo["uri"])}))
        out["documentChanges"] = new
    return out


# -- completion ------------------------------------------------------------------------------
def _apply_item_defaults(
    item: T.CompletionItem, defaults: T.CompletionItemDefaults
) -> T.CompletionItem:
    out: T.CompletionItem = {**item}
    if "commitCharacters" in defaults and "commitCharacters" not in item:
        out["commitCharacters"] = defaults["commitCharacters"]
    if "insertTextFormat" in defaults and "insertTextFormat" not in item:
        out["insertTextFormat"] = defaults["insertTextFormat"]
    if "insertTextMode" in defaults and "insertTextMode" not in item:
        out["insertTextMode"] = defaults["insertTextMode"]
    if "data" in defaults and "data" not in item:
        out["data"] = defaults["data"]
    edit_range = defaults.get("editRange")
    if edit_range is not None and "textEdit" not in item:
        new_text = item.get("textEditText", item.get("insertText", item["label"]))
        if "insert" in edit_range:
            ir = cast(T.EditRangeWithInsertReplace, edit_range)
            out["textEdit"] = {
                "newText": new_text,
                "insert": ir["insert"],
                "replace": ir["replace"],
            }
        else:
            out["textEdit"] = {"range": cast(T.Range, edit_range), "newText": new_text}
    return out


def completion_item(m: PositionMapper, uri: str, item: T.CompletionItem) -> T.CompletionItem:
    out: T.CompletionItem = {**item}
    te = item.get("textEdit")
    if te is not None:
        if "insert" in te:
            ire = cast(T.InsertReplaceEdit, te)
            out["textEdit"] = {"range": range_(m, uri, ire["insert"]), "newText": ire["newText"]}
        else:
            out["textEdit"] = text_edit(m, uri, cast(T.TextEdit, te))
    extra = item.get("additionalTextEdits")
    if extra:
        out["additionalTextEdits"] = [text_edit(m, uri, e) for e in extra]
    return out


def normalize_completion(result: Any) -> T.CompletionList | None:
    """``CompletionItem[] | CompletionList | null`` → ``CompletionList`` with defaults folded
    in (positions untouched)."""
    if result is None:
        return None
    if isinstance(result, list):
        return {"isIncomplete": False, "items": cast(list[T.CompletionItem], result)}
    if not isinstance(result, dict):
        return None
    lst = cast(T.CompletionList, result)
    items = lst.get("items") or []
    defaults = lst.get("itemDefaults")
    if defaults:
        items = [_apply_item_defaults(it, defaults) for it in items]
    return {"isIncomplete": bool(lst.get("isIncomplete", False)), "items": items}


def completion_list(m: PositionMapper, uri: str, lst: T.CompletionList) -> T.CompletionList:
    return {**lst, "items": [completion_item(m, uri, it) for it in lst["items"]]}


# -- hover / signature -----------------------------------------------------------------------
def hover(m: PositionMapper, uri: str, h: T.Hover) -> T.Hover:
    r = h.get("range")
    if r is None:
        return h
    return {**h, "range": range_(m, uri, r)}


def signature_help(m: PositionMapper, sh: T.SignatureHelp) -> T.SignatureHelp:
    if m.identity:
        return sh
    sigs: list[T.SignatureInformation] = []
    for sig in sh.get("signatures") or []:
        params = sig.get("parameters")
        if not params:
            sigs.append(sig)
            continue
        label = sig["label"]
        new_params: list[T.ParameterInformation] = []
        for p in params:
            lab = p["label"]
            if isinstance(lab, list) and len(lab) == 2:
                new_params.append(
                    {**p, "label": [m.offset_in(label, lab[0]), m.offset_in(label, lab[1])]}
                )
            else:
                new_params.append(p)
        sigs.append({**sig, "parameters": new_params})
    return {**sh, "signatures": sigs}


# -- symbols ---------------------------------------------------------------------------------
def document_symbol(m: PositionMapper, uri: str, s: T.DocumentSymbol) -> T.DocumentSymbol:
    out: T.DocumentSymbol = {
        **s,
        "range": range_(m, uri, s["range"]),
        "selectionRange": range_(m, uri, s["selectionRange"]),
    }
    children = s.get("children")
    if children:
        out["children"] = [document_symbol(m, uri, c) for c in children]
    return out


def document_symbols(
    m: PositionMapper, uri: str, result: Any
) -> list[T.DocumentSymbol] | list[T.SymbolInformation]:
    if not isinstance(result, list) or not result:
        return []
    if "location" in result[0]:
        return [
            {**s, "location": location(m, s["location"])}
            for s in cast(list[T.SymbolInformation], result)
        ]
    return [document_symbol(m, uri, s) for s in cast(list[T.DocumentSymbol], result)]


def workspace_symbols(
    m: PositionMapper, result: Any
) -> list[T.SymbolInformation | T.WorkspaceSymbol]:
    if not isinstance(result, list):
        return []
    out: list[T.SymbolInformation | T.WorkspaceSymbol] = []
    for s in cast(list[T.SymbolInformation | T.WorkspaceSymbol], result):
        loc = s.get("location")
        if isinstance(loc, dict) and "range" in loc:
            out.append(
                cast(T.SymbolInformation, {**s, "location": location(m, cast(T.Location, loc))})
            )
        elif isinstance(loc, dict) and "uri" in loc:
            out.append(cast(T.WorkspaceSymbol, {**s, "location": {"uri": m.uri(loc["uri"])}}))
        else:
            out.append(s)
    return out


# -- code actions / rename -------------------------------------------------------------------
def is_command(x: Any) -> bool:
    """``Command`` vs ``CodeAction`` in a ``textDocument/codeAction`` result."""
    return isinstance(x, dict) and isinstance(x.get("command"), str)


def code_action(m: PositionMapper, uri: str, a: T.CodeAction) -> T.CodeAction:
    out: T.CodeAction = {**a}
    ds = a.get("diagnostics")
    if ds:
        out["diagnostics"] = diagnostics(m, uri, ds)
    edit = a.get("edit")
    if edit:
        out["edit"] = workspace_edit(m, edit)
    return out


def prepare_rename(m: PositionMapper, uri: str, result: Any) -> T.PrepareRenameResult | None:
    if not isinstance(result, dict):
        return None
    if "start" in result:
        return range_(m, uri, cast(T.Range, result))
    if "range" in result:
        ph = cast(T.PrepareRenamePlaceholder, result)
        return {**ph, "range": range_(m, uri, ph["range"])}
    return cast(T.PrepareRenameDefaultBehavior, result)
