"""Plugin backends (API 1.2.0) in the real editor: the fixture plugin ``backend_demo``
(tests/plugin_fixtures/backend_demo) installed as a user plugin; its command awaits a request
to its backend process through ``ctx.run_async``; ``ctx.backend`` checks its arguments;
*Plugins: Restart Plugin Backend…*; reloading / disabling the plugin stops the process.

The service itself (protocol, crashes, timeouts, tree kill): tests/services/
test_plugin_backend.py."""

from __future__ import annotations

import sys
from typing import Any

import pytest

from tests.plugin_helpers import copy_fixture
from tests.ui.conftest import pump
from untitled3000.core.plugin_store import InstalledPlugin

MODULE = "u3k_plugins.backend_demo.main"
TIMEOUT = 30


@pytest.fixture
def demo(u3k: Any) -> Any:
    host = u3k.app.plugins
    host.start(defer=False)
    copy_fixture("backend_demo", u3k.app.paths.plugins_dir / "backend_demo")
    rec = host.add_user_plugin(InstalledPlugin("backend_demo"))
    assert rec.state == "inactive", rec.error
    yield host
    host.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


def test_command_round_trip_and_log(demo: Any, u3k: Any) -> None:
    assert u3k.run_command("backend_demo.echo", {"text": "zażółć"})
    mod = sys.modules[MODULE]
    assert pump(lambda: mod.RESULTS == [{"text": "zażółć"}], timeout=TIMEOUT)
    assert pump(lambda: "echo: {'text': 'zażółć'}" in u3k.status.GetStatusText(0), TIMEOUT)
    assert pump(lambda: "ready" in mod.STATES, timeout=TIMEOUT)
    assert mod.STATES[:2] == ["starting", "ready"]
    log = demo.log.text()
    assert "backend main: ready (Python" in log
    b = mod.BACKENDS[0]
    assert b.state == "ready" and b.running


def test_ctx_backend_checks_arguments(demo: Any, u3k: Any) -> None:
    assert demo.activate("backend_demo")
    rt = demo.records["backend_demo"].runtime
    same = rt.backend("main")
    assert same is sys.modules[MODULE].BACKENDS[0]  # one per plugin, name and project
    with pytest.raises(ValueError, match="declares module"):
        rt.backend("main", module="other")
    with pytest.raises(ValueError, match="env must be"):
        rt.backend("main", env="docker")
    with pytest.raises(ValueError, match="declares no backend"):
        rt.backend("other")
    other = rt.backend("other", module="backend.server")
    assert other is not same and other.state == "stopped"
    with pytest.raises(TypeError):
        rt.backend("other", module="backend.server", args="-v")


def test_reload_stops_the_backend_process(demo: Any, u3k: Any) -> None:
    from tests.services.test_plugin_backend import alive

    assert u3k.run_command("backend_demo.echo")
    mod = sys.modules[MODULE]
    assert pump(lambda: bool(mod.RESULTS), timeout=TIMEOUT)
    b = mod.BACKENDS[0]
    pid = b.pid
    assert pid is not None and alive(pid)
    assert demo.reload("backend_demo")
    assert b.closed
    assert pump(lambda: not alive(pid), timeout=10)
    (new,) = demo.backends.backends("backend_demo")  # the new activation asked again
    assert new is not b and new.state == "stopped"  # nothing runs before a request


def test_restart_backend_command(demo: Any, u3k: Any) -> None:
    assert u3k.run_command("plugins.restart_backend")
    assert "No plugin backend" in u3k.status.GetStatusText(0)
    assert u3k.run_command("backend_demo.echo")
    mod = sys.modules[MODULE]
    assert pump(lambda: bool(mod.RESULTS), timeout=TIMEOUT)
    b = mod.BACKENDS[0]
    pid = b.pid
    assert u3k.run_command("plugins.restart_backend", {"plugin": "backend_demo", "name": "main"})
    assert pump(lambda: b.pid != pid and b.state == "ready", timeout=TIMEOUT)


def test_shutdown_waits_for_the_processes(demo: Any, u3k: Any) -> None:
    from tests.services.test_plugin_backend import alive

    assert u3k.run_command("backend_demo.echo")
    mod = sys.modules[MODULE]
    assert pump(lambda: bool(mod.RESULTS), timeout=TIMEOUT)
    pid = mod.BACKENDS[0].pid
    demo.shutdown()  # the editor exits: plugins deactivated, backends stopped and waited for
    assert not alive(pid)
