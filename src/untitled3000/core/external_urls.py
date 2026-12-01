"""Which URLs may be handed to the system browser (wx-free; ``ui/external.py`` opens them).

``wx.LaunchDefaultBrowser`` hands its argument to the system (``ShellExecute`` on Windows,
``open`` on macOS, ``xdg-open`` on Linux): a ``file:`` URL, a UNC path or an unusual
scheme (``ms-msdt:``, ``search-ms:``…) there starts a program or contacts a file server.
Every link the editor did not make itself — a Markdown preview, a pull request
description, a plugin page, terminal output, release notes — goes through
:func:`is_external_url` first: only ``http``, ``https`` and ``mailto`` pass.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

EXTERNAL_SCHEMES = frozenset({"http", "https", "mailto"})

# control characters (incl. CR/LF/TAB, which URL parsers drop silently), backslashes (some
# parsers read ``https:\\host`` as ``https://host``, the shell as a path) and spaces
_BAD = re.compile(r"[\x00-\x20\x7f\\]")


def is_external_url(url: str) -> bool:
    """``url`` is a plain ``http(s)://host/…`` or ``mailto:…`` link, safe for the browser.

    Rejected: other schemes (``file:``, ``javascript:``, ``ms-msdt:``…), relative links,
    ``http`` without a host, control characters, spaces and backslashes anywhere.
    """
    if not url or _BAD.search(url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:  # e.g. an invalid IPv6 host
        return False
    scheme = parts.scheme.lower()
    if scheme not in EXTERNAL_SCHEMES:
        return False
    if scheme == "mailto":
        return bool(parts.path)
    try:
        host = parts.hostname
    except ValueError:
        return False
    return bool(host)
