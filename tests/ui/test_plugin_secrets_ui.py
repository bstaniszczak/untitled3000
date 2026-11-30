"""``ctx.secrets`` (Plugin API 1.2.0) in the real editor: through a plugin's runtime (the
built-in ``line_tools`` plugin's ``ctx``), the password dialog (replaced through
``ui/dialogs.py``), the warning without a store, *Plugins: Forget Saved Secrets…* and the
question after an uninstall. The OS store is always a fake (``tests/fake_secrets.py``)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from tests.fake_secrets import FakeStore
from tests.ui.conftest import pump
from untitled3000 import api
from untitled3000.services.secrets import INDEX_FILE, SecretService

SECRET = "hunter2-s3cr3t"


def status(frame: Any) -> str:
    return frame.status.GetStatusText(0)


@pytest.fixture
def store() -> FakeStore:
    return FakeStore()


@pytest.fixture
def host(u3k: Any, store: FakeStore, tmp_path: Path) -> Any:
    from untitled3000.ui.plugins import secrets as plugin_secrets

    h = u3k.app.plugins
    real = plugin_secrets.make_service(h)  # its warning callback, a fake store
    h._secrets = SecretService(store, tmp_path / INDEX_FILE, on_unavailable=real.on_unavailable)
    h.start(defer=False)
    yield h
    h.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


@pytest.fixture
def rt(host: Any) -> Any:
    assert host.activate("line_tools")
    return host.records["line_tools"].runtime


def _await(rt: Any, coro: Any) -> list[Any]:
    out: list[Any] = []
    rt.run_async(coro, on_done=out.append, on_error=out.append)
    assert pump(lambda: bool(out), timeout=5)
    return out


def test_ctx_secrets_round_trip(rt: Any, store: FakeStore) -> None:
    sec = rt.secrets
    assert isinstance(sec, api.Secrets)
    assert rt.secrets is sec

    async def flow() -> Any:
        await sec.set("token", SECRET)
        return await sec.get("token")

    assert _await(rt, flow()) == [SECRET]
    assert store.items == {("untitled3000", "plugin/line_tools/token"): SECRET}


def test_prompt_uses_the_dialog(rt: Any, store: FakeStore, monkeypatch: pytest.MonkeyPatch) -> None:
    from untitled3000.ui import dialogs

    asked: list[dict[str, Any]] = []

    def fake_ask(parent: Any, title: str, message: str, **kw: Any) -> tuple[str, bool]:
        asked.append({"title": title, "message": message, **kw})
        return SECRET, True

    monkeypatch.setattr(dialogs, "ask_secret", fake_ask)
    assert _await(rt, rt.secrets.prompt("token", "Token please", message="for X")) == [SECRET]
    assert asked[0]["title"] == "Token please"
    assert asked[0]["can_remember"] is True
    assert asked[0]["plugin"] == rt.record.title
    assert store.items


def test_no_store_warns_once(
    u3k: Any, rt: Any, host: Any, store: FakeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.unavailable = "no Secret Service"
    sec = rt.secrets

    async def flow() -> Any:
        await sec.set("a", SECRET)
        await sec.set("b", SECRET)
        return await sec.get("a")

    assert _await(rt, flow()) == [SECRET]
    assert pump(lambda: "No system keychain" in status(u3k))
    warnings = [e for e in host.log.for_plugin("line_tools") if "No system keychain" in e.message]
    assert len(warnings) == 1
    assert SECRET not in host.log.text()


def test_forget_saved_secrets_command(
    u3k: Any, host: Any, store: FakeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.ui import dialogs

    host.secrets.set("line_tools", "a", "1")
    host.secrets.set("gone_plugin", "b", "2")
    questions: list[str] = []
    monkeypatch.setattr(
        dialogs, "confirm", lambda parent, msg, action: questions.append(msg) or True
    )
    shown: list[list[tuple[str, str]]] = []

    def fake_show(items: Any, on_select: Any, **_kw: Any) -> None:
        shown.append([(it.text, it.hint) for it in items])
        on_select(items[1])

    u3k.quick_panel().show = fake_show
    assert u3k.run_command("plugins.forget_secrets")
    assert pump(lambda: bool(shown) and host.secrets.keys("line_tools") == [])
    assert shown[0][0] == ("gone_plugin (not installed)", "1 saved secret")
    assert "  • a" in questions[0]
    assert list(store.items) == [("untitled3000", "plugin/gone_plugin/b")]
    assert pump(lambda: status(u3k).startswith("Forgot 1 secret"))


def test_forget_asks_and_can_be_declined(
    u3k: Any, host: Any, store: FakeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.ui import dialogs

    host.secrets.set("line_tools", "a", "1")
    asked: list[str] = []
    monkeypatch.setattr(dialogs, "confirm", lambda parent, msg, action: asked.append(msg) or False)
    assert u3k.run_command("plugins.forget_secrets", {"name": "line_tools"})
    assert pump(lambda: bool(asked))
    assert host.secrets.keys("line_tools") == ["a"]


def test_after_uninstall_offers_to_forget(
    u3k: Any, host: Any, store: FakeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.ui import dialogs
    from untitled3000.ui.plugins.secrets import offer_forget_after_uninstall

    host.secrets.set("old_plugin", "token", "1")
    asked: list[tuple[str, str]] = []
    monkeypatch.setattr(
        dialogs, "confirm", lambda parent, msg, action: asked.append((msg, action)) or True
    )
    offer_forget_after_uninstall(host, "nothing_saved", "Nothing")
    offer_forget_after_uninstall(host, "old_plugin", "Old Plugin")
    assert pump(lambda: host.secrets.keys("old_plugin") == [])
    assert len(asked) == 1
    assert asked[0][0].startswith("Also remove the plugin's saved secrets?")
    assert asked[0][1] == "Remove Secrets"
    assert store.items == {}


def _modal_dialog() -> Any:
    import wx

    return next(w for w in wx.GetTopLevelWindows() if isinstance(w, wx.Dialog) and w.IsModal())


def _child(dlg: Any, kind: type) -> Any:
    return next(c for c in dlg.GetChildren() if isinstance(c, kind))


@pytest.mark.parametrize("ok", [True, False])
def test_password_dialog(u3k: Any, ok: bool) -> None:
    """The real dialog: masked field, the check box, OK / Cancel (answered by a timer)."""
    import wx

    from untitled3000.ui import dialogs

    seen: dict[str, Any] = {}

    def answer() -> None:
        dlg = _modal_dialog()
        field = _child(dlg, wx.TextCtrl)
        box = _child(dlg, wx.CheckBox)
        seen.update(
            title=dlg.GetTitle(),
            masked=bool(field.GetWindowStyle() & wx.TE_PASSWORD),
            checked=box.GetValue(),
            enabled=box.IsEnabled(),
            labels=[c.GetLabel() for c in dlg.GetChildren() if isinstance(c, wx.StaticText)],
        )
        field.SetValue(SECRET)
        box.SetValue(False)
        dlg.EndModal(wx.ID_OK if ok else wx.ID_CANCEL)

    wx.CallLater(100, answer)
    got = dialogs.ask_secret(
        u3k,
        "Password for prod",
        "Server db1",
        plugin="SQL Client",
        remember=True,
        can_remember=True,
        note="Saved in Fake Keychain.",
    )
    assert got == ((SECRET, False) if ok else None)
    assert seen["title"] == "Password for prod"
    assert seen["masked"] and seen["checked"] and seen["enabled"]
    assert "The plugin SQL Client asks:" in seen["labels"]
    assert "Server db1" in seen["labels"]


def test_password_dialog_without_a_store(u3k: Any) -> None:
    import wx

    from untitled3000.ui import dialogs

    seen: dict[str, Any] = {}

    def answer() -> None:
        dlg = _modal_dialog()
        box = _child(dlg, wx.CheckBox)
        seen.update(checked=box.GetValue(), enabled=box.IsEnabled())
        dlg.EndModal(wx.ID_OK)

    wx.CallLater(100, answer)
    got = dialogs.ask_secret(
        u3k, "T", "", plugin="P", remember=True, can_remember=False, note="No system keychain"
    )
    assert got == ("", False)
    assert seen == {"checked": False, "enabled": False}
