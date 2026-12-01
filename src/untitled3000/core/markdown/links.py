"""Classify links clicked in the preview so the host knows what to do with them.

``preview.js`` posts both the resolved absolute URL (``href``, resolved against the
``<base href>`` = the Markdown file's folder) and the attribute as written (``raw``). Either
can be passed to :func:`classify_link`; relative ones are resolved against ``current_file``.
Pure string work — never touches the file system (safe on the GUI thread).

A ``directory`` result is only what the link *says* (a trailing separator, ``.`` / ``..``):
the host must confirm it with :func:`settle_directory` (a stat, off the GUI thread) before
handing the path to the system, which would run a program named like ``setup.exe/``.
A local target on another computer needs the user's yes first (:func:`network_prompt`).
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlsplit

type LinkKind = Literal[
    "anchor", "markdown", "file", "directory", "external", "mailto", "unsupported"
]

MARKDOWN_SUFFIXES = frozenset(
    {".md", ".markdown", ".mdown", ".mkd", ".mkdn", ".mdwn", ".mdtxt", ".mdtext"}
)

_SCHEME_RE = re.compile(r"^([a-z][a-z0-9+.-]*):", re.IGNORECASE)
_DRIVE_RE = re.compile(r"^/?([a-z]):(?:[\\/]|$)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class LinkTarget:
    kind: LinkKind
    """``anchor`` (same document), ``markdown`` (open in the preview), ``file`` (open in the
    editor), ``directory``, ``external`` (http/https → system browser), ``mailto``,
    ``unsupported`` (other schemes, relative link without a current file)."""
    path: Path | None = None
    """Resolved, normalised local path (``markdown`` / ``file`` / ``directory``)."""
    fragment: str = ""
    """Decoded ``#fragment`` without the ``#`` (a heading slug for ``anchor``/``markdown``)."""
    url: str = ""
    """The link itself for ``external`` / ``mailto`` / ``unsupported``."""
    query: str = ""
    """Decoded query string of a local link (ignored by the host, kept for completeness)."""


def _split_fragment(s: str) -> tuple[str, str]:
    base, sep, frag = s.partition("#")
    return base, unquote(frag) if sep else ""


def _split_query(s: str) -> tuple[str, str]:
    base, sep, query = s.partition("?")
    return base, unquote(query) if sep else ""


def _file_kind(path: Path) -> LinkKind:
    return "markdown" if path.suffix.lower() in MARKDOWN_SUFFIXES else "file"


def _local(path_str: str, fragment: str, query: str, trailing_sep: bool) -> LinkTarget:
    # the last segment as written ("..", "docs/.", "file:///D:/x/.."), before normpath folds it
    last = re.split(r"[\\/]", path_str)[-1]
    path = Path(os.path.normpath(path_str))
    kind: LinkKind = "directory" if trailing_sep or last in (".", "..") else _file_kind(path)
    return LinkTarget(kind, path, fragment, "", query)


def is_network_path(path: Path) -> bool:
    """A UNC / network location (``\\\\server\\share\\…``, ``//server/share/…``): touching
    it contacts that server."""
    return str(path).startswith(("\\\\", "//"))


def _network_host(path: Path) -> str | None:
    """``server`` of ``\\\\server\\share\\…`` / ``//server/…`` (case-folded); None if local."""
    if not is_network_path(path):
        return None
    return str(path).replace("\\", "/")[2:].split("/", 1)[0].casefold()


def network_prompt(
    target: LinkTarget, current_file: Path | None
) -> Literal["folder", "file"] | None:
    """Whether following ``target`` must be confirmed first, and as what (``folder`` /
    ``file``): it is a local kind on another computer, and the current document is not on
    that same server (its relative links would otherwise ask every time). Ask *before* any
    stat / read — on Windows, merely touching ``\\\\server`` can send it the user's
    credentials (NTLM)."""
    if target.kind not in ("markdown", "file", "directory") or target.path is None:
        return None
    host = _network_host(target.path)
    if host is None:
        return None
    if current_file is not None and _network_host(current_file) == host:
        return None
    return "folder" if target.kind == "directory" else "file"


def settle_directory(target: LinkTarget, is_dir: Callable[[Path], bool]) -> LinkTarget:
    """``target`` with its claimed ``directory`` kind checked by ``is_dir`` (a stat — call it
    off the GUI thread). A target that is not a directory (a file, missing, unreadable)
    becomes ``file`` / ``markdown``, to be opened in the editor — never handed to the system.
    Other kinds are returned unchanged."""
    if target.kind != "directory" or target.path is None:
        return target
    try:
        if is_dir(target.path):
            return target
    except OSError:
        pass
    return replace(target, kind=_file_kind(target.path))


def _file_url_path(href: str) -> str:
    """``file:///C:/a%20b`` → ``C:/a b``; ``file://server/share/x`` → ``//server/share/x``."""
    parts = urlsplit(href)
    path = unquote(parts.path)
    host = parts.netloc
    if host and host.lower() != "localhost":
        return f"//{host}{path}"
    m = _DRIVE_RE.match(path)
    if m:
        return path[1:] if path.startswith("/") else path
    return path


def classify_link(href: str, current_file: Path | None = None) -> LinkTarget:
    """What ``href`` points to, resolved against ``current_file``'s folder.

    Handles ``#anchors``, ``file:///`` URLs (incl. UNC hosts), Windows drive paths
    (``C:\\x``, ``C:/x``, ``c:%5Cx``), percent-encoding (``a%20b.md``), ``..`` segments,
    query strings and fragments.
    """
    href = href.strip()
    if href == "" or href.startswith("#"):
        return LinkTarget("anchor", None, unquote(href[1:]))
    if href.startswith(("\\\\", "//")) and not href.startswith("///"):
        # UNC path (\\server\share) or a protocol-relative URL resolved locally.
        base, frag = _split_fragment(href)
        base, query = _split_query(base)
        decoded = unquote(base).replace("/", "\\") if os.sep == "\\" else unquote(base)
        return _local(decoded, frag, query, base.endswith(("/", "\\")))
    scheme_m = _SCHEME_RE.match(href)
    drive_m = _DRIVE_RE.match(unquote(href))
    if scheme_m and not drive_m:
        scheme = scheme_m.group(1).lower()
        if scheme in ("http", "https"):
            return LinkTarget("external", url=href)
        if scheme == "mailto":
            return LinkTarget("mailto", url=href)
        if scheme != "file":
            return LinkTarget("unsupported", url=href)
        base, frag = _split_fragment(href)
        base, query = _split_query(base)
        return _local(_file_url_path(base), frag, query, base.endswith("/"))
    base, frag = _split_fragment(href)
    base, query = _split_query(base)
    if base == "":  # "?x#y": still this document
        return LinkTarget("anchor", None, frag, query=query)
    decoded = unquote(base)
    trailing = decoded.endswith(("/", "\\"))
    if drive_m:
        return _local(decoded.lstrip("/"), frag, query, trailing)
    if current_file is None:
        if os.path.isabs(decoded):
            return _local(decoded, frag, query, trailing)
        return LinkTarget("unsupported", url=href)
    folder = current_file.parent
    if decoded.startswith(("/", "\\")):  # root of the current file's drive / file system
        return _local(folder.anchor + decoded.lstrip("/\\"), frag, query, trailing)
    return _local(os.path.join(folder, decoded), frag, query, trailing)
