"""Placement of bridge endpoints: loopback + ``~/.claude/ide`` for local targets; for WSL
targets the detected network (``services/wsl_env.py``) decides address and lock dir."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from tests.fake_claude import FakeEnvironment
from tests.wsl_helpers import need_distro

from untitled3000.core.claude_target import make_target
from untitled3000.core.wsl_env import WslNetwork
from untitled3000.platform import IS_WINDOWS
from untitled3000.services.claude_bridge.placement import DefaultPlacer, PlacementError, env_key

WSL_ROOT = "\\\\wsl.localhost\\Fake\\home\\me\\proj"


def placer_for(net: WslNetwork, **kw: Any) -> tuple[DefaultPlacer, FakeEnvironment]:
    env = FakeEnvironment(net)
    return DefaultPlacer(environment=env, **kw), env  # type: ignore[arg-type]


def test_local_target_uses_loopback_and_the_home_lock_dir(tmp_path: Path) -> None:
    t = make_target(tmp_path, "t")
    p = DefaultPlacer(home=tmp_path / "h", environ={}).place_now(t)
    assert p is not None
    assert (p.bind_host, p.connect_host, p.check_from) == ("127.0.0.1", "127.0.0.1", None)
    assert p.lock_dir == tmp_path / "h" / ".claude" / "ide"
    assert p.key == env_key(t) == ("windows" if IS_WINDOWS else "posix")


def test_claude_config_dir_does_not_move_the_lock_dir(tmp_path: Path) -> None:
    # claude scans ~/.claude/ide also when CLAUDE_CONFIG_DIR is set (verified, 2.1.332)
    t = make_target(tmp_path, "t")
    env = {"CLAUDE_CONFIG_DIR": str(tmp_path / "cfg")}
    p = DefaultPlacer(home=tmp_path / "h", environ=env).place_now(t)
    assert p is not None and p.lock_dir == tmp_path / "h" / ".claude" / "ide"


def test_test_hook_keeps_lock_files_out_of_the_real_homes(tmp_path: Path) -> None:
    placer, _env = placer_for(
        WslNetwork("Fake", home="/home/me", mode="mirrored"),
        environ={"U3K_CLAUDE_HOME": str(tmp_path / "ch")},
    )
    p = placer.place_now(make_target(tmp_path, "t"))
    assert p is not None and p.lock_dir == tmp_path / "ch" / ".claude" / "ide"
    p = asyncio.run(placer.place(make_target(WSL_ROOT, "w", is_windows=True)))
    assert p.lock_dir == tmp_path / "ch" / "wsl" / "Fake" / ".claude" / "ide"


def test_wsl_nat_binds_the_host_address_and_checks_it() -> None:
    net = WslNetwork("Fake", home="/home/me", mode="nat", gateway="172.20.0.1")
    placer, env = placer_for(net, environ={})
    t = make_target(WSL_ROOT, "w", is_windows=True)
    assert placer.place_now(t) is None  # not detected yet: asynchronous
    p = asyncio.run(placer.place(t))
    assert env.detected == [("Fake", True)]  # boots the distribution (its claude starts)
    assert (p.key, p.bind_host, p.connect_host) == ("wsl:Fake", "172.20.0.1", "172.20.0.1")
    assert p.check_from == "Fake"
    assert str(p.lock_dir) == "\\\\wsl.localhost\\Fake\\home\\me\\.claude\\ide"
    assert p.mapper.to_target(WSL_ROOT) == "/home/me/proj"
    again = placer.place_now(make_target(WSL_ROOT, "w2", is_windows=True))  # from the cache
    assert again is not None and again.bind_host == "172.20.0.1"


def test_wsl_mirrored_uses_loopback() -> None:
    placer, _env = placer_for(WslNetwork("Fake", home="/home/me", mode="mirrored"), environ={})
    p = asyncio.run(placer.place(make_target(WSL_ROOT, "w", is_windows=True)))
    assert (p.bind_host, p.connect_host, p.check_from) == ("127.0.0.1", "127.0.0.1", None)


@pytest.mark.parametrize(
    ("net", "reason"),
    [
        (WslNetwork("Fake", error="the distribution is not running"), "not running"),
        (WslNetwork("Fake", home="/home/me", mode="nat"), "host address is unknown"),
        (WslNetwork("Fake", home="/home/me", mode="none"), "no networking"),
        (
            WslNetwork("Fake", home="/h", mode="nat", gateway="10.0.0.1", gateway_is_local=False),
            "not an address of this Windows machine",
        ),
    ],
)
def test_unreachable_wsl(net: WslNetwork, reason: str) -> None:
    placer, _env = placer_for(net, environ={})
    with pytest.raises(PlacementError, match=reason):
        asyncio.run(placer.place(make_target(WSL_ROOT, "w", is_windows=True)))


@pytest.mark.wsl_integration
def test_real_wsl_detection() -> None:
    distro = need_distro()
    t = make_target(f"\\\\wsl.localhost\\{distro}\\tmp", "w")
    from untitled3000.services.wsl_env import WslEnvironment

    placer = DefaultPlacer(environ={}, environment=WslEnvironment())
    try:
        p = asyncio.run(placer.place(t))
    except PlacementError:
        return  # e.g. NAT without a usable host address: reported to the user
    assert p.key == f"wsl:{distro}"
    assert p.bind_host not in ("0.0.0.0", "::")
    assert str(p.lock_dir).endswith("\\.claude\\ide")
