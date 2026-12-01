"""Markdown → HTML body fragment for the preview (markdown-it-py, GFM-like).

Every rendered block carries ``data-line`` / ``data-line-end`` (0-based source lines, end
exclusive, from markdown-it's ``token.map``) so ``preview.js`` can map scroll positions both
ways. Headings get GitHub-style ids. Fenced code is highlighted with Pygments; ``mermaid``
fences become ``<pre class="mermaid">`` for the lazily loaded Mermaid renderer.

Raw HTML is allowed (local, trusted content: ``<kbd>``, ``<details>``, ``<br>`` …) but the
GFM "disallowed raw HTML" tags plus a few document-level tags are neutralised (``<`` →
``&lt;``) and remote ``src``/``srcset`` attributes are renamed so nothing loads from the
network. The shell's CSP (no inline scripts, no remote anything) is the second line.

``RenderOptions(untrusted=True)`` is for text written by someone else (a pull request
description): no raw HTML, links only to ``http`` / ``https`` / ``mailto``
(``core.external_urls``; anything else stays plain text) and images are never loaded (their
alt text and a link instead).
"""

from __future__ import annotations

import html as html_lib
import re
import threading
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote

from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml
from markdown_it.rules_core import StateCore
from markdown_it.token import Token
from mdit_py_plugins.footnote import footnote_plugin
from mdit_py_plugins.front_matter import front_matter_plugin

from untitled3000.core.external_urls import is_external_url
from untitled3000.core.markdown.highlight import fence_language, highlight_code

MERMAID_LANG = "mermaid"


@dataclass(frozen=True, slots=True)
class RenderOptions:
    html: bool = True
    """Allow raw HTML (filtered, see module docstring); ``False`` escapes it."""
    linkify: bool = True
    """Turn bare URLs (``https://…``, ``www.…``) into links."""
    breaks: bool = False
    """Single newlines become ``<br>`` (GitHub comments style); off = CommonMark."""
    typographer: bool = False
    """Smart quotes and dashes."""
    highlight: bool = True
    """Highlight fenced code with Pygments."""
    highlight_max_chars: int = 200_000
    """Larger code blocks are shown plain (keeps huge generated files fast)."""
    front_matter: Literal["table", "hide"] = "table"
    """YAML front matter: a small muted table (``key: value`` pairs, else raw) or hidden."""
    task_toggle: bool = False
    """Task-list checkboxes are clickable (``preview.js`` posts ``toggle_task``); else disabled."""
    untrusted: bool = False
    """Someone else's text (a pull request description): raw HTML escaped whatever ``html``
    says, links only ``http`` / ``https`` / ``mailto`` (others stay text), no image loads."""


@dataclass(frozen=True, slots=True)
class Heading:
    level: int
    text: str
    slug: str
    """The ``id`` of the ``<hN>`` element (GitHub style, unique within the document)."""
    line: int
    """0-based source line of the heading."""


@dataclass(frozen=True, slots=True)
class Rendered:
    html: str
    """Body fragment for ``U3K.setDocument``."""
    headings: tuple[Heading, ...] = ()
    has_mermaid: bool = False
    line_count: int = 1
    title: str = ""
    """Front matter ``title`` or the first ``# h1`` (plain text); may be empty."""
    base_url: str = ""
    """``file:///…/`` URL of ``base_dir`` (trailing slash) or ``""``."""
    front_matter: dict[str, str] = field(default_factory=dict)
    """Simple ``key: value`` front matter pairs (empty if none or not simple)."""

    def payload(self, *, key: str | None = None) -> dict[str, Any]:
        """The argument object for ``U3K.setDocument`` (JSON-serialisable)."""
        return {
            "html": self.html,
            "baseUrl": self.base_url,
            "lineCount": self.line_count,
            "hasMermaid": self.has_mermaid,
            "title": self.title,
            "key": key if key is not None else self.base_url,
        }


# --------------------------------------------------------------------------- slugs


def slugify(text: str) -> str:
    """GitHub heading id: lower case, letters/marks/digits/``_``/``-`` kept, spaces → ``-``.

    ``Zażółć gęślą jaźń!`` → ``zażółć-gęślą-jaźń``; ``A & B`` → ``a--b`` (like GitHub).
    """
    out: list[str] = []
    for ch in text.strip().lower():
        if ch == " ":
            out.append("-")
        elif ch in "-_" or unicodedata.category(ch)[0] in "LMN":
            out.append(ch)
    return "".join(out)


def unique_slug(base: str, used: set[str], counters: dict[str, int] | None = None) -> str:
    """``base``, then ``base-1``, ``base-2`` … (GitHub's duplicate scheme).

    ``counters`` remembers the last suffix handed out per base, so a document full of
    identical headings costs O(1) per heading instead of O(n).
    """
    slug = base
    n = counters.get(base, 0) if counters is not None else 0
    if n:
        slug = f"{base}-{n}"
    while slug in used:
        n += 1
        slug = f"{base}-{n}"
    if counters is not None:
        counters[base] = n
    used.add(slug)
    return slug


# --------------------------------------------------------------------------- raw HTML

# GFM "disallowed raw HTML" + document-level tags that would break the shell.
_BLOCKED_TAGS = (
    "title|textarea|style|xmp|iframe|noembed|noframes|script|plaintext"
    "|base|meta|link|object|embed|frame|frameset|applet|form"
)
_BLOCKED_TAG_RE = re.compile(rf"<(?=/?(?:{_BLOCKED_TAGS})(?![\w-]))", re.IGNORECASE)
# a start tag; quoted values may contain ``>`` (``<img title=">" onerror=…>``)
_TAG_RE = re.compile(r"""<[A-Za-z](?:[^<>"']|"[^"]*"|'[^']*')*>""")
_TAG_NAME_RE = re.compile(r"<([A-Za-z][\w:-]*)")
# one attribute, as the HTML tokenizer splits them: ``/`` separates too (``<img/src=…>``)
_ATTR_RE = re.compile(r"""([\s/]+)([^\s"'<>/=]+)(?:(\s*=\s*)("[^"]*"|'[^']*'|[^\s"'>]+))?""")
# attributes that load something; ``href`` / ``xlink:href`` load on SVG ``image`` / ``use``…
# and only navigate on ``a`` / ``area`` (a click goes to the host, which checks it)
_RESOURCE_ATTRS = frozenset(
    {
        "src",
        "poster",
        "background",
        "data",
        "lowsrc",
        "dynsrc",
        "action",
        "formaction",
        "ping",
        "codebase",
        "archive",
        "longdesc",
        "manifest",
        "icon",
        "href",
        "xlink:href",
    }
)
_SRCSET_ATTRS = frozenset({"srcset", "imagesrcset"})
_LINK_TAGS = frozenset({"a", "area"})
_CSS_URL_RE = re.compile(r"url\s*\(|image-set\s*\(|@import|\\", re.IGNORECASE)
_IN_PAGE_URL_RE = re.compile(r"^\s*url\s*\(\s*['\"]?#", re.IGNORECASE)


def _attr_value(raw: str | None) -> str:
    if raw is None:
        return ""
    if raw[:1] in ("'", '"'):
        raw = raw[1:-1]
    return html_lib.unescape(raw)


def _srcset_remote(value: str) -> bool:
    for part in re.split(r",(?=\s|$)", value):
        words = part.split()
        if words and _is_remote(words[0]):
            return True
    return False


def _blocked_attr(tag: str, name: str, value: str) -> bool:
    """Would attribute ``name="value"`` (decoded) of a raw HTML ``tag`` run or load
    something from outside the document? (``preview.js`` checks the parsed DOM again.)"""
    if name.startswith("on"):
        return True
    if name in _SRCSET_ATTRS:
        return _srcset_remote(value)
    if name in _RESOURCE_ATTRS:
        if name in ("href", "xlink:href") and tag in _LINK_TAGS:
            return False  # a link: loads nothing, a click goes to the host
        return _is_remote(value)
    if name == "style":
        return _CSS_URL_RE.search(value) is not None
    # SVG presentation attributes (fill, filter, mask…) may name another document
    return "url(" in value.replace(" ", "").lower() and not _IN_PAGE_URL_RE.match(value)


def _filter_tag(m: re.Match[str]) -> str:
    text = m.group(0)
    name_m = _TAG_NAME_RE.match(text)
    tag = name_m.group(1).lower() if name_m else ""
    head = name_m.end() if name_m else 1

    def attr(a: re.Match[str]) -> str:
        name = a.group(2)
        if not _blocked_attr(tag, name.lower(), _attr_value(a.group(4))):
            return a.group(0)
        sep = a.group(1) if a.group(1).strip(" \t\r\n\f") == "" else " "
        return f"{sep}data-u3k-blocked-{name.replace(':', '-')}{a.group(3) or ''}{a.group(4) or ''}"

    return text[:head] + _ATTR_RE.sub(attr, text[head:])


def filter_raw_html(html: str) -> str:
    """Neutralise blocked tags (``<`` → ``&lt;``) and, inside tags, rename event handlers
    (``onclick=``), remote resource attributes (``src="https://…"``, ``//host``,
    ``\\\\host``, ``file://host``, entity-encoded too) and ``style`` with ``url(…)`` to
    ``data-u3k-blocked-…`` so nothing runs or loads (the CSP would block most, noisily;
    ``preview.js`` applies the same policy to the parsed DOM)."""
    html = _BLOCKED_TAG_RE.sub("&lt;", html)
    return _TAG_RE.sub(_filter_tag, html)


# --------------------------------------------------------------------------- URLs

_SCHEME_RE = re.compile(r"^([a-z][a-z0-9+.-]*):", re.IGNORECASE)
_DRIVE_RE = re.compile(r"^[a-z]:(?:[\\/]|%5c)", re.IGNORECASE)
_BAD_PROTO_RE = re.compile(r"^(?:vbscript|javascript):", re.IGNORECASE)
_GOOD_DATA_RE = re.compile(r"^data:image/(?:gif|png|jpeg|webp|svg\+xml);", re.IGNORECASE)


def _validate_link(url: str) -> bool:
    """markdown-it's validator, but ``file:`` links are fine (local documentation)."""
    if _BAD_PROTO_RE.match(url):
        return False
    return not (url.lower().startswith("data:") and not _GOOD_DATA_RE.match(url))


def _validate_untrusted_link(url: str) -> bool:
    """Links (and images) in someone else's text: the web and e-mail only — never a local
    file, a network share, an editor action (``u3k:``) or another scheme."""
    return is_external_url(url)


def _is_remote(src: str) -> bool:
    """Would ``src`` load from another machine? Web URLs, protocol-relative ``//host``, UNC
    ``\\\\host`` (also percent-encoded, mixed slashes) and ``file://host/…``; local
    paths, drive paths, host-less ``file:`` and ``data:`` are fine. On Windows a network
    file is an SMB connection that hands over the user's credentials."""
    s = unquote(src.strip()).replace("\\", "/")
    if s.startswith("//"):
        return True
    m = _SCHEME_RE.match(s)
    if m is None or _DRIVE_RE.match(s):
        return False
    scheme = m.group(1).lower()
    if scheme == "file":
        rest = s[len("file:") :]
        if not rest.startswith("//"):
            return False  # file:/C:/x, file:x
        host = rest[2:].split("/", 1)[0]
        return host.lower() not in ("", "localhost")
    return scheme != "data"


def _drive_to_file_url(src: str) -> str:
    if _DRIVE_RE.match(src):
        return "file:///" + src.replace("%5C", "/").replace("%5c", "/").replace("\\", "/")
    return src


# --------------------------------------------------------------------------- front matter

_FM_PAIR_RE = re.compile(r"^([A-Za-z0-9_][\w .-]*):(.*)$")  # key/value stripped by the caller


def parse_front_matter(text: str) -> dict[str, str] | None:
    """Flat ``key: value`` YAML → dict; ``None`` if anything is nested/complex."""
    pairs: dict[str, str] = {}
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw[0] in " \t-":
            return None
        m = _FM_PAIR_RE.match(raw)
        if m is None:
            return None
        value = m.group(2).strip()
        if value in ("|", ">", "|-", ">-"):
            return None
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        pairs[m.group(1).rstrip()] = value
    return pairs


# --------------------------------------------------------------------------- render rules


def _line_attrs(token: Token) -> str:
    line = token.attrGet("data-line")
    if line is None:
        return ""
    return f' data-line="{line}" data-line-end="{token.attrGet("data-line-end")}"'


def _inline_text(children: Sequence[Token] | None) -> str:
    parts: list[str] = []
    for child in children or ():
        if child.type in ("text", "code_inline"):
            parts.append(child.content)
        elif child.type in ("softbreak", "hardbreak"):
            parts.append(" ")
        elif child.type == "image":
            parts.append(_inline_text(child.children))
    return "".join(parts)


# Raw HTML is emitted verbatim (no wrapper: <details> may open and close in separate
# blocks); thead/tbody would only duplicate their first row's line.
_NO_LINE_ATTRS = frozenset({"inline", "html_block", "thead_open", "tbody_open"})


def _core_rule(state: StateCore) -> None:
    """Source lines on blocks, heading ids + anchors, headings/title collection."""
    tokens = state.tokens
    env = state.env
    used = {str(t.attrGet("id")) for t in tokens if t.type == "heading_open" and t.attrGet("id")}
    headings: list[Heading] = env.setdefault("u3k_headings", [])
    slug_counters: dict[str, int] = {}
    footnote_depth = 0
    for i, token in enumerate(tokens):
        if token.type == "footnote_block_open":
            footnote_depth += 1
        elif token.type == "footnote_block_close":
            footnote_depth -= 1
        if (
            token.map is not None
            and footnote_depth == 0
            and token.nesting >= 0
            and token.type not in _NO_LINE_ATTRS
        ):
            token.attrSet("data-line", str(token.map[0]))
            token.attrSet("data-line-end", str(token.map[1]))
        if token.type != "heading_open" or i + 1 >= len(tokens):
            continue
        inline = tokens[i + 1]
        text = _inline_text(inline.children).strip()
        slug = token.attrGet("id")
        if not slug:
            slug = unique_slug(slugify(text), used, slug_counters)
            token.attrSet("id", slug)
        slug = str(slug)
        anchor = Token("link_open", "a", 1)
        anchor.attrSet("class", "header-anchor")
        anchor.attrSet("href", f"#{slug}")
        anchor.attrSet("aria-hidden", "true")
        anchor.attrSet("tabindex", "-1")
        inline.children = [anchor, Token("link_close", "a", -1), *(inline.children or [])]
        line = token.map[0] if token.map else 0
        headings.append(Heading(int(token.tag[1]), text, slug, line))


def _render_fence(self: Any, tokens: Sequence[Token], idx: int, options: Any, env: Any) -> str:
    token = tokens[idx]
    lang = fence_language(token.info) if token.type == "fence" else ""
    attrs = _line_attrs(token)
    code = token.content
    if lang == MERMAID_LANG:
        env["u3k_mermaid"] = True
        return f'<pre class="mermaid"{attrs}>{escapeHtml(code)}</pre>\n'
    body: str | None = None
    opts: RenderOptions = env["u3k_options"]
    if opts.highlight and lang and len(code) <= opts.highlight_max_chars:
        body = highlight_code(code, lang)
    if body is None:
        body = escapeHtml(code)
    lang_attr = f' data-lang="{escapeHtml(lang)}"' if lang else ""
    code_cls = f' class="language-{escapeHtml(lang)}"' if lang else ""
    return f'<pre class="highlight"{attrs}{lang_attr}><code{code_cls}>{body}</code></pre>\n'


def _render_image(self: Any, tokens: Sequence[Token], idx: int, options: Any, env: Any) -> str:
    token = tokens[idx]
    alt = self.renderInlineAsText(token.children or [], options, env)
    src = str(token.attrGet("src") or "")
    if _is_remote(src) or env["u3k_options"].untrusted:
        url = escapeHtml(src)
        label = escapeHtml(alt) or "image"
        return (
            f'<span class="u3k-remote-image" title="Remote image (not loaded)">'
            f'<span class="u3k-remote-image-alt">{label}</span> <a href="{url}">{url}</a></span>'
        )
    token.attrSet("src", _drive_to_file_url(src))
    token.attrSet("alt", alt)
    token.attrSet("loading", "lazy")
    return self.renderToken(tokens, idx, options, env)


def _render_link_open(self: Any, tokens: Sequence[Token], idx: int, options: Any, env: Any) -> str:
    token = tokens[idx]
    href = token.attrGet("href")
    if href and _DRIVE_RE.match(str(href)):
        token.attrSet("href", _drive_to_file_url(str(href)))
    return self.renderToken(tokens, idx, options, env)


def _render_html_block(self: Any, tokens: Sequence[Token], idx: int, options: Any, env: Any) -> str:
    return filter_raw_html(tokens[idx].content)


def _render_front_matter(
    self: Any, tokens: Sequence[Token], idx: int, options: Any, env: Any
) -> str:
    token = tokens[idx]
    pairs = parse_front_matter(token.content)
    env["u3k_front_matter"] = pairs or {}
    opts: RenderOptions = env["u3k_options"]
    if opts.front_matter == "hide":
        return ""
    attrs = _line_attrs(token)
    if pairs is None:
        return f'<pre class="front-matter"{attrs}>{escapeHtml(token.content)}</pre>\n'
    if not pairs:
        return ""
    rows = "".join(
        f"<tr><th>{escapeHtml(k)}</th><td>{escapeHtml(v)}</td></tr>" for k, v in pairs.items()
    )
    return f'<table class="front-matter"{attrs}><tbody>{rows}</tbody></table>\n'


def _build(options: RenderOptions) -> MarkdownIt:
    md = MarkdownIt(
        "gfm-like2",
        {
            "html": options.html and not options.untrusted,
            "linkify": options.linkify,
            "breaks": options.breaks,
            "typographer": options.typographer,
            "tasklists_editable": options.task_toggle,
        },
    )
    if options.typographer:
        md.enable(["replacements", "smartquotes"])
    md.use(footnote_plugin, inline=False).use(front_matter_plugin)
    md.validateLink = (  # type: ignore[method-assign]
        _validate_untrusted_link if options.untrusted else _validate_link
    )
    md.core.ruler.push("u3k_blocks", _core_rule)
    md.add_render_rule("fence", _render_fence)
    md.add_render_rule("code_block", _render_fence)
    md.add_render_rule("image", _render_image)
    md.add_render_rule("link_open", _render_link_open)
    md.add_render_rule("html_block", _render_html_block)
    md.add_render_rule("html_inline", _render_html_block)
    md.add_render_rule("front_matter", _render_front_matter)
    return md


_BUILD_LOCK = threading.Lock()


@lru_cache(maxsize=8)
def _parser(options: RenderOptions) -> MarkdownIt:
    with _BUILD_LOCK:
        return _build(options)


def base_url_for(base_dir: Path | None) -> str:
    """``file:///D:/docs/`` for a folder (trailing slash so relative URLs resolve inside)."""
    if base_dir is None:
        return ""
    try:
        url = base_dir.absolute().as_uri()
    except ValueError:
        return ""
    return url if url.endswith("/") else url + "/"


def headings(text: str) -> tuple[Heading, ...]:
    """The headings :func:`render` would collect, from parsing alone: no HTML and no
    Pygments highlighting of fenced code (the outline of a file with 400 code blocks
    rendered all of it after every pause in typing, W-32)."""
    opts = RenderOptions(highlight=False)
    env: dict[str, Any] = {"u3k_options": opts}
    _parser(opts).parse(text, env)
    return tuple(env.get("u3k_headings", []))


def render(
    text: str, *, base_dir: Path | None = None, options: RenderOptions | None = None
) -> Rendered:
    """Render Markdown ``text``; ``base_dir`` is the folder relative links/images resolve to."""
    opts = options or RenderOptions()
    md = _parser(opts)
    env: dict[str, Any] = {"u3k_options": opts}
    html = md.render(text, env)
    headings: list[Heading] = env.get("u3k_headings", [])
    front: dict[str, str] = env.get("u3k_front_matter", {})
    title = front.get("title", "")
    if not title:
        title = next((h.text for h in headings if h.level == 1), "")
    return Rendered(
        html=html,
        headings=tuple(headings),
        has_mermaid=bool(env.get("u3k_mermaid")),
        line_count=text.count("\n") + 1,
        title=title,
        base_url=base_url_for(base_dir),
        front_matter=front,
    )


_TASK_RE = re.compile(r"^(\s*(?:>\s*)*(?:[-*+]|\d{1,9}[.)])\s+\[)([ xX])(\])(?=\s|$)")


def toggle_task(line_text: str) -> tuple[int, str] | None:
    """For a ``toggle_task`` message: where the task mark of a list-item line is and its
    toggled value — ``(char index, "x" or " ")`` — or ``None`` if the line has no task box."""
    m = _TASK_RE.match(line_text)
    if m is None:
        return None
    return m.start(2), " " if m.group(2) in "xX" else "x"
