r"""``file://`` URIs ↔ local paths (RFC 8089 as used by LSP servers), Windows-aware.

* :func:`path_to_uri` — ``C:\Work\zażółć x.py`` → ``file:///C:/Work/za%C5%BC%C3%B3%C5%82%C4%87%20x.py``;
  UNC ``\\server\share\a.py`` → ``file://server/share/a.py``. Pure string work (the path is
  made absolute with :func:`os.path.abspath` only when it is relative).
* :func:`uri_to_path` — accepts what servers send back: ``file:///c%3A/...`` (encoded colon,
  lower-case drive as VS Code produces), ``file:///C:/...``, ``file:/C:/...``,
  ``file://localhost/...``, UNC authorities, percent-encoded UTF-8. Drive letters come back
  upper-case. Non-``file`` URIs raise :class:`ValueError` (see :func:`is_file_uri`).
* :func:`uri_key` — a stable dictionary key: file URIs are normalised through a path round
  trip (case-folded on Windows), other URIs (``untitled:``) are returned unchanged.
* :func:`is_page_url` — whether a web view navigates to exactly one of the editor's own
  pages (``file:///…/data/terminal/terminal.html``), not to a file of the same name.

``windows`` defaults to the running OS; tests pass it explicitly.
"""

from __future__ import annotations

import os
import posixpath
import re
from urllib.parse import quote, unquote

from untitled3000.platform import IS_WINDOWS

_DRIVE = re.compile(r"^/?([A-Za-z]):(?=/|$)")
_SAFE = "/!$&'()*+,;=@~"  # RFC 3986 sub-delims / pchar kept literal (besides unreserved)


def is_file_uri(uri: str) -> bool:
    return uri[:5].lower() == "file:"


def path_to_uri(path: str | os.PathLike[str], *, windows: bool = IS_WINDOWS) -> str:
    """Absolute local path → ``file://`` URI (percent-encoded UTF-8, ``/`` separators)."""
    s = os.fspath(path)
    if windows:
        s = s.replace("\\", "/")
        if s.startswith("//?/"):  # long-path prefix
            s = s[4:]
            if s[:4].upper() == "UNC/":
                s = "//" + s[4:]
        if s.startswith("//"):  # UNC: //server/share/...
            host, _, rest = s[2:].partition("/")
            return f"file://{quote(host, safe='')}/{quote(rest, safe=_SAFE)}"
        m = _DRIVE.match(s)
        if m is None:
            s = os.path.abspath(s).replace("\\", "/") if IS_WINDOWS else "/" + s.lstrip("/")
            m = _DRIVE.match(s)
        if m is not None:
            drive = m.group(1).upper()
            rest = s[m.end() :] or "/"
            return f"file:///{drive}:{quote(rest, safe=_SAFE)}"
        return "file://" + quote(s if s.startswith("/") else "/" + s, safe=_SAFE)
    if not s.startswith("/"):
        s = os.path.abspath(s)
    if s.startswith("//") and not s.startswith("///"):
        s = "/" + s.lstrip("/")
    return "file://" + quote(s, safe=_SAFE)


def uri_to_path(uri: str, *, windows: bool = IS_WINDOWS) -> str:
    """``file://`` URI → local path string (native separators). ValueError for other schemes."""
    if not is_file_uri(uri):
        raise ValueError(f"not a file URI: {uri!r}")
    rest = uri[5:]
    rest = rest.split("#", 1)[0].split("?", 1)[0]
    host = ""
    if rest.startswith("//"):
        host, slash, path = rest[2:].partition("/")
        path = slash + path
    else:
        path = rest
    host = unquote(host)
    if host.lower() == "localhost":
        host = ""
    path = unquote(path, encoding="utf-8", errors="strict")
    if windows:
        if host:
            return "\\\\" + host + path.replace("/", "\\")
        m = _DRIVE.match(path)
        if m is not None:
            drive = m.group(1).upper()
            tail = path[m.end() :] or "/"
            return drive + ":" + tail.replace("/", "\\")
        if path.startswith("//"):  # file:////server/share (some clients)
            return "\\\\" + path.lstrip("/").replace("/", "\\")
        return path.replace("/", "\\")
    if host:
        return "//" + host + path
    return path or "/"


def uri_key(uri: str, *, windows: bool = IS_WINDOWS) -> str:
    """Normalised key for comparing URIs (``file:///c%3A/A.py`` == ``file:///C:/a.py`` on
    Windows). Non-file and undecodable URIs are returned unchanged."""
    if not is_file_uri(uri):
        return uri
    try:
        p = uri_to_path(uri, windows=windows)
    except ValueError, UnicodeDecodeError:
        return uri
    if windows:
        p = os.path.normpath(p) if IS_WINDOWS else p
        return path_to_uri(p, windows=True).casefold()
    return path_to_uri(posixpath.normpath(p), windows=False)


def _page_key(url: str, windows: bool) -> str:
    base = url.split("#", 1)[0].split("?", 1)[0]
    base = unquote(base).replace("\\", "/")
    if base.lower().startswith("file://localhost/"):
        base = "file:///" + base[len("file://localhost/") :]
    return base.casefold() if windows else base


def is_page_url(url: str, page: str, *, windows: bool = IS_WINDOWS) -> bool:
    """``url`` is exactly ``page``, the ``file:`` URL of one of the editor's own web pages
    (the Markdown preview's shell, the terminal page): fragment and query ignored, percent
    escapes and ``file://localhost/`` too, case on Windows. A page of the same name anywhere
    else — in a cloned repository, on a share — is not: it would run without the page's
    content security policy and talk to the editor through the message bridge."""
    return bool(url) and _page_key(url, windows) == _page_key(page, windows)
