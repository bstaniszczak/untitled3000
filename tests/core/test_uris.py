from __future__ import annotations

from pathlib import Path

import pytest

from untitled3000.core.uris import is_file_uri, is_page_url, path_to_uri, uri_key, uri_to_path


def test_windows_drive_path_roundtrip() -> None:
    p = r"C:\Work\zażółć gęślą\a b.py"
    uri = path_to_uri(p, windows=True)
    assert uri == "file:///C:/Work/za%C5%BC%C3%B3%C5%82%C4%87%20g%C4%99%C5%9Bl%C4%85/a%20b.py"
    assert uri_to_path(uri, windows=True) == p


def test_server_style_encoded_colon_lowercase_drive() -> None:
    assert uri_to_path("file:///c%3A/Users/x/%F0%9F%98%80.py", windows=True) == (
        "C:\\Users\\x\\😀.py"
    )
    assert uri_to_path("file:/c:/a", windows=True) == "C:\\a"
    assert uri_to_path("file://localhost/C:/a", windows=True) == "C:\\a"
    assert uri_to_path("file:///C:", windows=True) == "C:\\"


def test_unc() -> None:
    p = r"\\server\share\dir\plik ą.py"
    uri = path_to_uri(p, windows=True)
    assert uri == "file://server/share/dir/plik%20%C4%85.py"
    assert uri_to_path(uri, windows=True) == p
    assert uri_to_path("file:////server/share/x", windows=True) == r"\\server\share\x"
    assert path_to_uri(r"\\?\UNC\server\share\x", windows=True) == "file://server/share/x"
    assert path_to_uri(r"\\?\C:\x", windows=True) == "file:///C:/x"


def test_posix() -> None:
    assert path_to_uri("/home/m/ą b.py", windows=False) == "file:///home/m/%C4%85%20b.py"
    assert uri_to_path("file:///home/m/%C4%85%20b.py", windows=False) == "/home/m/ą b.py"
    assert uri_to_path("file://host/x", windows=False) == "//host/x"


def test_non_file_uri() -> None:
    assert not is_file_uri("untitled:Untitled-1")
    with pytest.raises(ValueError):
        uri_to_path("untitled:Untitled-1")
    assert uri_key("untitled:Untitled-1") == "untitled:Untitled-1"


def test_uri_key_windows_equivalence() -> None:
    a = uri_key("file:///c%3A/Work/A.py", windows=True)
    b = uri_key("file:///C:/work/a.py", windows=True)
    assert a == b
    assert uri_key("file:///a/B.py", windows=False) != uri_key("file:///a/b.py", windows=False)


def test_reserved_chars_encoded() -> None:
    uri = path_to_uri(r"C:\a#b%c?.py", windows=True)
    assert uri == "file:///C:/a%23b%25c%3F.py"
    assert uri_to_path(uri, windows=True) == r"C:\a#b%c?.py"


def test_is_page_url_is_exactly_our_page(tmp_path: Path) -> None:
    page = (tmp_path / "data" / "terminal" / "terminal.html").as_uri()
    assert is_page_url(page, page) and is_page_url(page + "#x", page)
    assert is_page_url(page + "?a=1", page)
    assert is_page_url(page.replace("file:///", "file://localhost/", 1), page)
    # a terminal.html anywhere else is not the terminal page
    other = (tmp_path / "repo" / "terminal.html").as_uri()
    assert not is_page_url(other, page)
    assert not is_page_url("file://evil/share/data/terminal/terminal.html", page)
    assert not is_page_url("https://evil.example/terminal.html", page)
    assert not is_page_url("", page)
    upper = page.upper().replace("FILE:", "file:")
    assert is_page_url(upper, page, windows=True)
    assert not is_page_url(upper, page, windows=False)


def test_the_terminal_page_url_is_recognised() -> None:
    from untitled3000.core.paths import package_data_dir

    page = (package_data_dir() / "terminal" / "terminal.html").resolve().as_uri()
    assert is_page_url(page + "#ready", page)
    assert not is_page_url(page.replace("/terminal/terminal.html", "/preview/terminal.html"), page)
