r"""What a WSL distribution's network looks like from the editor (pure parsing, no wx).

A ``claude`` running inside a WSL 2 distribution has to reach the IDE bridge in the Windows
process (ARCHITECTURE §9b, ``docs/dev/wsl-networking.md``). Whether that works depends on
the distribution's **networking mode** and, in NAT mode, on the **Windows host address**
the VM sees — its default gateway, which is also the address of the Windows
``vEthernet (WSL …)`` adapter. Measured on Windows 11 26200 / WSL 3.0.1 (NAT mode):

* ``wslinfo --networking-mode`` prints ``nat`` (``mirrored``, ``virtioproxy``, ``none``
  elsewhere); older WSL builds have no ``wslinfo`` or no such option;
* ``ip route show default`` → ``default via 172.29.128.1 dev eth0 proto kernel onlink`` and
  the Windows adapter ``vEthernet (WSL (Hyper-V firewall))`` has ``172.29.128.1/20`` — the
  two agree;
* ``127.0.0.1`` inside the VM is the VM's own loopback: NAT ``localhostForwarding`` only
  forwards Windows → WSL, a Windows listener on 127.0.0.1 is refused from the distribution;
* a Windows listener on the host address is reachable from the distribution **only if the
  Windows firewall lets the program in** (a program with an inbound allow rule: connected
  in 3 ms; one without: the SYN is dropped, the connect times out).

This module parses what the distribution prints (:data:`DETECT_SCRIPT`,
:data:`PROBE_SCRIPT`), the ``.wslconfig`` fallback, and turns the result into the bridge's
:class:`~untitled3000.core.claude_target.Transport`. Running ``wsl.exe`` lives in
:mod:`untitled3000.services.wsl_env`.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Literal

from untitled3000.core.claude_target import NetworkingMode, Transport, choose_transport

NETWORKING_MODES: tuple[NetworkingMode, ...] = ("nat", "mirrored", "virtioproxy", "none")
#: WSL's default networking mode when nothing says otherwise.
DEFAULT_MODE: NetworkingMode = "nat"

#: Where the mode came from: ``wslinfo`` inside the running distribution (authoritative),
#: the user's ``%USERPROFILE%\.wslconfig`` (what WSL will use at the next VM start), or
#: neither (WSL's default, ``nat``).
type ModeSource = Literal["wslinfo", "wslconfig", "default"]

#: How a TCP connect from inside the distribution ended (:data:`PROBE_SCRIPT`):
#: ``open`` connected; ``refused`` actively refused / reset (nothing listens there, or the
#: VM's own loopback); ``timeout`` no answer (typically the Windows firewall dropping it);
#: ``unsupported`` no ``nc`` / ``bash`` in the distribution; ``error`` ``wsl.exe`` failed.
type Reachability = Literal["open", "refused", "timeout", "unsupported", "error"]

#: One ``sh`` script prints everything detection needs (one ``wsl.exe`` call, ~0.3 s):
#: ``key=value`` lines, then ``/proc/net/route`` (for distributions without ``ip``).
DETECT_SCRIPT = """\
printf 'home=%s\\n' "$HOME"
printf 'user=%s\\n' "$(id -un 2>/dev/null)"
if command -v wslinfo >/dev/null 2>&1; then
  printf 'mode=%s\\n' "$(wslinfo --networking-mode 2>/dev/null | head -n 1)"
fi
if command -v ip >/dev/null 2>&1; then
  printf 'route=%s\\n' "$(ip -4 route show default 2>/dev/null | head -n 1)"
fi
echo '--- /proc/net/route'
cat /proc/net/route 2>/dev/null
"""

#: ``sh -c PROBE_SCRIPT u3k <host> <port> <seconds>`` — one TCP connect from inside the
#: distribution; prints a :data:`Reachability`. ``timeout`` (coreutils / busybox) bounds it
#: and tells a dropped SYN (exit 124) from a refused connection.
PROBE_SCRIPT = """\
h="$1"; p="$2"; t="$3"
run() { if command -v timeout >/dev/null 2>&1; then timeout "$t" "$@"; else "$@"; fi; }
if command -v nc >/dev/null 2>&1; then
  run nc -z "$h" "$p" </dev/null >/dev/null 2>&1
elif command -v bash >/dev/null 2>&1; then
  run bash -c 'exec 3<>"/dev/tcp/$0/$1"' "$h" "$p" </dev/null >/dev/null 2>&1
else
  echo unsupported; exit 0
fi
case $? in 0) echo open ;; 124) echo timeout ;; *) echo refused ;; esac
"""


# == parsing =================================================================================
def parse_networking_mode(text: str | None) -> NetworkingMode | None:
    """The mode ``wslinfo --networking-mode`` printed (``"nat\\n"`` → ``"nat"``); ``None``
    for anything else (an error message of an older ``wslinfo``, empty output)."""
    value = (text or "").strip().strip("\"'").lower()
    return value if value in NETWORKING_MODES else None  # type: ignore[return-value]


_SECTION = re.compile(r"^\s*\[\s*([^\]]+?)\s*\]")


def parse_wslconfig_mode(text: str) -> NetworkingMode | None:
    r"""``networkingMode`` of the ``[wsl2]`` section of a ``.wslconfig`` (``None`` when not
    set or not a known mode). Keys and section names are case-insensitive, values may be
    quoted, ``#`` / ``;`` start comments; the last assignment wins."""
    section = ""
    found: NetworkingMode | None = None
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or line[0] in "#;":
            continue
        m = _SECTION.match(line)
        if m:
            section = m.group(1).strip().lower()
            continue
        key, sep, value = line.partition("=")
        if not sep or section != "wsl2" or key.strip().lower() != "networkingmode":
            continue
        value = re.split(r"\s[#;]", value, maxsplit=1)[0]
        mode = parse_networking_mode(value)
        if mode is not None:
            found = mode
    return found


_DEFAULT_VIA = re.compile(r"^\s*default\s+via\s+(\d{1,3}(?:\.\d{1,3}){3})\b", re.MULTILINE)


def parse_default_gateway(ip_route: str | None) -> str | None:
    """IPv4 default gateway from ``ip route show default`` output (the first one), or
    ``None``. Same rule Claude Code applies (``default via <a.b.c.d>``)."""
    m = _DEFAULT_VIA.search(ip_route or "")
    if not m:
        return None
    try:
        return str(ipaddress.IPv4Address(m.group(1)))
    except ValueError:
        return None


def parse_proc_net_route(text: str | None) -> str | None:
    """IPv4 default gateway from ``/proc/net/route`` (destination and mask ``00000000``,
    gateway flag set; addresses are little-endian hex), or ``None``."""
    for line in (text or "").splitlines()[1:]:
        cols = line.split()
        if len(cols) < 8:
            continue
        try:
            dest, gw, flags, mask = (
                int(cols[1], 16),
                int(cols[2], 16),
                int(cols[3], 16),
                int(cols[7], 16),
            )
        except ValueError:
            continue
        if dest == 0 and mask == 0 and gw and flags & 0x2:
            return str(ipaddress.IPv4Address(gw.to_bytes(4, "little")))
    return None


@dataclass(frozen=True, slots=True)
class DetectOutput:
    """What :data:`DETECT_SCRIPT` printed, parsed."""

    home: str | None
    user: str | None
    mode: NetworkingMode | None
    gateway: str | None


def parse_detect_output(text: str) -> DetectOutput:
    head, _, proc = text.partition("--- /proc/net/route")
    values: dict[str, str] = {}
    for line in head.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            values[key.strip()] = value.strip()
    home = values.get("home") or None
    if home is not None and not home.startswith("/"):
        home = None
    gateway = parse_default_gateway(values.get("route")) or parse_proc_net_route(proc.strip("\r\n"))
    return DetectOutput(
        home=home,
        user=values.get("user") or None,
        mode=parse_networking_mode(values.get("mode")),
        gateway=gateway,
    )


def parse_probe_output(text: str) -> Reachability:
    """The :data:`Reachability` :data:`PROBE_SCRIPT` printed (``error`` for anything
    else)."""
    words = text.strip().split()
    last = words[-1] if words else ""
    if last in ("open", "refused", "timeout", "unsupported"):
        return last  # type: ignore[return-value]
    return "error"


# == the result ==============================================================================
@dataclass(frozen=True, slots=True)
class WslNetwork:
    """The network facts of one distribution, as detected (see
    :class:`untitled3000.services.wsl_env.WslEnvironment`).

    * ``home`` — the default user's ``$HOME`` inside the distribution (where its ``claude``
      keeps ``~/.claude/ide``);
    * ``mode`` / ``mode_source`` — the networking mode and where it came from;
    * ``gateway`` — the distribution's IPv4 default gateway: in NAT mode the Windows host
      as the VM sees it (Claude Code connects there for a lock file with
      ``runningInWindows``), in mirrored mode the LAN's router;
    * ``gateway_is_local`` — whether that address belongs to this Windows machine (a bind
      test on the Windows side): it must, for the bridge to listen on it; ``None`` = not
      checked;
    * ``error`` — why detection failed (distribution not running, ``wsl.exe`` failed …);
      the other fields are then ``None``.
    """

    distro: str
    home: str | None = None
    mode: NetworkingMode | None = None
    mode_source: ModeSource = "default"
    gateway: str | None = None
    gateway_is_local: bool | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    @property
    def effective_mode(self) -> NetworkingMode:
        return self.mode or DEFAULT_MODE

    @property
    def host_ip(self) -> str | None:
        """The Windows host address for a NAT-mode bridge: the gateway, unless it is known
        not to be a local address (then the VM's gateway is not this machine)."""
        if self.effective_mode == "mirrored" or self.gateway_is_local is False:
            return None
        return self.gateway

    def transport(self) -> Transport:
        """:func:`~untitled3000.core.claude_target.choose_transport` fed with these facts."""
        if self.error is not None:
            return Transport(None, None, f"WSL {self.distro}: {self.error}")
        t = choose_transport("wsl", networking_mode=self.effective_mode, host_ip=self.host_ip)
        if not t.ok and self.gateway and self.gateway_is_local is False:
            return Transport(
                None,
                None,
                f"WSL {self.effective_mode} networking: the distribution's gateway "
                f"{self.gateway} is not an address of this Windows machine",
            )
        return t
