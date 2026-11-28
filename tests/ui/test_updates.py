"""Update notice, Help: Check for Updates… and What's new (the service is replaced, or
talks to the local fake GitHub: no network)."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import wx

from tests import fake_github
from tests.ui.conftest import pump
from untitled3000 import __version__
from untitled3000.core import semver
from untitled3000.services import update_check as uc
from untitled3000.services.update_check import CheckResult, UpdateState
from untitled3000.ui import updates
from untitled3000.ui.main_frame import SB_MESSAGE

V = semver.parse(__version__)
NEWER = f"{V.major}.{V.minor + 1}.0"
OLDER = "0.0.0" if __version__ != "0.0.0" else None


def release(tag: str) -> uc.Release:
    rel = uc.parse_release(
        {
            "tag_name": tag,
            "name": f"Untitled 3000 {tag}",
            "body": "### Added\n- A shiny thing.",
            "html_url": f"https://github.com/o/r/releases/tag/{tag}",
            "published_at": "2027-01-15T10:00:00Z",
            "assets": [
                {"name": f"untitled3000-{tag[1:]}-win-x64-setup.exe", "browser_download_url": "W"},
                {
                    "name": f"untitled3000-{tag[1:]}-linux-x86_64.AppImage",
                    "browser_download_url": "L",
                },
                {"name": f"untitled3000-{tag[1:]}-macos-arm64.dmg", "browser_download_url": "M"},
                {"name": f"untitled3000-{tag[1:]}-macos-x86_64.dmg", "browser_download_url": "M"},
            ],
        }
    )
    assert rel is not None
    return rel


class FakeChecker:
    def __init__(self, result: CheckResult) -> None:
        self.result = result
        self.calls = 0

    async def check(self, state: UpdateState) -> tuple[CheckResult, UpdateState]:
        self.calls += 1
        return self.result, replace(state, last_check=time.time(), etag='"e"')


@pytest.fixture
def notifier(u3k: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    n = u3k.app.updates
    shown: list[tuple[uc.Release, str]] = []
    opened: list[str] = []
    monkeypatch.setattr(
        updates, "show_release_dialog", lambda parent, rel, cur, repo: shown.append((rel, cur))
    )
    monkeypatch.setattr(updates, "open_url", opened.append)
    n.shown = shown  # type: ignore[attr-defined]
    n.opened = opened  # type: ignore[attr-defined]
    return n


def use(n: Any, monkeypatch: pytest.MonkeyPatch, result: CheckResult) -> FakeChecker:
    fake = FakeChecker(result)
    monkeypatch.setattr(n, "make_checker", lambda: fake)
    return fake


def status(frame: Any) -> str:
    return frame.status.GetStatusText(SB_MESSAGE)


def click_status(frame: Any) -> None:
    rect = frame.status.GetFieldRect(SB_MESSAGE)
    evt = wx.MouseEvent(wx.wxEVT_LEFT_UP)
    evt.SetPosition(rect.GetTopLeft() + wx.Point(5, 5))
    frame._on_status_click(evt)


def test_background_notice_once_per_version_and_click(
    u3k: Any, notifier: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rel = release(f"v{NEWER}")
    fake = use(notifier, monkeypatch, CheckResult("update", __version__, rel))
    notifier.background_check()
    assert pump(lambda: "is available" in status(u3k))
    assert status(u3k) == f"Untitled 3000 v{NEWER} is available — click for details"
    state = notifier.state
    assert state.last_notified == NEWER and state.etag == '"e"' and state.last_check is not None
    click_status(u3k)
    assert pump(lambda: notifier.shown == [(rel, __version__)])
    # only once per start
    notifier.background_check()
    assert fake.calls == 1
    # the next start (due again): the same version is not announced again
    notifier.auto_done = False
    notifier._store(replace(notifier.state, last_check=None))
    u3k.set_status_message("")
    notifier.background_check()
    assert pump(lambda: fake.calls == 2 and not notifier.checking)
    pump(lambda: False, timeout=0.1)
    assert status(u3k) == ""


def test_background_check_respects_interval_and_switch(
    u3k: Any, notifier: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = use(
        notifier, monkeypatch, CheckResult("current", __version__, release(f"v{__version__}"))
    )
    notifier._store(UpdateState(last_check=time.time() - 3600))  # 1 h ago: not due
    notifier.background_check()
    assert fake.calls == 0
    notifier.auto_done = False
    monkeypatch.setattr(
        notifier, "_setting", lambda key, default: False if key == "updates.check" else default
    )
    notifier._store(UpdateState())
    notifier.background_check()
    assert fake.calls == 0


def test_background_errors_stay_silent(
    u3k: Any, notifier: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = use(notifier, monkeypatch, CheckResult("error", __version__, error="timed out"))
    u3k.set_status_message("")
    notifier.background_check()
    assert pump(lambda: fake.calls == 1 and not notifier.checking)
    pump(lambda: False, timeout=0.1)
    assert status(u3k) == "" and notifier.state.last_check is not None


def test_manual_check_latest(u3k: Any, notifier: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    use(notifier, monkeypatch, CheckResult("current", __version__, release(f"v{__version__}")))
    assert u3k.run_command("help.check_for_updates")
    assert pump(lambda: "latest" in status(u3k))
    assert status(u3k) == f"You have the latest version ({__version__})"


def test_manual_check_update_opens_the_dialog(
    u3k: Any, notifier: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rel = release(f"v{NEWER}")
    use(notifier, monkeypatch, CheckResult("update", __version__, rel))
    notifier._store(UpdateState(last_check=time.time()))  # the interval does not matter
    assert u3k.run_command("help.check_for_updates")
    assert pump(lambda: notifier.shown == [(rel, __version__)])
    assert notifier.state.last_notified == NEWER


def test_manual_check_error(u3k: Any, notifier: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    use(notifier, monkeypatch, CheckResult("error", __version__, error="no route to host"))
    assert u3k.run_command("help.check_for_updates")
    assert pump(lambda: "Could not reach GitHub" in status(u3k))
    assert "no route to host" in status(u3k)


def test_manual_check_no_release(u3k: Any, notifier: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    use(notifier, monkeypatch, CheckResult("no_release", __version__))
    assert u3k.run_command("help.check_for_updates")
    assert pump(lambda: "No release information" in status(u3k))


def test_end_to_end_against_a_fake_github(
    u3k: Any, notifier: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real service through the AsyncRuntime: settings → request → notice → dialog."""
    with fake_github.serve() as github:
        github.routes[fake_github.LATEST] = fake_github.Route(
            body=fake_github.api_release(f"v{NEWER}"), etag='"e1"'
        )
        monkeypatch.setattr(uc, "API_BASE", github.base)
        settings = {"updates.repository": fake_github.REPO}
        monkeypatch.setattr(notifier, "_setting", lambda key, default: settings.get(key, default))
        notifier.background_check()
        assert pump(lambda: "is available" in status(u3k), timeout=10)
        assert github.requests[-1]["User-Agent"] == f"Untitled3000/{__version__}"
        assert notifier.state.etag == '"e1"' and notifier.state.last_notified == NEWER
        # the manual check sends the ETag and gets the cached release from the 304
        assert u3k.run_command("help.check_for_updates")
        assert pump(lambda: len(notifier.shown) == 1, timeout=10)
        assert github.requests[-1]["If-None-Match"] == '"e1"'
        assert notifier.shown[0][0].tag == f"v{NEWER}"


def test_update_dialog_content_and_buttons(u3k: Any, notifier: Any) -> None:
    rel = release(f"v{NEWER}")
    dlg = updates.UpdateDialog(u3k, rel, __version__, "o/r")
    try:
        assert dlg.heading.GetLabel() == f"Untitled 3000 v{NEWER} is available"
        assert f"You have v{__version__}, published 2027-01-15" in dlg.info.GetLabel()
        assert dlg.notes.GetValue() == "### Added\n- A shiny thing."
        assert dlg.asset is not None
        expected = {"win32": ".exe", "linux": ".AppImage", "darwin": ".dmg"}
        for plat, ext in expected.items():
            if updates.sys.platform.startswith(plat):
                assert dlg.asset.name.endswith(ext)
        assert dlg.download_url == dlg.asset.url
        assert dlg.page_url == f"https://github.com/o/r/releases/tag/v{NEWER}"
        dlg._open(dlg.download_url)
        dlg._open(dlg.page_url)
        assert notifier.opened == [dlg.asset.url, dlg.page_url]
    finally:
        dlg.Destroy()
    bare = replace(rel, assets=(), html_url="", body="")
    dlg = updates.UpdateDialog(u3k, bare, __version__, "o/r")
    try:
        assert dlg.asset is None and dlg.notes.GetValue() == "(no release notes)"
        assert dlg.download_url == dlg.page_url == f"https://github.com/o/r/releases/tag/v{NEWER}"
    finally:
        dlg.Destroy()


CHANGELOG = f"""# Changelog

## [Unreleased]

## [{__version__}] - 2027-01-15

- Shiny.

## [0.0.0] - 2026-01-01

- Ancient.
"""


def docs_page(frame: Any) -> Any:
    from untitled3000.ui.docs_viewer import DocsPage

    for i in range(frame.notebook.GetPageCount()):
        page = frame.notebook.GetPage(i)
        if isinstance(page, DocsPage):
            return page
    return None


@pytest.mark.skipif(OLDER is None, reason="needs a version above 0.0.0")
def test_whats_new_after_an_update(
    u3k: Any, notifier: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log = tmp_path / "CHANGELOG.md"
    log.write_text(CHANGELOG, encoding="utf-8")
    monkeypatch.setattr(updates, "changelog_path", lambda: log)
    notifier._store(UpdateState(last_seen=OLDER))
    notifier.note_running_version()
    assert status(u3k) == f"Updated to v{__version__} — click for what's new"
    assert notifier.state.last_seen == __version__
    click_status(u3k)
    assert pump(lambda: docs_page(u3k) is not None)
    page = docs_page(u3k)
    assert page.current[0] == log
    text = page.preview.doc_text
    assert f"## [{__version__}] - 2027-01-15" in text and "Shiny." in text
    assert "Ancient" not in text and "Unreleased" not in text
    # shown once: the next start says nothing
    u3k.set_status_message("")
    notifier.note_running_version()
    assert status(u3k) == ""


def test_first_install_shows_nothing(u3k: Any, notifier: Any) -> None:
    u3k.set_status_message("")
    notifier._store(UpdateState())
    notifier.note_running_version()
    assert status(u3k) == "" and notifier.state.last_seen == __version__


@pytest.mark.skipif(OLDER is None, reason="needs a version above 0.0.0")
def test_whats_new_notice_can_be_switched_off(
    u3k: Any, notifier: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        notifier,
        "_setting",
        lambda key, default: False if key == "help.show_whats_new" else default,
    )
    u3k.set_status_message("")
    notifier._store(UpdateState(last_seen=OLDER))
    notifier.note_running_version()
    assert status(u3k) == "" and notifier.state.last_seen == __version__


def test_whats_new_command(
    u3k: Any, notifier: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log = tmp_path / "CHANGELOG.md"
    monkeypatch.setattr(updates, "changelog_path", lambda: log)
    assert u3k.run_command("help.whats_new")
    assert "No changelog" in status(u3k) and docs_page(u3k) is None
    log.write_text(CHANGELOG, encoding="utf-8")
    assert u3k.run_command("help.whats_new")
    page = docs_page(u3k)
    assert page is not None and page.current[0] == log and page.preview.doc_text is None


def test_changelog_path_is_next_to_the_docs() -> None:
    from untitled3000.core.paths import docs_dir

    assert updates.changelog_path() == docs_dir().parent / "CHANGELOG.md"
