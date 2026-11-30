"""claude.enabled and the Claude Code installation check: the decision, where the check
looks (the terminal's own profile and target) and its status bar text
(core/claude_presence.py; the plain cases are vectors in tests/vectors/claude_presence)."""

from __future__ import annotations

from pathlib import Path

import pytest

from untitled3000.core import jsonc
from untitled3000.core.claude_presence import (
    FOUND_STATES,
    Detection,
    Site,
    claude_site,
    describe,
    is_visible,
    parse_enabled,
)
from untitled3000.core.paths import package_data_dir
from untitled3000.core.terminal_profiles import Profile, parse_profiles
from untitled3000.platform import IS_WINDOWS

WSL_ROOT = Path(r"\\wsl.localhost\Ubuntu-22.04\home\me\proj")
WIN_ROOT = Path(r"D:\work\proj")


def _defaults() -> dict[str, Profile]:
    text = (package_data_dir() / "default_settings.jsonc").read_text(encoding="utf-8")
    tree = jsonc.loads(text)
    assert tree["claude"]["enabled"] == "auto"  # the shipped default
    profiles, errors = parse_profiles(tree["terminal"]["profiles"])
    assert errors == []
    return profiles


def _site(root: Path | None, **kw: object) -> Site:
    args: dict[str, object] = {
        "project_root": root,
        "project": None,
        "user_profile": "claude",
        "env": {},
        "home": Path.home(),
    }
    args.update(kw)
    profiles = args.pop("profiles", None) or _defaults()
    return claude_site(profiles, **args)  # type: ignore[arg-type]


def test_running_shows_it_unless_false() -> None:
    for found in FOUND_STATES:
        assert is_visible("auto", found, running=True)  # type: ignore[arg-type]
        assert is_visible(True, found, running=True)  # type: ignore[arg-type]
        assert not is_visible(False, found, running=True)  # type: ignore[arg-type]


def test_only_a_missing_claude_hides_auto() -> None:
    assert [is_visible("auto", f, False) for f in FOUND_STATES] == [True, False, True]
    assert parse_enabled("auto") == "auto" and parse_enabled(True) is True


def test_default_profile_on_the_host() -> None:
    plat = "windows" if IS_WINDOWS else "linux"
    site = _site(Path.home(), platform=plat)
    assert site == Site("host", ("claude",), profile_id="claude")
    assert site.key == ("host", "", "claude", "claude")


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows / WSL paths")
def test_a_project_inside_wsl_checks_its_own_distribution() -> None:
    site = _site(WSL_ROOT)
    assert site == Site("wsl", ("claude",), distro="Ubuntu-22.04", profile_id="claude")


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows / WSL paths")
def test_run_in_overrides_where_it_looks() -> None:
    profiles = {
        "claude": Profile("claude", "C", "claude", ("claude",), run_in="windows"),
        "deb": Profile("deb", "C", "claude", ("claude",), run_in="wsl", distro="Debian"),
        "broken": Profile("broken", "C", "claude", ("claude",), run_in="wsl"),
    }
    assert _site(WSL_ROOT, profiles=profiles).kind == "host"  # the Windows claude
    inside = _site(WIN_ROOT, profiles=profiles, user_profile="deb")
    assert (inside.kind, inside.distro) == ("wsl", "Debian")
    broken = _site(WIN_ROOT, profiles=profiles, user_profile="broken")
    assert broken.kind == "none" and "needs a distro" in broken.reason


def test_no_project_looks_from_the_home_folder() -> None:
    plat = "windows" if IS_WINDOWS else "linux"
    assert _site(None, platform=plat).kind == "host"


# == the status bar text ======================================================================
HOST = Site("host", ("claude",), profile_id="claude")
WSL = Site("wsl", ("claude",), distro="Ubuntu", profile_id="claude")


def test_describe_found() -> None:
    assert describe(Detection(HOST, "found", path="/usr/bin/claude")) == (
        "Claude Code found: /usr/bin/claude"
    )
    assert describe(Detection(WSL, "found", path="/home/me/.local/bin/claude")) == (
        "Claude Code found in Ubuntu: /home/me/.local/bin/claude"
    )


def test_describe_missing_gives_the_terminals_install_hint() -> None:
    assert describe(Detection(HOST, "missing")) == (
        "Claude Code not found: claude is not on PATH — install Claude Code "
        "(https://docs.claude.com/claude-code) or set the profile's command "
        "(terminal.profiles.claude.command)"
    )
    text = describe(Detection(WSL, "missing", detail="claude is not installed in Ubuntu"))
    assert text == (
        "Claude Code not found: claude is not installed in Ubuntu — install it in Ubuntu "
        "(npm install -g @anthropic-ai/claude-code, or the native installer)"
    )
    none = Site("none", reason="no Claude Code terminal profile (setting terminal.profiles)")
    assert describe(Detection(none, "missing", detail=none.reason)) == (
        "Claude Code cannot start here: no Claude Code terminal profile (setting terminal.profiles)"
    )


def test_describe_unknown_and_the_setting() -> None:
    assert describe(Detection(WSL, "unknown", detail="wsl.exe did not answer in 60 s")) == (
        "Could not check for Claude Code: wsl.exe did not answer in 60 s"
    )
    assert describe(Detection(HOST, "missing"), True).endswith(
        "(claude.enabled is true: the Claude integration stays shown)"
    )
    assert describe(Detection(HOST, "found", path="/c"), True) == "Claude Code found: /c"
    assert describe(Detection(HOST, "found", path="/c"), False) == (
        "Claude Code found: /c (claude.enabled is false: the Claude integration stays hidden)"
    )
