"""The editor's plugin-secret service (``services/secrets.py``) over a fake OS store:
namespacing, the index of key names, the session memory, the fallback without a store
(one warning per session), forgetting, and that values never leak into logs, errors or
``repr``."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from tests.fake_secrets import FakeStore

from untitled3000.platform.secrets import SecretStoreError, UnavailableStore
from untitled3000.services.secrets import INDEX_FILE, SecretService

SECRET = "hunter2-s3cr3t"


def _service(tmp_path: Path, store: FakeStore | None = None) -> tuple[SecretService, FakeStore]:
    store = store if store is not None else FakeStore()
    warnings: list[tuple[str, str]] = []
    svc = SecretService(
        store, tmp_path / INDEX_FILE, on_unavailable=lambda p, r: warnings.append((p, r))
    )
    svc.warnings = warnings  # type: ignore[attr-defined]  # for the tests
    return svc, store


def _index(tmp_path: Path) -> object:
    return json.loads((tmp_path / INDEX_FILE).read_text(encoding="utf-8"))


def test_set_get_delete(tmp_path: Path) -> None:
    svc, store = _service(tmp_path)
    assert svc.get("jira", "token") is None
    assert svc.set("jira", "token", SECRET) is True
    assert store.items == {("untitled3000", "plugin/jira/token"): SECRET}
    assert svc.get("jira", "token") == SECRET
    assert svc.get("jira", "Token") is None  # case-sensitive
    assert svc.get("sql_client", "token") is None  # another plugin's namespace
    assert _index(tmp_path) == {"version": 1, "plugins": {"jira": ["token"]}}
    assert svc.delete("jira", "token") is True
    assert svc.delete("jira", "token") is False
    assert store.items == {}
    assert _index(tmp_path) == {"version": 1, "plugins": {}}


def test_keys_are_case_sensitive(tmp_path: Path) -> None:
    svc, store = _service(tmp_path)
    svc.set("jira", "Token", "upper")
    svc.set("jira", "token", "lower")
    assert (svc.get("jira", "Token"), svc.get("jira", "token")) == ("upper", "lower")
    assert svc.keys("jira") == ["Token", "token"]
    assert svc.delete("jira", "Token") is True
    assert svc.get("jira", "token") == "lower"
    assert svc.keys("jira") == ["token"]
    svc.set("jira", "Prod", "x")
    assert svc.forget_plugin("jira") == (2, [])  # the exact names
    assert store.items == {}


def test_index_holds_names_only(tmp_path: Path) -> None:
    svc, _ = _service(tmp_path)
    svc.set("jira", "token", SECRET)
    svc.set("sql_client", "prod", SECRET + "2")
    text = (tmp_path / INDEX_FILE).read_text(encoding="utf-8")
    assert SECRET not in text
    assert svc.saved() == {"jira": ["token"], "sql_client": ["prod"]}
    assert svc.keys("jira") == ["token"]
    # a new session reads the index back
    again, _ = _service(tmp_path)
    assert again.keys("sql_client") == ["prod"]


def test_bad_keys_and_values(tmp_path: Path) -> None:
    svc, store = _service(tmp_path)
    with pytest.raises(ValueError, match="key"):
        svc.get("jira", "a/b")
    with pytest.raises(ValueError, match="2560 bytes"):
        svc.set("jira", "big", "x" * 2561)
    with pytest.raises(ValueError, match="NUL"):
        svc.set("jira", "nul", "a\x00b")
    assert store.calls == []


def test_remember_false_keeps_the_value_in_memory(tmp_path: Path) -> None:
    svc, store = _service(tmp_path)
    svc.set("jira", "token", "old")
    assert svc.set("jira", "token", SECRET, remember=False) is False
    assert store.items == {}  # the stored value is gone: "don't remember"
    assert svc.keys("jira") == []
    assert svc.get("jira", "token") == SECRET  # this session
    assert _service(tmp_path)[0].get("jira", "token") is None  # the next one: nothing
    svc.set("jira", "token", "kept")  # remembering again replaces the memory
    assert svc.get("jira", "token") == "kept"
    assert store.items == {("untitled3000", "plugin/jira/token"): "kept"}


def test_unavailable_store_keeps_values_in_memory_and_warns_once(tmp_path: Path) -> None:
    svc, store = _service(tmp_path, FakeStore(unavailable="no Secret Service"))
    assert svc.available  # not checked yet
    assert svc.probe() == "no Secret Service"
    assert not svc.available
    assert svc.set("jira", "token", SECRET) is False
    assert svc.get("jira", "token") == SECRET
    svc.set("sql_client", "prod", "x")
    assert svc.delete("jira", "token") is True
    assert svc.get("jira", "token") is None
    assert svc.warnings == [("jira", "no Secret Service")]  # type: ignore[attr-defined]
    assert store.calls == []  # never called
    assert store.probes == 1  # checked once
    assert not (tmp_path / INDEX_FILE).exists()


def test_a_platform_without_a_store(tmp_path: Path) -> None:
    svc = SecretService(UnavailableStore("no credential store support on plan9"), tmp_path / "i")
    assert svc.probe() == "no credential store support on plan9"
    assert svc.set("jira", "token", SECRET) is False
    assert svc.get("jira", "token") == SECRET


def test_a_crashing_probe_means_unavailable(tmp_path: Path) -> None:
    store = FakeStore()

    def boom() -> str | None:
        raise OSError("libsecret-1.so.0: cannot open shared object file")

    store.probe = boom  # type: ignore[method-assign]
    svc, _ = _service(tmp_path, store)
    assert svc.probe() == "Fake Keychain failed (OSError)"


def test_forget_plugin(tmp_path: Path) -> None:
    svc, store = _service(tmp_path)
    svc.set("jira", "a", "1")
    svc.set("jira", "b", "2")
    svc.set("jira", "c", "3", remember=False)
    svc.set("vim", "x", "4")
    assert svc.forget_plugin("jira") == (2, [])
    assert svc.get("jira", "c") is None  # the session value too
    assert list(store.items) == [("untitled3000", "plugin/vim/x")]
    assert svc.saved() == {"vim": ["x"]}
    assert svc.forget_plugin("jira") == (0, [])


def test_forget_keeps_the_keys_it_could_not_delete(tmp_path: Path) -> None:
    svc, store = _service(tmp_path)
    svc.set("jira", "a", "1")
    svc.set("jira", "b", "2")
    store.fail = SecretStoreError("the keychain could not be unlocked")
    deleted, errors = svc.forget_plugin("jira")
    assert deleted == 1
    assert errors == ["the keychain could not be unlocked"]
    assert len(svc.keys("jira")) == 1


def test_a_failed_save_keeps_the_value_for_the_session(tmp_path: Path) -> None:
    svc, store = _service(tmp_path)
    store.fail = SecretStoreError("the user cancelled")
    with pytest.raises(SecretStoreError, match="cancelled"):
        svc.set("jira", "token", SECRET)
    assert svc.get("jira", "token") == SECRET
    assert svc.keys("jira") == []


def test_secrets_never_leak(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    svc, store = _service(tmp_path)
    svc.set("jira", "token", SECRET)
    svc.set("jira", "session", SECRET, remember=False)
    # an unexpected exception of the store that quotes the value is replaced
    store.fail = TypeError(f"wrong type: {SECRET!r}")
    with pytest.raises(SecretStoreError) as e:
        svc.set("jira", "other", SECRET)
    assert SECRET not in str(e.value)
    assert e.value.__cause__ is None and e.value.__suppress_context__
    store.fail = RuntimeError(SECRET)
    with pytest.raises(SecretStoreError) as e2:
        svc.get("jira", "fresh")
    assert SECRET not in str(e2.value)
    assert SECRET not in repr(svc)
    assert SECRET not in caplog.text
    assert SECRET not in (tmp_path / INDEX_FILE).read_text(encoding="utf-8")
