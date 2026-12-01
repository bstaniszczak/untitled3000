"""Plugin web surfaces, the pure part (``core/webview.py``); the cases of record are in
``tests/vectors/webview/``. These add what JSON cannot say (NaN, sets, big states) and the
rules that tie the parts together."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

import pytest

from untitled3000.core import webview as w


@pytest.mark.parametrize("url", ["../x", "%2e%2e/x", "a/%2E%2E/%2e%2e/x", "..%2fx", "/..", "a/.."])
def test_asset_path_never_escapes(url: str, tmp_path: Path) -> None:
    rel = w.asset_path(url)
    if rel is not None:  # whatever comes back stays inside the folder
        assert (tmp_path / rel).resolve().is_relative_to(tmp_path.resolve())


def test_entry_path_and_reserved_prefix() -> None:
    assert w.entry_path("web/index.html") == "index.html"
    assert w.entry_path("web/__u3k/x.html") is None
    assert w.entry_path(3) is None  # type: ignore[arg-type]


def test_uri_path_then_asset_path_for_every_engine() -> None:
    for uri in ("u3k:lib/a%20b.js", "u3k://demo/lib/a%20b.js", "u3k5://demo/lib/a%20b.js"):
        assert w.asset_path(w.uri_path(uri)) == "lib/a b.js"


def test_mime_types_of_modules_and_wasm() -> None:
    assert w.mime_type("main.js").startswith("text/javascript")
    assert w.mime_type("x.wasm") == "application/wasm"
    assert w.mime_type("lib.v2/README") == w.DEFAULT_MIME


def test_csp_has_no_network_and_no_eval() -> None:
    csp = w.build_csp("https://demo.u3k")
    assert "unsafe-eval" not in csp and "wasm-unsafe-eval" not in csp
    assert "https:" not in csp.replace("https://demo.u3k", "")  # no scheme-wide source
    assert "connect-src 'self' https://demo.u3k;" in csp
    assert "'wasm-unsafe-eval'" in w.build_csp("u3k://demo", wasm=True)


def test_head_snippet_escapes_quotes() -> None:
    snippet = w.head_snippet("default-src 'self'", '/__u3k/u3k.js?a=1&b="2"')
    assert "content=\"default-src 'self'\"" in snippet
    assert "&amp;b=&quot;2&quot;" in snippet


def test_page_message_state_limit() -> None:
    big = "x" * (w.MAX_STATE_BYTES + 10)
    text = json.dumps({"u3k": 1, "type": "state", "data": big})
    with pytest.raises(w.WebMessageError) as e:
        w.parse_page_message(text)
    assert e.value.code == "too_large"
    # the same data as an ordinary message is fine
    msg = w.parse_page_message(json.dumps({"u3k": 1, "type": "message", "data": big}))
    assert msg.data == big


def test_page_message_not_a_string() -> None:
    with pytest.raises(w.WebMessageError):
        w.parse_page_message(None)  # type: ignore[arg-type]


def test_encode_json_refuses_non_json() -> None:
    with pytest.raises(TypeError):
        w.encode_json(math.nan, max_bytes=100)
    with pytest.raises(TypeError):
        w.encode_json({1, 2}, max_bytes=100)
    with pytest.raises(TypeError):
        w.encode_json(object(), max_bytes=100)
    with pytest.raises(ValueError):
        w.encode_json("x" * 20, max_bytes=10)
    assert w.encode_json((1, 2), max_bytes=10) == "[1,2]"


def test_theme_vars_complete_for_both_kinds() -> None:
    for dark in (True, False):
        t = w.theme_vars(dark=dark, ui={})
        fonts = {"--u3k-font", "--u3k-font-size", "--u3k-mono", "--u3k-mono-size"}
        assert set(t["vars"]) == {*w.THEME_VARS, *fonts}
        assert all(t["vars"].values())


def test_editor_keys_keep_typing_in_the_page() -> None:
    keys = w.editor_keys(["ctrl+shift+p", "ctrl+k", "a", "ctrl+c", "ctrl+pagedown"])
    assert keys == ["ctrl+k", "ctrl+pagedown", "ctrl+shift+p"]


def test_valid_pane_id() -> None:
    assert w.valid_pane_id("results")
    assert w.valid_pane_id("grid_2")
    assert not w.valid_pane_id("Results")
    assert not w.valid_pane_id("a-b")
    assert not w.valid_pane_id("")
    assert not w.valid_pane_id(None)


def test_host_label_is_injective_and_a_dns_label() -> None:
    import itertools
    import random

    from untitled3000.core.webview import host_label

    rng = random.Random(7)
    alphabet = "ab_0"
    names = {"".join(p) for n in range(1, 6) for p in itertools.product(alphabet, repeat=n)}
    names = {n for n in names if n[0].isalpha()}
    names |= {"abc", "abc_", "abc__", "a" * 63, "a" * 64, "xn__abc", "xn_abc", "sql_client"}
    names |= {
        rng.choice("abcxyz") + "".join(rng.choice("abc_19") for _ in range(rng.randint(0, 63)))
        for _ in range(3000)
    }
    labels: dict[str, str] = {}
    dns = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
    for name in names:
        label = host_label(name)
        assert dns.match(label), (name, label)
        assert labels.setdefault(label, name) == name, (name, labels[label], label)
    assert host_label("sql_client") == "sql-client"  # existing plugins keep their origin
    assert host_label("abc") != host_label("abc_")
