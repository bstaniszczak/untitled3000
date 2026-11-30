"""``ctx.secrets`` (Plugin API 1.2.0) without windows: the editor's :class:`api.Secrets`
(``ui/plugins/secrets.py``) over a fake store, with the password dialog replaced by a
function. Runs the coroutines on their own asyncio loop; the "GUI thread" dispatcher runs
callbacks at once. The dialog itself and the commands are covered by GUI tests
(``test_plugin_secrets_ui.py``)."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Hashable
from pathlib import Path
from typing import Any

import pytest

from tests.fake_secrets import FakeStore
from untitled3000 import api
from untitled3000.platform.secrets import SecretStoreError
from untitled3000.services.secrets import INDEX_FILE, SecretService
from untitled3000.ui.plugins.secrets import PluginSecrets, SecretRequest

SECRET = "hunter2-s3cr3t"


class NowDispatcher:
    """Runs posted callbacks at once (on the caller's thread), remembering that thread."""

    def __init__(self) -> None:
        self.threads: list[int] = []

    def post(self, fn: Callable[[], None]) -> None:
        self.threads.append(threading.get_ident())
        fn()

    def post_latest(self, key: Hashable, fn: Callable[[], None]) -> None:
        self.post(fn)

    def call_later(self, delay: float, fn: Callable[[], None]) -> Any:
        raise NotImplementedError

    def is_gui_thread(self) -> bool:
        return True


class Setup:
    def __init__(self, tmp_path: Path, store: FakeStore | None = None) -> None:
        self.store = store if store is not None else FakeStore()
        self.service = SecretService(self.store, tmp_path / INDEX_FILE)
        self.dispatcher = NowDispatcher()
        self.answers: list[tuple[str, bool] | None] = []
        self.requests: list[SecretRequest] = []
        self.stopped = False

    def ask(self, request: SecretRequest) -> tuple[str, bool] | None:
        self.requests.append(request)
        return self.answers.pop(0)

    def secrets(self, plugin: str = "jira") -> PluginSecrets:
        return PluginSecrets(
            plugin,
            self.service,
            self.dispatcher,
            ask=self.ask,
            stopped=lambda: self.stopped,
            title="Jira",
        )


def run(coro: Any) -> Any:
    return asyncio.run(coro)


@pytest.fixture
def s(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def test_is_an_api_secrets(s: Setup) -> None:
    sec = s.secrets()
    assert isinstance(sec, api.Secrets)
    assert sec.available
    assert api.Secrets is api.secrets.Secrets
    assert issubclass(api.SecretsError, RuntimeError)


def test_get_set_delete(s: Setup) -> None:
    sec = s.secrets()

    async def flow() -> list[Any]:
        out: list[Any] = [await sec.get("token")]
        await sec.set("token", SECRET)
        out.append(await sec.get("token"))
        out.append(await sec.get("Token"))  # case-sensitive
        out.append(await s.secrets("vim").get("token"))  # another plugin sees nothing
        out.append(await sec.delete("token"))
        out.append(await sec.get("token"))
        return out

    assert run(flow()) == [None, SECRET, None, None, True, None]


def test_the_store_is_never_called_on_the_loop_thread(s: Setup) -> None:
    sec = s.secrets()
    loop_threads: set[int] = set()

    async def flow() -> None:
        loop_threads.add(threading.get_ident())
        await sec.set("token", SECRET)
        await sec.get("token")
        await sec.delete("token")

    run(flow())
    assert s.store.threads
    assert not (s.store.threads & loop_threads)


def test_bad_arguments_raise_at_once(s: Setup) -> None:
    sec = s.secrets()
    with pytest.raises(ValueError, match="key"):
        run(sec.get("a b"))
    with pytest.raises(ValueError, match="2560"):
        run(sec.set("token", "x" * 3000))
    with pytest.raises(ValueError):
        run(sec.set("token", 42))  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        run(sec.prompt("token", None))  # type: ignore[arg-type]
    assert s.store.calls == []


def test_store_failures_are_secrets_errors(s: Setup) -> None:
    sec = s.secrets()
    s.store.fail = SecretStoreError("the keychain could not be unlocked")
    with pytest.raises(api.SecretsError, match="unlocked") as e:
        run(sec.get("token"))
    assert e.value.__cause__ is None


def test_prompt_remember(s: Setup) -> None:
    sec = s.secrets()
    s.answers.append((SECRET, True))
    assert run(sec.prompt("db.prod", "Password for prod", message="Server db1")) == SECRET
    req = s.requests[0]
    assert req == SecretRequest(
        "Jira", "db.prod", "Password for prod", "Server db1", True, True, req.note
    )
    assert "Fake Keychain" in req.note
    assert s.store.items == {("untitled3000", "plugin/jira/db.prod"): SECRET}
    assert s.service.keys("jira") == ["db.prod"]


def test_prompt_without_remember_keeps_it_for_the_session(s: Setup) -> None:
    sec = s.secrets()
    run(sec.set("token", "old"))
    s.answers.append((SECRET, False))
    assert run(sec.prompt("token", "Jira token", remember=False)) == SECRET
    assert s.requests[0].remember is False
    assert s.store.items == {}  # the old stored value is gone
    assert run(sec.get("token")) == SECRET


def test_prompt_cancelled(s: Setup) -> None:
    sec = s.secrets()
    run(sec.set("token", "old"))
    s.answers.append(None)
    assert run(sec.prompt("token", "Jira token")) is None
    assert run(sec.get("token")) == "old"  # nothing changed


def test_prompt_after_the_plugin_stopped(s: Setup) -> None:
    sec = s.secrets()
    s.stopped = True
    assert run(sec.prompt("token", "Jira token")) is None
    assert s.requests == []  # no dialog


def test_prompt_dialog_failure_reaches_the_plugin(s: Setup) -> None:
    def broken(request: SecretRequest) -> tuple[str, bool] | None:
        raise RuntimeError("no window")

    sec = PluginSecrets("jira", s.service, s.dispatcher, ask=broken)
    with pytest.raises(RuntimeError, match="no window"):
        run(sec.prompt("token", "Jira token"))


def test_prompt_without_a_store(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakeStore(unavailable="no Secret Service"))
    sec = s.secrets()
    s.answers.append((SECRET, True))  # the dialog's box is disabled; True is ignored
    assert run(sec.prompt("token", "Jira token")) == SECRET
    req = s.requests[0]
    assert req.can_remember is False
    assert "no Secret Service" in req.note
    assert not sec.available
    assert run(sec.get("token")) == SECRET  # memory


def test_secrets_never_leak(s: Setup, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    sec = s.secrets()
    s.answers.append((SECRET, True))
    run(sec.prompt("token", "Jira token"))
    run(sec.set("other", SECRET))
    s.store.fail = TypeError(SECRET)
    with pytest.raises(api.SecretsError) as e:
        run(sec.set("third", SECRET))
    assert SECRET not in str(e.value)
    assert SECRET not in repr(sec)
    assert SECRET not in repr(s.requests)
    assert SECRET not in caplog.text
