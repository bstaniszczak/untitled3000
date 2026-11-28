"""Integration tests against the real servers in the environment (basedpyright, ruff).

Skipped when an executable is missing; deselect with ``-m "not lsp_integration"``.
One manager (both servers, as configured by default) is shared by the whole module to keep
it fast (~2 s, mostly basedpyright's first analysis).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from lsp_helpers import Recorder

from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.services.lsp import types as T
from untitled3000.services.lsp.events import DiagnosticsEvent, ServerStateEvent
from untitled3000.services.lsp.manager import LspManager
from untitled3000.services.lsp.servers import resolve_command, specs_from_settings
from untitled3000.services.lsp.uris import path_to_uri

pytestmark = pytest.mark.lsp_integration

TIMEOUT = 30
SOURCE = """\
import os


def żółw(x: int) -> int:
    return x + undefined_name


print(os.path.join("a", 'b'))
żółw(1)
"""
SERVERS = {
    "basedpyright": {"command": ["basedpyright-langserver", "--stdio"], "languages": ["python"]},
    "ruff": {
        "command": ["ruff", "server"],
        "languages": ["python"],
        "disabled_features": ["hover"],
    },
}


def _available(root: Path) -> list[str]:
    return [n for n, s in SERVERS.items() if resolve_command(s["command"], root) is not None]


class Env:
    def __init__(self, manager: LspManager, recorder: Recorder, uri: str, names: list[str]):
        self.m = manager
        self.rec = recorder
        self.uri = uri
        self.names = names

    def need(self, name: str) -> None:
        if name not in self.names:
            pytest.skip(f"{name} not installed")

    def diagnostics(self, server: str) -> DiagnosticsEvent:
        return self.rec.wait(
            DiagnosticsEvent, lambda e: e.server == server and bool(e.diagnostics), TIMEOUT
        )


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Env]:
    root = tmp_path_factory.mktemp("proj")
    names = _available(root)
    if not names:
        pytest.skip("no language server installed")
    f = root / "a.py"
    f.write_text(SOURCE, encoding="utf-8")
    rt = AsyncRuntime("lsp-real").start()
    rec = Recorder()
    specs = specs_from_settings({n: SERVERS[n] for n in names})
    m = LspManager(rt, root, specs, rec)
    uri = path_to_uri(f)
    m.open(uri, "python", SOURCE)
    yield Env(m, rec, uri, names)
    m.stop().result(TIMEOUT)
    rt.shutdown()


def p(line: int, ch: int) -> T.Position:
    return {"line": line, "character": ch}


def test_servers_start_and_negotiate(env: Env) -> None:
    for name in env.names:
        env.rec.wait(
            ServerStateEvent, lambda e, n=name: e.server == n and e.state == "running", TIMEOUT
        )
    clients = {n: env.m._servers[n].client for n in env.names}  # pyright: ignore[reportPrivateUsage]
    if "basedpyright" in clients:
        assert clients["basedpyright"] is not None
        assert clients["basedpyright"].encoding == "utf-16"
    if "ruff" in clients:
        assert clients["ruff"] is not None
        assert clients["ruff"].encoding == "utf-8"


def test_basedpyright_diagnostics_hover_definition_completion(env: Env) -> None:
    env.need("basedpyright")
    ev = env.diagnostics("basedpyright")
    undefined = [d for d in ev.diagnostics if d.get("code") == "reportUndefinedVariable"]
    assert undefined and undefined[0]["range"]["start"] == p(4, 15)
    # Hover on the call "żółw(1)": the range is in UTF-8 bytes ("żółw" = 7 bytes).
    h = env.m.hover(env.uri, p(8, 2)).result(TIMEOUT)
    assert h is not None and "żółw" in str(h["contents"])
    assert h.get("range") == {"start": p(8, 0), "end": p(8, 7)}
    locs = env.m.definition(env.uri, p(8, 2)).result(TIMEOUT)
    assert locs == [{"uri": env.uri, "range": {"start": p(3, 4), "end": p(3, 11)}}]
    lst = env.m.completion(env.uri, p(7, 9)).result(TIMEOUT)  # after "os."
    assert lst is not None
    labels = {it["label"] for it in lst["items"]}
    assert "path" in labels
    item = next(it for it in lst["items"] if it["label"] == "path")
    resolved = env.m.completion_resolve(item).result(TIMEOUT)
    assert resolved["label"] == "path"


def test_ruff_diagnostics_formatting_code_actions(env: Env) -> None:
    env.need("ruff")
    ev = env.diagnostics("ruff")
    assert "F821" in {d.get("code") for d in ev.diagnostics}
    edits = env.m.formatting(env.uri, {"tabSize": 4, "insertSpaces": True}).result(TIMEOUT)
    assert edits and any('"b"' in e["newText"] for e in edits)
    rng: T.Range = {"start": p(4, 15), "end": p(4, 29)}
    actions = env.m.code_actions(env.uri, rng).result(TIMEOUT)
    assert any("noqa" in a["title"].lower() or "ignore" in a["title"].lower() for a in actions)


def test_edits_are_seen_by_both_servers(env: Env) -> None:
    before = len(env.rec.of(DiagnosticsEvent))
    # Define the missing name above the function: "undefined_name = 1\n".
    env.m.change(env.uri, 1, 0, "", "undefined_name = 1\n")
    for name in env.names:
        env.rec.wait(
            DiagnosticsEvent,
            lambda e, n=name: (
                e.server == n
                and env.rec.events.index(e) >= before
                and not any(
                    d.get("code") in ("F821", "reportUndefinedVariable") for d in e.diagnostics
                )
            ),
            TIMEOUT,
        )
