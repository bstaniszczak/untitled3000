"""Parsing what a WSL distribution says about its network (``core/wsl_env.py``) and the
transport decision fed with it."""

from __future__ import annotations

import pytest

from untitled3000.core.claude_target import LOOPBACK
from untitled3000.core.wsl_env import (
    WslNetwork,
    parse_default_gateway,
    parse_detect_output,
    parse_networking_mode,
    parse_probe_output,
    parse_proc_net_route,
    parse_wslconfig_mode,
)

# measured on Windows 11 26200 / WSL 3.0.1, Ubuntu-22.04 in NAT mode
IP_ROUTE = "default via 172.29.128.1 dev eth0 proto kernel onlink \n"
PROC_ROUTE = (
    "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
    "eth0\t00000000\t01801DAC\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"
    "eth0\t00801DAC\t00000000\t0001\t0\t0\t0\t00F0FFFF\t0\t0\t0\n"
)


@pytest.mark.parametrize(
    ("text", "mode"),
    [
        ("nat\n", "nat"),
        ("Mirrored\r\n", "mirrored"),
        ("virtioproxy", "virtioproxy"),
        ("none", "none"),
        ("", None),
        (None, None),
        ("Invalid command line argument: --networking-mode", None),
        ("bridged", None),
    ],
)
def test_parse_networking_mode(text: str | None, mode: str | None) -> None:
    assert parse_networking_mode(text) == mode


@pytest.mark.parametrize(
    ("text", "mode"),
    [
        ("[wsl2]\nmemory=80GB\nswap=16GB", None),  # Marcin's: nothing set → WSL's default
        ("[wsl2]\nnetworkingMode=mirrored\n", "mirrored"),
        ('\ufeff[WSL2]\r\n  NetworkingMode = "Mirrored"  # since 22H2\r\n', "mirrored"),
        ("[wsl2]\nnetworkingMode=nat ; comment\n", "nat"),
        ("[experimental]\nnetworkingMode=mirrored\n", None),  # wrong section
        ("networkingMode=mirrored\n[wsl2]\n", None),  # before any section
        ("[wsl2]\n# networkingMode=mirrored\n", None),
        ("[wsl2]\nnetworkingMode=mirrored\nnetworkingMode=nat\n", "nat"),  # last wins
        ("[wsl2]\nnetworkingMode=bogus\n", None),
        ("[wsl2]\nnetworkingMode\n", None),
    ],
)
def test_parse_wslconfig_mode(text: str, mode: str | None) -> None:
    assert parse_wslconfig_mode(text) == mode


def test_parse_default_gateway() -> None:
    assert parse_default_gateway(IP_ROUTE) == "172.29.128.1"
    two = "default via 192.168.1.1 dev eth1 metric 100\ndefault via 10.0.0.1 dev eth0\n"
    assert parse_default_gateway(two) == "192.168.1.1"
    assert parse_default_gateway("default dev wg0 scope link") is None
    assert parse_default_gateway("default via 999.1.1.1 dev eth0") is None
    assert parse_default_gateway("") is None
    assert parse_default_gateway(None) is None


def test_parse_proc_net_route() -> None:
    assert parse_proc_net_route(PROC_ROUTE) == "172.29.128.1"
    assert parse_proc_net_route(PROC_ROUTE.splitlines()[0]) is None
    assert parse_proc_net_route("garbage\nx y z") is None
    assert parse_proc_net_route(None) is None


def test_parse_detect_output() -> None:
    out = parse_detect_output(
        "home=/home/mstaniszczak\nuser=mstaniszczak\nmode=nat\n"
        f"route={IP_ROUTE}--- /proc/net/route\n{PROC_ROUTE}"
    )
    assert out.home == "/home/mstaniszczak"
    assert out.user == "mstaniszczak"
    assert out.mode == "nat"
    assert out.gateway == "172.29.128.1"


def test_parse_detect_output_without_wslinfo_or_ip() -> None:
    out = parse_detect_output(f"home=/root\nuser=\n--- /proc/net/route\n{PROC_ROUTE}")
    assert out.mode is None
    assert out.user is None
    assert out.gateway == "172.29.128.1"  # from /proc/net/route
    assert parse_detect_output("home=relative\n").home is None
    assert parse_detect_output("").gateway is None


@pytest.mark.parametrize(
    ("text", "res"),
    [
        ("open\n", "open"),
        ("refused", "refused"),
        ("timeout\n", "timeout"),
        ("unsupported\n", "unsupported"),
        ("", "error"),
        ("<3>WSL (1) ERROR", "error"),
    ],
)
def test_parse_probe_output(text: str, res: str) -> None:
    assert parse_probe_output(text) == res


# == transport with detected inputs ===========================================================
def test_nat_uses_the_gateway_when_it_is_a_local_address() -> None:
    net = WslNetwork("U", "/home/me", "nat", "wslinfo", "172.29.128.1", True)
    t = net.transport()
    assert (t.bind_host, t.connect_host) == ("172.29.128.1", "172.29.128.1")


def test_unknown_mode_defaults_to_nat() -> None:
    net = WslNetwork("U", "/home/me", None, "default", "172.29.128.1", None)
    assert net.effective_mode == "nat"
    assert net.transport().bind_host == "172.29.128.1"  # not checked: trust the gateway


def test_nat_gateway_that_is_not_ours_is_unusable() -> None:
    net = WslNetwork("U", "/home/me", "nat", "wslinfo", "10.1.2.3", False)
    t = net.transport()
    assert not t.ok
    assert "10.1.2.3" in t.reason


def test_mirrored_is_loopback_and_ignores_the_router() -> None:
    net = WslNetwork("U", "/home/me", "mirrored", "wslconfig", "192.168.1.1", False)
    assert net.host_ip is None
    t = net.transport()
    assert (t.bind_host, t.connect_host) == (LOOPBACK, LOOPBACK)


def test_no_networking_and_failed_detection() -> None:
    assert not WslNetwork("U", "/home/me", "none", "wslinfo").transport().ok
    failed = WslNetwork("U", error="the distribution is not running")
    assert not failed.ok
    assert "not running" in failed.transport().reason
    assert not WslNetwork("U", "/h", "nat", "wslinfo", None, None).transport().ok
