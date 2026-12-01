"""Hover / documentation / signature help → plain text for Scintilla call tips.

:func:`to_plain_text` accepts what LSP puts in ``Hover.contents`` and documentation fields:
``MarkupContent`` (``plaintext`` kept as is, ``markdown`` converted), ``MarkedString`` (a
string is Markdown, ``{language, value}`` is a code block), a list of those (joined with a
blank line), or a whole ``Hover`` dict. Markdown conversion is deliberately simple:

* fenced code blocks (````` ``` ````` / ``~~~``) keep their content verbatim, without fences,
  and are never wrapped (long code lines are cut with ``…`` when ``max_width`` is given);
* headings, blockquote markers, emphasis (``**``, ``__``, ``*``, ``_`` — only at word
  boundaries, so ``snake_case`` survives), strike-through, inline code backticks, links
  ``[t](u)`` → ``t``, images → alt text, ``\\`` escapes and HTML entities (``&nbsp;`` → space)
  are removed / decoded; inline code content is left untouched; horizontal rules become blank
  lines; ``*`` / ``+`` bullets become ``-``;
* runs of blank lines collapse to one, leading / trailing blank lines are dropped;
* ``max_width`` wraps prose (keeping indentation), ``max_lines`` truncates with a ``…`` line.

:func:`signature_help_text` turns a ``SignatureHelp`` into a :class:`SignatureText`: the
active signature's label first (never wrapped, so the highlight stays valid), then the active
parameter's and the signature's documentation. The active parameter comes from the
signature's ``activeParameter`` if present, else the top-level one (missing → 0 when the
signature has parameters, explicit ``null`` → none, out of range → none). A parameter label
is either a substring of the signature label (searched after the opening parenthesis first)
or ``[start, end]`` offsets into the label — the LSP manager has already converted those
to **UTF-8 byte offsets** (docs/dev/lsp.md, the UI never sees encodings; ``utf16_to_index``
stays for raw server payloads). The highlight is returned both as ``str``
indexes and as UTF-8 byte offsets (``CallTipSetHighlight`` wants bytes).
"""

from __future__ import annotations

import html
import re
import textwrap
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

ELLIPSIS = "…"

_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_HR = re.compile(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$")
_SETEXT = re.compile(r"^\s{0,3}=+\s*$")
_HEADING = re.compile(r"^\s{0,3}#{1,6}(?:\s+|$)(.*?)(?:\s+#+)?\s*$")
_QUOTE = re.compile(r"^\s{0,3}(?:>\s?)+")
_BULLET = re.compile(r"^(\s*)[*+](\s+)")
_CODE_SPAN = re.compile(r"(`+)(.+?)\1")
_ESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])")
# Bracket text may not contain "[" and the URL / label part is length-bounded, so a line of
# unbalanced "[" / "](" cannot make these scans quadratic.
_IMAGE = re.compile(r"!\[([^\[\]]*)\]\([^)]{0,1000}\)")
_LINK = re.compile(r"\[([^\[\]]+)\]\([^)]{0,1000}\)")
_REF_LINK = re.compile(r"\[([^\[\]]+)\]\[[^\]]{0,1000}\]")
_AUTOLINK = re.compile(r"<((?:https?|mailto|file):[^>\s]+)>")
_BR = re.compile(r"<br\s*/?>", re.IGNORECASE)
_EMPHASIS = (
    re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*"),
    re.compile(r"(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)"),
    re.compile(r"(?<![\w*])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![\w*])"),
    re.compile(r"(?<!\w)_(?=[^\s_])(.+?)(?<=[^\s_])_(?!\w)"),
    re.compile(r"~~(?=\S)(.+?)(?<=\S)~~"),
)
_PRIVATE = 0xE000  # escaped ASCII punctuation is parked in the private-use area


def _inline(text: str) -> str:
    """Inline Markdown → text for one line outside code blocks."""
    out: list[str] = []
    pos = 0
    for m in _CODE_SPAN.finditer(text):
        out.append(_inline_prose(text[pos : m.start()]))
        out.append(m.group(2))
        pos = m.end()
    out.append(_inline_prose(text[pos:]))
    return "".join(out)


def _inline_prose(s: str) -> str:
    if not s:
        return s
    s = _ESCAPE.sub(lambda m: chr(_PRIVATE + ord(m.group(1))), s)
    s = _BR.sub(" ", s)
    s = _IMAGE.sub(r"\1", s)
    s = _LINK.sub(r"\1", s)
    s = _REF_LINK.sub(r"\1", s)
    s = _AUTOLINK.sub(r"\1", s)
    for rx in _EMPHASIS:
        s = rx.sub(r"\1", s)
    s = html.unescape(s).replace("\xa0", " ")
    return "".join(chr(ord(c) - _PRIVATE) if _PRIVATE <= ord(c) < _PRIVATE + 128 else c for c in s)


def _markdown_lines(md: str) -> list[tuple[str, bool]]:
    """``(line, is_code)`` pairs."""
    lines: list[tuple[str, bool]] = []
    fence: str | None = None
    for raw in md.splitlines():
        if fence is not None:
            m = _FENCE.match(raw)
            closing = m.group(1) if m else ""
            if closing[:1] == fence[0] and len(closing) >= len(fence) and raw.strip() == closing:
                fence = None
                continue
            lines.append((raw.rstrip(), True))
            continue
        m = _FENCE.match(raw)
        if m:
            fence = m.group(1)
            continue
        if _HR.match(raw):
            lines.append(("", False))
            continue
        if _SETEXT.match(raw):
            continue
        line = raw.rstrip()
        hm = _HEADING.match(line)
        if hm:
            line = hm.group(1)
        line = _QUOTE.sub("", line)
        line = _BULLET.sub(r"\1-\2", line)
        lines.append((_inline(line), False))
    return lines


def markdown_to_text(md: str) -> str:
    return _finish(_markdown_lines(md), None, None)


def _finish(lines: list[tuple[str, bool]], max_width: int | None, max_lines: int | None) -> str:
    out: list[str] = []
    for line, code in lines:
        if not line.strip():
            if out and out[-1] != "":
                out.append("")
            continue
        if max_width is None or len(line) <= max_width:
            out.append(line)
        elif code:
            out.append(line[: max(max_width - 1, 1)] + ELLIPSIS)
        else:
            indent = line[: len(line) - len(line.lstrip())]
            width = max(max_width, len(indent) + 8)
            out += textwrap.wrap(
                line.strip(),
                width,
                initial_indent=indent,
                subsequent_indent=indent,
                break_on_hyphens=False,
            ) or [line]
    while out and out[-1] == "":
        out.pop()
    if max_lines is not None and len(out) > max_lines:
        out = [*out[: max(max_lines - 1, 0)], ELLIPSIS]
    return "\n".join(out)


def _content_lines(content: Any) -> list[tuple[str, bool]]:
    if content is None:
        return []
    if isinstance(content, str):
        return _markdown_lines(content)
    if isinstance(content, Mapping):
        if "contents" in content:  # a whole Hover
            return _content_lines(content.get("contents"))
        value = str(content.get("value", ""))
        if "kind" in content:  # MarkupContent
            if content.get("kind") == "markdown":
                return _markdown_lines(value)
            return [(ln.rstrip(), False) for ln in value.splitlines()]
        return [(ln.rstrip(), True) for ln in value.splitlines()]  # {language, value}
    if isinstance(content, Sequence):
        lines: list[tuple[str, bool]] = []
        for part in content:
            sub = _content_lines(part)
            if sub:
                if lines:
                    lines.append(("", False))
                lines += sub
        return lines
    return []


def to_plain_text(
    content: Any, *, max_width: int | None = None, max_lines: int | None = None
) -> str:
    """``MarkupContent`` / ``MarkedString`` / ``MarkedString[]`` / ``Hover`` → plain text."""
    lines = _content_lines(content)
    while lines and not lines[0][0].strip():
        lines.pop(0)
    return _finish(lines, max_width, max_lines)


# -- signature help --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SignatureText:
    label: str  # the active signature's label (first line of ``text``)
    text: str  # label + documentation, ready for a call tip
    highlight: tuple[int, int] | None  # active parameter: UTF-8 byte offsets into ``text``
    highlight_chars: tuple[int, int] | None  # same as ``str`` indexes
    active_signature: int
    signature_count: int
    active_parameter: int | None


def utf16_to_index(s: str, units: int) -> int:
    """``str`` index of a UTF-16 code-unit offset into ``s`` (clamped; inside a surrogate
    pair → after the character)."""
    if units <= 0:
        return 0
    n = 0
    for i, c in enumerate(s):
        if n >= units:
            return i
        n += 2 if ord(c) > 0xFFFF else 1
    return len(s)


def utf8_to_index(s: str, nbytes: int) -> int:
    """``str`` index of a UTF-8 byte offset into ``s`` (clamped; inside a character →
    after it)."""
    if nbytes <= 0:
        return 0
    n = 0
    for i, c in enumerate(s):
        if n >= nbytes:
            return i
        n += len(c.encode("utf-8"))
    return len(s)


def _param_range(label: str, param_label: Any) -> tuple[int, int] | None:
    if isinstance(param_label, Sequence) and not isinstance(param_label, str):
        if len(param_label) != 2:
            return None
        a = utf8_to_index(label, int(param_label[0]))
        b = utf8_to_index(label, int(param_label[1]))
        return (a, b) if a <= b else (b, a)
    if not isinstance(param_label, str) or not param_label:
        return None
    paren = label.find("(")
    start = label.find(param_label, paren + 1 if paren >= 0 else 0)
    if start < 0:
        start = label.find(param_label)
    return None if start < 0 else (start, start + len(param_label))


def signature_help_text(
    help: Mapping[str, Any] | None,
    *,
    max_width: int | None = None,
    max_lines: int | None = None,
    documentation: bool = True,
) -> SignatureText | None:
    """``SignatureHelp`` → :class:`SignatureText` (None when there is no signature)."""
    if not help:
        return None
    sigs: Sequence[Mapping[str, Any]] = help.get("signatures") or ()
    if not sigs:
        return None
    idx = help.get("activeSignature")
    idx = idx if isinstance(idx, int) and 0 <= idx < len(sigs) else 0
    sig = sigs[idx]
    label = str(sig.get("label", ""))
    params: Sequence[Mapping[str, Any]] = sig.get("parameters") or ()
    if "activeParameter" in sig:
        ap = sig.get("activeParameter")
    elif "activeParameter" in help:
        ap = help.get("activeParameter")
    else:
        ap = 0
    active = ap if isinstance(ap, int) and 0 <= ap < len(params) else None
    chars = _param_range(label, params[active].get("label")) if active is not None else None
    parts = [label]
    if documentation:
        doc_lines: list[str] = []
        if active is not None:
            pdoc = to_plain_text(
                params[active].get("documentation"), max_width=max_width, max_lines=max_lines
            )
            if pdoc:
                doc_lines.append(pdoc)
        sdoc = to_plain_text(sig.get("documentation"), max_width=max_width, max_lines=max_lines)
        if sdoc:
            doc_lines.append(sdoc)
        if doc_lines:
            body = "\n\n".join(doc_lines)
            if max_lines is not None:
                body = _finish([(ln, True) for ln in body.split("\n")], None, max(max_lines, 1))
            parts.append(body)
    text = "\n".join(parts)
    hl = None
    if chars is not None:
        hl = (len(label[: chars[0]].encode("utf-8")), len(label[: chars[1]].encode("utf-8")))
    return SignatureText(label, text, hl, chars, idx, len(sigs), active)
