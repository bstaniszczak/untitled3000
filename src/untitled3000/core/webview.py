"""Pure rules of the plugin web surfaces (``docs/dev/webviews.md``) — no wx.

A plugin page is served from the plugin's ``web/`` folder through a custom URL scheme
(``ui/webview/assets.py``); everything here decides *what* is served and *how* the page
and the editor talk, without touching a web view:

* :func:`asset_path` / :func:`entry_path` / :func:`uri_path` — URL → a path inside the
  ``web/`` folder, or None (``..``, absolute paths, drive letters, backslashes, encoded
  tricks): nothing outside it is ever read;
* :func:`mime_type` — the content type of a served file (ES modules need a JavaScript type,
  wasm ``application/wasm``);
* :func:`host_label`, :func:`page_origin`, :func:`page_url` — each plugin gets its own
  origin, so its pages cannot read another plugin's files or storage;
* :func:`build_csp` and :func:`inject_head` — the Content Security Policy the editor puts
  into every HTML page it serves (no network, no ``eval``; wasm only when the manifest
  opts in), plus the bridge script ``u3k.js``;
* :func:`parse_page_message` / :func:`encode_json` — the message envelope between the page
  and the editor, with size limits;
* :func:`theme_vars` — the editor theme as CSS variables (``--u3k-bg`` …);
* :func:`page_owns_key` / :func:`editor_keys` — which keys stay in a focused page and which
  are handed back to the editor (Ctrl+Shift+P, Ctrl+K chords, Ctrl+W, Ctrl+Tab …).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import unquote

#: The scheme the pages are served from (WebKit; WebView2 maps it to ``https://<host>``).
SCHEME = "u3k"
#: First path segment of the editor's own files on every page (``/__u3k/u3k.js``).
RESERVED = "__u3k"
#: The folder of a plugin that pages are served from.
WEB_FOLDER = "web"

MAX_PAGE_MESSAGE_BYTES = 4 * 1024 * 1024  # one message from a page (JSON text, UTF-8)
MAX_POST_BYTES = 64 * 1024 * 1024  # one message to a page
MAX_STATE_BYTES = 512 * 1024  # a page's saved state (kept in the session)

MAX_BLOB_BYTES = 64 * 1024 * 1024  # one u3k.postBlob (API 1.3.0)
BLOB_CHUNK_BYTES = 1024 * 1024  # the bytes of one chunk (u3k.js; base64 in the message)
MAX_BLOB_NAME = 256
MAX_BLOB_TRANSFERS = 8  # transfers of one page in progress at once

PAGE_MESSAGE_TYPES = ("ready", "message", "state", "close", "key", "focus", "error", "blob")

type Engine = Literal["edge", "webkit"]

MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".cjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".map": "application/json",
    ".wasm": "application/wasm",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".ico": "image/x-icon",
    ".bmp": "image/bmp",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".txt": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".xml": "application/xml",
    ".glb": "model/gltf-binary",
    ".gltf": "model/gltf+json",
    ".stl": "model/stl",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".pdf": "application/pdf",
}
DEFAULT_MIME = "application/octet-stream"

_DRIVE = re.compile(r"^[A-Za-z]:")
_LABEL_BAD = re.compile(r"[^a-z0-9-]+")
_PLAIN_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_PANE_ID = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


# -- paths -----------------------------------------------------------------------------------
def mime_type(name: str) -> str:
    """Content type for a file name (by its suffix, case ignored)."""
    dot = name.rfind(".")
    if dot < 0 or "/" in name[dot:]:
        return DEFAULT_MIME
    return MIME_TYPES.get(name[dot:].lower(), DEFAULT_MIME)


def asset_path(url_path: str) -> str | None:
    """A URL path (``/lib/util.js?v=2``, percent-encoded) → the relative POSIX path of a
    file inside the served folder, or None when it would leave it or is not a plain path:
    ``..`` / ``.`` segments (also encoded: ``%2e%2e``), backslashes, drive letters, ``:``,
    NUL / control characters, empty segments (``a//b``), invalid UTF-8 escapes. Leading
    slashes are dropped; an empty path is None (the caller picks the entry page)."""
    path = url_path.split("#", 1)[0].split("?", 1)[0]
    try:
        path = unquote(path, errors="strict")
    except UnicodeDecodeError:
        return None
    path = path.lstrip("/")
    if not path or "\\" in path or ":" in path or _DRIVE.match(path):
        return None
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in path):
        return None
    parts = path.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    return "/".join(parts)


def entry_path(entry: str) -> str | None:
    """A page given relative to the plugin folder (``"web/index.html"``) → its path inside
    ``web/`` (``"index.html"``), or None when it is not a file inside ``web/``."""
    if not isinstance(entry, str):
        return None
    head, sep, rest = entry.replace("\\", "/").partition("/")
    if head != WEB_FOLDER or not sep:
        return None
    path = asset_path(rest)
    if path is None or path.split("/", 1)[0] == RESERVED or path != rest:
        return None
    return path


def uri_path(uri: str) -> str:
    """The path part of a URI a scheme handler receives: ``u3k:lib/a.js`` (WebView2 hands
    the path over that way), ``u3k://label/lib/a.js`` (WebKit), ``https://label.u3k/x``."""
    scheme, sep, rest = uri.partition(":")
    if not sep or not scheme:
        return uri
    if rest.startswith("//"):
        _host, _slash, path = rest[2:].partition("/")
        return path
    return rest


def host_label(plugin: str) -> str:
    """A DNS label for a plugin name (its pages' host, so its origin): lower case letters,
    digits and ``-``, at most 63 characters, never empty — and a different one for every
    name, so no plugin shares another's ``localStorage`` / IndexedDB.

    A plugin name (``[a-z][a-z0-9_]*``) of at most 63 characters that does not end with
    ``_`` (and has no ``--`` where IDNA reserves it) maps by ``_`` → ``-``
    (``sql_client`` → ``sql-client``); such labels always start with a letter. Anything
    else — ``abc_`` (which would otherwise meet ``abc``), a 64-character name, a name that
    is not a plugin name — gets ``0`` + 16 hex digits of its SHA-256 + ``-`` + a readable
    rest: starting with a digit, it can never meet a label of the first kind."""
    label = plugin.replace("_", "-")
    if (
        _PLAIN_NAME.match(plugin)
        and not plugin.endswith("_")
        and len(label) <= 63
        and label[2:4] != "--"
    ):
        return label
    digest = hashlib.sha256(plugin.encode("utf-8", "surrogatepass")).hexdigest()[:16]
    rest = _LABEL_BAD.sub("-", plugin.lower().replace("_", "-")).strip("-")
    return f"0{digest}-{rest}"[:63].strip("-")


def page_origin(engine: Engine, scheme: str, label: str) -> str:
    """The pages' origin: ``https://<label>.u3k`` (WebView2 maps the handler to a virtual
    https host), ``<scheme>://<label>`` (WebKitGTK / WKWebView)."""
    if engine == "edge":
        return f"https://{label}.{SCHEME}"
    return f"{scheme}://{label}"


def page_url(engine: Engine, scheme: str, label: str, path: str) -> str:
    return f"{page_origin(engine, scheme, label)}/{path}"


def valid_pane_id(pane_id: object) -> bool:
    """A web pane's id: lower case letters, digits and ``_``, starting with a letter."""
    return isinstance(pane_id, str) and _PANE_ID.match(pane_id) is not None


# -- the page ---------------------------------------------------------------------------------
def build_csp(origin: str, *, wasm: bool = False) -> str:
    """The Content Security Policy of a plugin page: everything from the plugin's own origin
    only (``'self'`` and ``origin`` spelled out — custom schemes), no network, no ``eval``,
    no inline scripts; inline styles allowed (UI libraries set ``style=``), images / media
    also from ``data:`` / ``blob:`` (canvases, generated files), workers from the origin or
    ``blob:``. ``wasm``: ``'wasm-unsafe-eval'`` (the manifest's ``"web": {"wasm": true}``)
    — compiling WebAssembly, nothing else."""
    own = f"'self' {origin}"
    script = f"{own} 'wasm-unsafe-eval'" if wasm else own
    return "; ".join(
        (
            f"default-src {own}",
            f"script-src {script}",
            f"style-src {own} 'unsafe-inline'",
            f"img-src {own} data: blob:",
            f"font-src {own} data:",
            f"media-src {own} data: blob:",
            f"connect-src {own}",
            f"worker-src {own} blob:",
            "object-src 'none'",
            "frame-src 'none'",
            f"base-uri {own}",
            "form-action 'none'",
        )
    )


# what may come before the document's head: comments, a doctype, processing instructions
_PROLOGUE = re.compile(r"\s*(?:<!--.*?-->|<!doctype\b[^>]*>|<\?[^>]*>)", re.IGNORECASE | re.DOTALL)
_HTML = re.compile(r"\s*<html\b[^>]*>", re.IGNORECASE)
_HEAD = re.compile(r"\s*<head\b[^>]*>", re.IGNORECASE)


def _skip_prologue(html: str, pos: int) -> int:
    while (m := _PROLOGUE.match(html, pos)) is not None:
        pos = m.end()
    return pos


def inject_head(html: str, snippet: str) -> str:
    """``html`` with ``snippet`` as the very first thing of the document's ``<head>`` —
    before any of the page's own scripts, so the CSP and the bridge apply to all of them.

    Read as the HTML parser does: after a BOM, comments, a doctype and ``<html>``, either
    ``<head>`` comes next (the snippet goes right after it) or the head is implied (the
    snippet goes right there; a later ``<head>`` is then ignored by the parser). A
    ``<head>`` inside a comment, a script or after body content is never the one."""
    pos = _skip_prologue(html, 1 if html.startswith("\ufeff") else 0)
    if (m := _HTML.match(html, pos)) is not None:
        pos = _skip_prologue(html, m.end())
    if (m := _HEAD.match(html, pos)) is not None:
        pos = m.end()
    return html[:pos] + snippet + html[pos:]


def head_snippet(csp: str, script_url: str) -> str:
    """What :func:`inject_head` puts into every page: the CSP and the bridge script."""
    return (
        f'<meta http-equiv="Content-Security-Policy" content="{_attr(csp)}">'
        f'<script src="{_attr(script_url)}"></script>'
    )


def _attr(text: str) -> str:
    return text.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")


# -- messages ----------------------------------------------------------------------------------
class WebMessageError(ValueError):
    """A message from a page that is refused; ``code`` is stable (``too_large``,
    ``not_json``, ``not_an_object``, ``bad_envelope``, ``unknown_type``, ``bad_field``)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class PageMessage:
    """One message from a page (``u3k.js``): ``type`` and its fields.

    * ``ready`` — the bridge has run;
    * ``message`` — ``u3k.post(data)``;
    * ``state`` — ``u3k.setState(data)``;
    * ``close`` — ``u3k.close(data)`` (dialogs);
    * ``key`` — an editor shortcut pressed in the page (``key``, ``core.keymap`` spelling);
    * ``focus`` — the page got (``data`` true) or lost the keyboard focus;
    * ``error`` — an uncaught script error (``data``: ``{message, source, line}``);
    * ``blob`` — one chunk of a ``u3k.postBlob`` (``data``: an object, see
      :class:`BlobAssembler`; API 1.3.0)."""

    type: str
    data: Any = None
    key: str = ""


def parse_page_message(text: str, *, max_bytes: int = MAX_PAGE_MESSAGE_BYTES) -> PageMessage:
    """Validate the JSON text of a message from a page; raises :class:`WebMessageError`.

    Envelope: ``{"u3k": 1, "type": <one of PAGE_MESSAGE_TYPES>, "data": <any JSON>}``
    (``key`` messages: ``"key": "<key>"``, ``focus``: ``"data": bool``). Size: the UTF-8
    length of ``text`` (``state`` additionally :data:`MAX_STATE_BYTES`)."""
    if not isinstance(text, str):
        raise WebMessageError("not_json")
    if len(text) > max_bytes or len(text.encode("utf-8", "surrogatepass")) > max_bytes:
        raise WebMessageError("too_large")
    try:
        obj = json.loads(text)
    except ValueError, RecursionError:
        raise WebMessageError("not_json") from None
    if not isinstance(obj, dict):
        raise WebMessageError("not_an_object")
    if obj.get("u3k") != 1 or isinstance(obj.get("u3k"), bool):
        raise WebMessageError("bad_envelope")
    kind = obj.get("type")
    if not isinstance(kind, str):
        raise WebMessageError("bad_envelope")
    if kind not in PAGE_MESSAGE_TYPES:
        raise WebMessageError("unknown_type")
    data = obj.get("data")
    key = ""
    if kind == "key":
        key = obj.get("key")
        if not isinstance(key, str) or not key or len(key) > 64:
            raise WebMessageError("bad_field")
        data = None
    elif kind == "focus":
        if not isinstance(data, bool):
            raise WebMessageError("bad_field")
    elif kind == "state":
        if len(json.dumps(data, ensure_ascii=False).encode("utf-8")) > MAX_STATE_BYTES:
            raise WebMessageError("too_large")
    elif kind == "ready":
        data = None
    elif kind == "blob" and not isinstance(data, dict):
        raise WebMessageError("bad_field")
    return PageMessage(kind, data, key)


# -- blobs (API 1.3.0) ----------------------------------------------------------------------------
def _int_field(data: dict[str, Any], name: str, low: int, high: int) -> int:
    v = data.get(name)
    if isinstance(v, bool) or not isinstance(v, int) or not low <= v <= high:
        raise WebMessageError("bad_field")
    return v


class _Transfer:
    __slots__ = ("count", "data", "name", "next", "size")

    def __init__(self, name: str, count: int, size: int) -> None:
        self.name = name
        self.count = count
        self.size = size
        self.next = 0
        self.data = bytearray()


class BlobAssembler:
    """Puts the chunks of ``u3k.postBlob(name, blob)`` back together (one per page).

    A chunk is a ``blob`` message whose ``data`` is ``{"id": n, "name": str, "seq": i,
    "count": chunks, "size": bytes, "chunk": base64}``: the page sends a transfer's chunks
    in order (``seq`` 0 … ``count`` - 1), each at most :data:`BLOB_CHUNK_BYTES` decoded;
    ``name``, ``count`` and ``size`` are the same in every chunk. :meth:`feed` returns
    ``(name, bytes)`` when the last chunk arrived, else None; a bad chunk raises
    :class:`WebMessageError` and drops its transfer — codes ``bad_field``, ``too_large``
    (``size`` over :data:`MAX_BLOB_BYTES`, or more bytes than announced), ``bad_chunk``
    (not base64, too long), ``out_of_order`` (a chunk without its predecessors),
    ``size_mismatch`` (the bytes do not add up to ``size``), ``too_many`` (more than
    :data:`MAX_BLOB_TRANSFERS` at once)."""

    def __init__(self) -> None:
        self._open: dict[int, _Transfer] = {}

    @property
    def pending(self) -> int:
        """Transfers in progress."""
        return len(self._open)

    def reset(self) -> None:
        """The page (re)loaded: transfers in progress are dropped."""
        self._open.clear()

    def feed(self, data: Any) -> tuple[str, bytes] | None:
        if not isinstance(data, dict):
            raise WebMessageError("bad_field")
        tid = _int_field(data, "id", 0, 2**53)
        try:
            return self._feed(tid, data)
        except WebMessageError:
            self._open.pop(tid, None)
            raise

    def _feed(self, tid: int, data: dict[str, Any]) -> tuple[str, bytes] | None:
        name = data.get("name")
        if not isinstance(name, str) or not name or len(name) > MAX_BLOB_NAME:
            raise WebMessageError("bad_field")
        size = data.get("size")
        if isinstance(size, int) and not isinstance(size, bool) and size > MAX_BLOB_BYTES:
            raise WebMessageError("too_large")
        size = _int_field(data, "size", 0, MAX_BLOB_BYTES)
        count = _int_field(data, "count", 1, max(1, size))  # a chunk holds at least a byte
        seq = _int_field(data, "seq", 0, count - 1)
        chunk = data.get("chunk")
        if not isinstance(chunk, str):
            raise WebMessageError("bad_field")
        if len(chunk) > 4 * (-(-BLOB_CHUNK_BYTES // 3)):
            raise WebMessageError("bad_chunk")
        t = self._open.get(tid)
        if seq == 0:
            if t is None and len(self._open) >= MAX_BLOB_TRANSFERS:
                raise WebMessageError("too_many")
            t = self._open[tid] = _Transfer(name, count, size)
        elif t is None or t.next != seq:
            raise WebMessageError("out_of_order")
        elif (t.name, t.count, t.size) != (name, count, size):
            raise WebMessageError("bad_field")
        try:
            raw = base64.b64decode(chunk, validate=True)
        except binascii.Error, ValueError:
            raise WebMessageError("bad_chunk") from None
        if len(raw) > BLOB_CHUNK_BYTES:
            raise WebMessageError("bad_chunk")
        if len(t.data) + len(raw) > t.size:
            raise WebMessageError("too_large")
        t.data += raw
        t.next += 1
        if t.next < t.count:
            return None
        del self._open[tid]
        if len(t.data) != t.size:
            raise WebMessageError("size_mismatch")
        return t.name, bytes(t.data)


def encode_json(value: Any, *, max_bytes: int, what: str = "message") -> str:
    """``value`` as compact JSON for a page; ``TypeError`` when it is not JSON data
    (only dict with str keys, list, tuple, str, int, float, bool, None; no NaN), ``ValueError``
    when it is larger than ``max_bytes`` (UTF-8)."""
    try:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as e:
        raise TypeError(f"the {what} is not JSON data: {e}") from None
    if len(text) > max_bytes or len(text.encode("utf-8", "surrogatepass")) > max_bytes:
        raise ValueError(f"the {what} is larger than {max_bytes} bytes")
    return text


# -- theme ---------------------------------------------------------------------------------------
#: Every variable a page can rely on (always set), and where it comes from: theme ``ui`` keys
#: in order of preference, then the dark / light default.
THEME_VARS: dict[str, tuple[tuple[str, ...], str, str]] = {
    "--u3k-bg": (("background",), "#1e1f22", "#ffffff"),
    "--u3k-fg": (("foreground",), "#d4d4d4", "#1f2328"),
    "--u3k-muted": (("popup_detail", "gutter_foreground"), "#8b8f97", "#656d76"),
    "--u3k-border": (("popup_border", "indent_guide"), "#3c3f45", "#d0d7de"),
    "--u3k-accent": (("palette_match", "popup_match"), "#4fa6ff", "#0969da"),
    "--u3k-selection": (("selection",), "#264f78", "#b6d7ff"),
    "--u3k-hover": (("line_highlight", "popup_selected"), "#2a2b2e", "#f3f4f6"),
    "--u3k-panel-bg": (("chrome_background", "background"), "#2b2d30", "#f6f8fa"),
    "--u3k-panel-fg": (("chrome_foreground", "foreground"), "#bcbec4", "#1f2328"),
    "--u3k-input-bg": (("popup_background", "background"), "#25262a", "#ffffff"),
    "--u3k-input-fg": (("popup_foreground", "foreground"), "#d4d4d4", "#1f2328"),
    "--u3k-error": (("diagnostic_error",), "#f14c4c", "#cf222e"),
    "--u3k-warning": (("diagnostic_warning",), "#cca700", "#9a6700"),
    "--u3k-info": (("diagnostic_info",), "#3794ff", "#0969da"),
    "--u3k-success": (("git_added",), "#2ea043", "#1a7f37"),
}
DEFAULT_FONT = 'system-ui, "Segoe UI", -apple-system, "Noto Sans", sans-serif'
DEFAULT_MONO = 'Consolas, "Cascadia Mono", "DejaVu Sans Mono", monospace'


def _family(name: str | None, fallback: str) -> str:
    if not name or not name.strip():
        return fallback
    name = name.strip()
    if "," in name or name.startswith(('"', "'")):
        return name  # already a CSS list
    return f'"{name}", {fallback}'


def _size(size: float | int | None, fallback: str) -> str:
    if isinstance(size, bool) or not isinstance(size, (int, float)) or size <= 0:
        return fallback
    return f"{size:g}pt"


def theme_vars(
    *,
    dark: bool,
    ui: Mapping[str, str],
    font_family: str | None = None,
    font_size: float | None = None,
    mono_family: str | None = None,
    mono_size: float | None = None,
    name: str = "",
) -> dict[str, Any]:
    """``u3k.theme``: ``{"name", "dark", "vars": {"--u3k-bg": "#…", …}}`` — every name of
    :data:`THEME_VARS` plus ``--u3k-font``, ``--u3k-font-size``, ``--u3k-mono``,
    ``--u3k-mono-size``; a key the theme lacks gets the dark / light default. Sizes are
    points (``11`` → ``"11pt"``)."""
    out: dict[str, str] = {}
    for var, (keys, dark_default, light_default) in THEME_VARS.items():
        value = next((ui[k] for k in keys if isinstance(ui.get(k), str) and ui[k]), None)
        out[var] = value or (dark_default if dark else light_default)
    out["--u3k-font"] = _family(font_family, DEFAULT_FONT)
    out["--u3k-font-size"] = _size(font_size, "10pt")
    out["--u3k-mono"] = _family(mono_family, DEFAULT_MONO)
    out["--u3k-mono-size"] = _size(mono_size, "10pt")
    return {"name": name, "dark": bool(dark), "vars": out}


# -- keys -----------------------------------------------------------------------------------------
#: Named keys a focused page keeps with any of Ctrl / Alt / Shift (text editing, navigation).
EDIT_KEYS = frozenset(
    {
        "left",
        "right",
        "up",
        "down",
        "home",
        "end",
        "pageup",
        "pagedown",
        "backspace",
        "delete",
        "enter",
        "space",
        "insert",
    }
)
#: Ctrl + these letters are the text fields' own (select all, clipboard, undo / redo).
CTRL_EDIT_LETTERS = frozenset({"a", "c", "v", "x", "z", "y"})


def _split_key(key: str) -> tuple[frozenset[str], str]:
    if key == "+":
        return frozenset(), "+"
    if key.endswith("++"):
        return frozenset(key[:-2].split("+")), "+"
    *mods, main = key.split("+")
    return frozenset(mods), main


def page_owns_key(key: str) -> bool:
    """True when ``key`` (``core.keymap`` spelling) stays in a focused page: typing, Tab,
    Enter, Escape, arrows and the editing keys with any modifier, Ctrl+A / C / V / X / Z /
    Y (also with Shift, and Command on macOS: ``super``). Everything else that the editor
    binds — Ctrl+Shift+P, Ctrl+K …, Ctrl+W, Ctrl+Tab, Ctrl+Page Up / Down, F-keys,
    Alt+digits — goes to the editor (:func:`editor_keys`)."""
    mods, main = _split_key(key)
    if main == "tab":
        return mods <= {"shift"}
    if len(main) > 1 and main[0] == "f" and main[1:].isdigit():
        return False
    if mods <= {"shift"}:
        return True
    if main in ("pageup", "pagedown") and "ctrl" in mods:
        return False  # the editor's tab switching
    if main in EDIT_KEYS or main == "escape":
        return True
    command = mods - {"shift"}
    return command in ({"ctrl"}, {"super"}) and main in CTRL_EDIT_LETTERS


def editor_keys(bound_first_keys: Iterable[str], *, always: Iterable[str] = ()) -> list[str]:
    """The keys a page hands back to the editor: the first keys of the editor's key
    bindings that the page does not own, plus ``always``; sorted, no duplicates."""
    out = {k for k in bound_first_keys if not page_owns_key(k)}
    out.update(always)
    return sorted(out)
