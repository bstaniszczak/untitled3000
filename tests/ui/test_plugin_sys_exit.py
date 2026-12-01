"""``sys.exit()`` in plugin code never ends the editor: the runtime's guard (commands,
callbacks) and ``run_async`` turn it into an ordinary error in the Plugins log."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.ui.conftest import pump

pytestmark = pytest.mark.gui


@pytest.fixture
def plugin(u3k: Any, tmp_path: Path) -> Iterator[Any]:
    from untitled3000.ui.plugins.host import PluginRecord
    from untitled3000.ui.plugins.wx_api import PluginRuntime

    rec = PluginRecord("quitter", tmp_path / "quitter", builtin=False)
    rt = rec.runtime = PluginRuntime(u3k.app.plugins, rec)
    yield rt
    rt.dispose()


def test_sys_exit_in_a_callback_is_logged_not_obeyed(u3k: Any, plugin: Any) -> None:
    assert plugin.guard("a command", lambda: sys.exit(3)) is None
    text = u3k.app.plugins.log.text()
    assert "a command failed" in text and "sys.exit(3)" in text


def test_sys_exit_in_a_background_task_is_an_error(u3k: Any, plugin: Any) -> None:
    errors: list[BaseException] = []

    async def work() -> None:
        sys.exit("bye")

    plugin.run_async(work(), on_error=errors.append)
    plugin.run_async(lambda: sys.exit(4), on_error=errors.append)  # in a worker thread
    assert pump(lambda: len(errors) == 2, timeout=10)
    assert all(isinstance(e, RuntimeError) and "sys.exit" in str(e) for e in errors)
    assert u3k.app.runtime.loop.is_running()  # the async runtime survived
