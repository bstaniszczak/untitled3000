"""Placement of bridge endpoints: loopback + ``~/.claude/ide`` for local targets, the WSL
probe (``$HOME``, networking mode, default gateway) and the transport decision for WSL."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from tests.wsl_helpers import need_distro

from untitled3000.core.claude_target import make_target
from untitled3000.platform import IS_WINDOWS
from untitled3000.services.claude_bridge.placement import (
    DefaultPlacer,
    PlacementError,
    WslFacts,
    env_key,
    parse_probe,
)

WSL_ROOT = "\\\\wsl.localhost\\Fake\\home\\me\\proj"


def test_local_target_uses_loopback_and_the_home_lock_dir(tmp_path: Path) -> None:
    t = make_target(tmp_path, "t")
    p = DefaultPlacer(home=tmp_path / "h", environ={}).place_now(t)
    assert p is not None
    assert (p.bind_host, p.connect_host) == ("127.0.0.1", "127.0.0.1")
    assert p.lock_dir == tmp_path / "h" / ".claude" / "ide"
    assert p.key == env_key(t) == ("windows" if IS_WINDOWS else "posix")


def test_claude_config_dir_moves_the_lock_dir(tmp_path: Path) -> None:
    t = make_target(tmp_path, "t")
    cfg = tmp_path / "cfg"
    p = DefaultPlacer(home=tmp_path / "h", environ={"CLAUDE_CONFIG_DIR": str(cfg)}).place_now(t)
    assert p is not None and p.lock_dir == cfg / "ide"


def test_test_hook_keeps_lock_files_out_of_the_real_homes(tmp_path: Path) -> None:
    env = {"U3K_CLAUDE_HOME": str(tmp_path / "ch"), "CLAUDE_CONFIG_DIR": "/elsewhere"}
    placer = DefaultPlacer(environ=env)
    p = placer.place_now(make_target(tmp_path, "t"))
    assert p is not None and p.lock_dir == tmp_path / "ch" / ".claude" / "ide"
    w = make_target(WSL_ROOT, "w", is_windows=True)
    placer._wsl["fake"] = WslFacts("/home/me", "mirrored", None)
    p = placer.place_now(w)
    assert p is not None and p.lock_dir == tmp_path / "ch" / "wsl" / "Fake" / ".claude" / "ide"


def test_parse_probe() -> None:
    f = parse_probe("/home/me\nnat\n0100A8C0\n")
    assert f == WslFacts("/home/me", "nat", "192.168.0.1")
    assert parse_probe("/root\r\n\r\n") == WslFacts("/root", None, None)
    assert parse_probe("/root\nmirrored\nzz\n").gateway is None


def test_wsl_placement_from_probed_facts() -> None:
    t = make_target(WSL_ROOT, "w", is_windows=True)
    placer = DefaultPlacer(environ={})
    assert placer.place_now(t) is None  # not probed yet: asynchronous
    placer._wsl["fake"] = WslFacts("/home/me", "nat", "172.20.0.1")
    p = placer.place_now(t)
    assert p is not None
    assert (p.key, p.bind_host, p.connect_host) == ("wsl:Fake", "172.20.0.1", "172.20.0.1")
    assert str(p.lock_dir) == "\\\\wsl.localhost\\Fake\\home\\me\\.claude\\ide"
    assert p.mapper.to_target(WSL_ROOT) == "/home/me/proj"
    placer._wsl["fake"] = WslFacts("/home/me", "mirrored", None)
    p = placer.place_now(t)
    assert p is not None and p.bind_host == "127.0.0.1"
    placer._wsl["fake"] = WslFacts("/home/me", "nat", None)
    with pytest.raises(PlacementError, match="host address is unknown"):
        placer.place_now(t)
    placer._wsl["fake"] = WslFacts("/home/me", "none", None)
    with pytest.raises(PlacementError, match="no networking"):
        placer.place_now(t)


@pytest.mark.wsl_integration
def test_real_wsl_probe() -> None:
    distro = need_distro()
    t = make_target(f"\\\\wsl.localhost\\{distro}\\tmp", "w")
    placer = DefaultPlacer()
    facts = asyncio.run(placer.probe(distro))
    assert facts.home.startswith("/")
    assert facts.networking_mode in (None, "nat", "mirrored", "virtioproxy", "none")
    try:
        p = asyncio.run(placer.place(t))
    except PlacementError:
        return  # e.g. NAT without a default route: reported to the user
    assert p.key == f"wsl:{distro}"
    assert p.bind_host not in ("0.0.0.0", "::")
