"""core.external_urls: only http / https / mailto reach the system browser."""

from __future__ import annotations

import pytest

from untitled3000.core.external_urls import is_external_url


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/mstaniszczak/untitled3000/pull/1",
        "http://example.com",
        "HTTPS://EXAMPLE.COM/a?b=c#d",
        "https://[::1]:8080/x",
        "mailto:someone@example.com",
        "mailto:a@b.c?subject=Hi%20there",
    ],
)
def test_allowed(url: str) -> None:
    assert is_external_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "file:///C:/Windows/System32/calc.exe",
        "file://evil/share/x.hta",
        "\\\\evil\\share\\run.bat",
        "//evil/share/run.bat",
        "tools/setup.bat",
        "C:\\Windows\\notepad.exe",
        "ms-msdt:/id PCWDiagnostic",
        "search-ms:query=x",
        "javascript:alert(1)",
        "u3k:thread:0:resolve",
        "data:text/html,<b>x</b>",
        "https:\\\\evil\\share",
        "https:/evil.example/x",
        "https://",
        "http:///path",
        "https://exa mple.com",
        "https://example.com/\nfile:///x",
        "https://example.com/\x00",
        "https://[::1/x",
        "mailto:",
        " https://example.com",
    ],
)
def test_refused(url: str) -> None:
    assert not is_external_url(url)
