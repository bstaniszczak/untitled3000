"""The one way to open a link in the system browser.

:func:`open_external` checks the URL with :func:`core.external_urls.is_external_url`
(``http`` / ``https`` / ``mailto`` only) before ``wx.LaunchDefaultBrowser``, which would
otherwise start whatever the system associates with a ``file:`` URL, a UNC path or another
scheme. Feature code never calls ``wx.LaunchDefaultBrowser`` itself
(``tests/test_external_guard.py``).
"""

from __future__ import annotations

import logging

import wx

from untitled3000.core.external_urls import is_external_url

log = logging.getLogger(__name__)


def open_external(url: str) -> bool:
    """Open ``url`` in the system browser if it is ``http(s)`` / ``mailto``; False (and a log
    line) when it was refused or the system could not open it."""
    if not is_external_url(url):
        log.warning("refused to open %r in the browser (only http, https, mailto)", url)
        return False
    return bool(wx.LaunchDefaultBrowser(url))
