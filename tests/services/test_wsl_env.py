"""WSL network detection for the IDE bridge (``services/wsl_env.py``): fakes for the
``wsl.exe`` calls, plus integration tests against a running distribution
(``wsl_integration``, skipped without one; never boots a stopped distribution)."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Sequence
from pathlib import Path

import pytest
from tests.wsl_helpers import need_distro

from untitled3000.core.claude_target import LOOPBACK
from untitled3000.core.wsl_env import NETWORKING_MODES
from untitled3000.services import process, wsl_env
from untitled3000.services.process import CompletedProcess
from untitled3000.services.wsl_env import (
    WslEnvironment,
    is_local_address,
    read_wslconfig_mode,
)

DETECTED = (
    b"home=/home/me\nuser=me\nmode=nat\n"
    b"route=default via 172.29.128.1 dev eth0 proto kernel onlink\n--- /proc/net/route\n"
)


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("U3K_HOME", str(tmp_path / "u3k-home"))


def u16(*names: str) -> bytes:
    return "".join(n + "\r\n" for n in names).encode("utf-16-le")


def fake_run(
    monkeypatch: pytest.MonkeyPatch,
    *,
    running: tuple[int, bytes] = (0, u16("Ubuntu-22.04")),
    detect: tuple[int, bytes] = (0, DETECTED),
    probe: bytes = b"open\n",
) -> list[tuple[str, ...]]:
    calls: list[tuple[str, ...]] = []

    async def run(argv: Sequence[str], **kw: object) -> CompletedProcess:
        calls.append(tuple(argv))
        if "--running" in argv:
            rc, out = running
        elif "--exec" in argv and len(argv) > 10:  # probe: host, port, seconds after u3k
            rc, out = 0, probe
        else:
            rc, out = detect
        return CompletedProcess(tuple(argv), rc, out, b"")

    monkeypatch.setattr(process, "run", run)
    monkeypatch.setattr(wsl_env, "is_local_address", lambda ip: ip == "172.29.128.1")
    return calls


def test_detect_runs_one_script_and_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_run(monkeypatch)
    env = WslEnvironment("wsl.exe")

    async def go() -> None:
        a, b = await asyncio.gather(env.detect("Ubuntu-22.04"), env.detect("ubuntu-22.04"))
        assert a == b
        assert await env.detect("Ubuntu-22.04") is a

    asyncio.run(go())
    net = env.cached("UBUNTU-22.04")
    assert net is not None
    assert (net.home, net.mode, net.mode_source) == ("/home/me", "nat", "wslinfo")
    assert (net.gateway, net.gateway_is_local) == ("172.29.128.1", True)
    assert net.transport().bind_host == "172.29.128.1"
    scripts = [c for c in calls if "--exec" in c]
    assert len(scripts) == 1  # shared by concurrent callers, cached afterwards
    assert scripts[0][:8] == ("wsl.exe", "-d", "Ubuntu-22.04", "--cd", "/", "--exec", "sh", "-c")
    env.forget("Ubuntu-22.04")
    assert env.cached("Ubuntu-22.04") is None


def test_detect_never_boots_a_stopped_distribution(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_run(monkeypatch, running=(0, u16("Debian")))
    env = WslEnvironment("wsl.exe")
    net = asyncio.run(env.detect("Ubuntu-22.04"))
    assert not net.ok and net.error and "not running" in net.error
    assert not any("--exec" in c for c in calls)
    assert env.cached("Ubuntu-22.04") is None  # failures are not cached
    # nothing running at all: `wsl -l --running` exits 1
    fake_run(monkeypatch, running=(1, b""))
    assert not asyncio.run(WslEnvironment("wsl.exe").detect("Ubuntu-22.04")).ok
    # asked to boot: no running check, the script runs
    calls = fake_run(monkeypatch, running=(0, b""))
    assert asyncio.run(WslEnvironment("wsl.exe").detect("Ubuntu-22.04", boot=True)).ok
    assert not any("--running" in c for c in calls)


def test_detect_reports_wsl_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    msg = "There is no distribution with the supplied name.\r\n".encode("utf-16-le")
    fake_run(monkeypatch, detect=(0xFFFFFFFF, msg))
    net = asyncio.run(WslEnvironment("wsl.exe").detect("Ubuntu-22.04", boot=True))
    assert net.error == "There is no distribution with the supplied name."
    monkeypatch.setattr(wsl_env, "find_wsl", lambda: None)
    assert asyncio.run(WslEnvironment().detect("X")).error == "wsl.exe not found"


def test_mode_falls_back_to_wslconfig_then_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    no_mode = DETECTED.replace(b"mode=nat\n", b"")
    fake_run(monkeypatch, detect=(0, no_mode))
    cfg = tmp_path / ".wslconfig"
    cfg.write_text("[wsl2]\nnetworkingMode=mirrored\n", encoding="utf-16")
    net = asyncio.run(WslEnvironment("wsl.exe", wslconfig=cfg).detect("Ubuntu-22.04"))
    assert (net.mode, net.mode_source) == ("mirrored", "wslconfig")
    assert net.transport().bind_host == LOOPBACK
    missing = tmp_path / "missing"
    net = asyncio.run(WslEnvironment("wsl.exe", wslconfig=missing).detect("Ubuntu-22.04"))
    assert (net.mode, net.mode_source, net.effective_mode) == (None, "default", "nat")


def test_read_wslconfig_mode(tmp_path: Path) -> None:
    p = tmp_path / ".wslconfig"
    p.write_text("[wsl2]\nnetworkingMode=Mirrored\n", encoding="utf-8")
    assert read_wslconfig_mode(p) == "mirrored"
    assert read_wslconfig_mode(tmp_path / "nope") is None


def test_is_local_address() -> None:
    assert is_local_address("127.0.0.1")
    assert not is_local_address("203.0.113.7")  # TEST-NET-3: never assigned here
    assert not is_local_address("not an ip")


def test_probe_from_distro_passes_host_port_and_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_run(monkeypatch, probe=b"timeout\n")
    env = WslEnvironment("wsl.exe")
    assert asyncio.run(env.probe_from_distro("U", "172.29.128.1", 4711, timeout=2)) == "timeout"
    assert calls[-1][-4:] == ("u3k", "172.29.128.1", "4711", "2")


# == against the real distribution =============================================================
@pytest.mark.wsl_integration
def test_detect_against_the_running_distribution() -> None:
    distro = need_distro()
    net = asyncio.run(WslEnvironment().detect(distro))
    assert net.ok, net.error
    assert net.home and net.home.startswith("/")
    assert net.mode is None or net.mode in NETWORKING_MODES
    assert net.gateway is not None
    if net.effective_mode == "nat":
        # the VM's gateway is the Windows side of the WSL virtual switch
        assert net.gateway_is_local is True
        assert net.transport().bind_host == net.gateway


@pytest.mark.wsl_integration
def test_loopback_listener_from_inside_the_distribution() -> None:
    distro = need_distro()
    env = WslEnvironment()
    net = asyncio.run(env.detect(distro))
    res = asyncio.run(env.probe_with_listener(distro, LOOPBACK, timeout=2))
    if net.effective_mode == "nat":
        assert res == "refused"  # localhostForwarding only works Windows → WSL
    elif net.effective_mode == "mirrored":
        assert res == "open"


@pytest.mark.wsl_integration
@pytest.mark.skipif(
    os.environ.get("U3K_TEST_WSL_HOST_LISTENER") != "1",
    reason="listening on the WSL host address makes Windows show its firewall prompt; "
    "set U3K_TEST_WSL_HOST_LISTENER=1 to run",
)
def test_host_address_listener_from_inside_the_distribution() -> None:
    distro = need_distro()
    env = WslEnvironment()
    net = asyncio.run(env.detect(distro))
    if net.host_ip is None:
        pytest.skip(f"no NAT host address ({net.effective_mode})")
    res = asyncio.run(env.probe_with_listener(distro, net.host_ip, timeout=3))
    # open: the firewall lets this Python in; timeout: it drops the connection (no rule)
    assert res in ("open", "timeout")
