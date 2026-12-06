r"""WSL (Windows Subsystem for Linux) distributions: parsing ``wsl.exe`` output.

``wsl.exe -l -q`` prints one distribution name per line. Its encoding is awkward: classic
builds write **UTF-16LE** (no BOM, ``\r\n`` line ends — measured with WSL 3.0.1 on Windows 11
26200), some print a BOM, and with ``WSL_UTF8=1`` in the environment newer builds write
UTF-8. :func:`decode_wsl_output` copes with all of them; :func:`parse_distro_list` also drops
blank lines and the internal helper distributions of Docker / Rancher Desktop (they are not
places anyone keeps projects) unless they are explicitly included.

Running ``wsl.exe`` lives in :mod:`untitled3000.services.wsl`; this module is pure. It also
builds the command lines that run a program (git, glab …) *inside* a distribution
(:func:`wsl_command`) — see ``docs/dev/git.md`` ("WSL transport").
"""

from __future__ import annotations

import codecs
import posixpath
import shlex
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

# helper distributions created by container tools: hidden unless a setting lists them
INTERNAL_DISTROS = frozenset(
    {"docker-desktop", "docker-desktop-data", "rancher-desktop", "rancher-desktop-data"}
)


@dataclass(frozen=True, slots=True)
class Distro:
    """An installed WSL distribution.

    ``homes`` are the folder names under ``/home`` — listed only for distributions that are
    already running (reading their files would otherwise boot them); empty when unknown.
    """

    name: str
    running: bool = False
    homes: tuple[str, ...] = ()


def decode_wsl_output(data: bytes) -> str:
    """Text of ``wsl.exe`` output: UTF-16LE (with or without BOM) or UTF-8 (with or without
    BOM); stray NULs are removed."""
    if data.startswith(codecs.BOM_UTF16_LE):
        text = data[2:].decode("utf-16-le", errors="replace")
    elif data.startswith(codecs.BOM_UTF8):
        text = data[3:].decode("utf-8", errors="replace")
    elif _looks_utf16le(data):
        text = data[: len(data) - len(data) % 2].decode("utf-16-le", errors="replace")
    else:
        text = data.decode("utf-8", errors="replace")
    return text.replace("\x00", "")


def _looks_utf16le(data: bytes) -> bool:
    # ASCII-ish UTF-16LE: (nearly) every odd byte is NUL; UTF-8 text never contains NULs
    odd = data[1::2]
    return bool(odd) and odd.count(0) >= len(odd) * 0.6


def parse_distro_list(data: bytes, *, include: Iterable[str] = ()) -> list[str]:
    """Distribution names from ``wsl.exe -l -q`` output, in order, without duplicates.

    Internal helper distributions (:data:`INTERNAL_DISTROS`) are skipped unless named in
    ``include`` (case-insensitive).
    """
    wanted = {n.casefold() for n in include}
    out: list[str] = []
    seen: set[str] = set()
    for line in decode_wsl_output(data).splitlines():
        name = line.strip()
        key = name.casefold()
        if not name or key in seen:
            continue
        if key in INTERNAL_DISTROS and key not in wanted:
            continue
        seen.add(key)
        out.append(name)
    return out


# --- Git for Windows on WSL paths ---------------------------------------------------------

#: Process-wide switch (setting ``git.trust_wsl_repositories``), read by the git / forge runners.
TRUST_WSL_REPOSITORIES = True


def git_trust_env(
    cwd: object, base: Mapping[str, str] | None = None, *, root: str | None = None
) -> dict[str, str]:
    r"""Environment entries that make Git for Windows trust a WSL repository of ``cwd``.

    Files under ``\wsl.localhost\<distro>\…`` belong to the Linux user, so Git for Windows
    refuses such repositories ("detected dubious ownership"). Instead of editing the user's
    global git config we add ``safe.directory`` for this one process through
    ``GIT_CONFIG_COUNT`` / ``GIT_CONFIG_KEY_n`` / ``GIT_CONFIG_VALUE_n`` — command scope,
    which git honours for ``safe.directory`` and which also reaches the git that ``gh`` /
    ``glab`` start. Only the **trusted folder** ``root`` that contains ``cwd`` is named
    (``//wsl.localhost/<distro>/home/me/proj`` and ``…/proj/*`` — the ``/*`` form needs
    Git 2.46+), never the whole distribution; ``root`` None (the folder is not trusted)
    → nothing: git's own ownership check stays on. Entries already in ``base`` are kept
    (appended after). Empty for non-WSL paths or when :data:`TRUST_WSL_REPOSITORIES` is
    off.
    """
    from untitled3000.core.paths import wsl_parts

    if not TRUST_WSL_REPOSITORIES or cwd is None or not root:
        return {}
    parts = wsl_parts(str(cwd))
    root_parts = wsl_parts(root)
    if parts is None or root_parts is None or root_parts[0].casefold() != parts[0].casefold():
        return {}
    distro, linux_root = parts[0], root_parts[1]
    exact = f"//wsl.localhost/{distro}{linux_root}".rstrip("/")
    values = [f"//wsl.localhost/{distro}/*"] if linux_root == "/" else [exact, exact + "/*"]
    base = base or {}
    try:
        n = int(base.get("GIT_CONFIG_COUNT", "0") or 0)
    except ValueError:
        n = 0
    out = {"GIT_CONFIG_COUNT": str(n + len(values))}
    for i, v in enumerate(values):
        out[f"GIT_CONFIG_KEY_{n + i}"] = "safe.directory"
        out[f"GIT_CONFIG_VALUE_{n + i}"] = v
    return out


def git_share_env(cwd: object, base: Mapping[str, str] | None = None) -> dict[str, str]:
    r"""Environment entries for Git for Windows working in a WSL repository over the file
    share (``cwd`` under ``\wsl.localhost\<distro>\``; empty otherwise).

    ``core.fileMode=false``: a repository made by the distribution's git has
    ``core.fileMode=true``, but Windows does not see the executable bit over the share, so
    every executable file would be listed as modified (mode 100755 → 100644) and a commit
    would drop the bit. Command scope (``GIT_CONFIG_COUNT`` …), appended after ``base``'s
    entries; nothing is written to the repository's configuration.
    """
    from untitled3000.core.paths import wsl_parts

    if cwd is None or wsl_parts(str(cwd)) is None:
        return {}
    base = base or {}
    try:
        n = int(base.get("GIT_CONFIG_COUNT", "0") or 0)
    except ValueError:
        n = 0
    return {
        "GIT_CONFIG_COUNT": str(n + 1),
        f"GIT_CONFIG_KEY_{n}": "core.fileMode",
        f"GIT_CONFIG_VALUE_{n}": "false",
    }


# --- running a program inside a distribution ----------------------------------------------

type WslMode = Literal["inside", "windows"]
WSL_MODES: tuple[WslMode, ...] = ("inside", "windows")

#: ``wsl.exe``'s exit code when the WSL service itself failed (unknown distribution, WSL
#: broken …): the Linux program never started; the message is on stdout (UTF-16 unless
#: ``WSL_UTF8=1``).
WSL_SERVICE_ERROR = 0xFFFFFFFF

#: Environment of the ``wsl.exe`` process (Windows side): its own messages in UTF-8.
WSL_EXE_ENV = {"WSL_UTF8": "1"}

#: The POSIX ``sh`` wrapper every program runs under (``sh -c RUN_SCRIPT u3k <cwd> <argv…>``).
#:
#: * ``cd`` first and fail with 128 (git's "fatal" code): ``wsl.exe --cd <missing dir>``
#:   prints a relay error and exits **0** without running anything.
#: * The program runs in a new session (``setsid``): a process started by ``wsl.exe`` has a
#:   controlling terminal (a pseudo terminal of the relay, even without a console window), so
#:   ``ssh`` asking for a key passphrase or a host key confirmation, ``gpg``'s pinentry …
#:   would wait on ``/dev/tty`` forever. Without one they fail at once.
#: * Killing ``wsl.exe`` (cancel / timeout) hangs up that terminal: the wrapper (still in the
#:   terminal's session) gets SIGHUP and passes SIGTERM to the program's whole process group
#:   (git, its ssh / remote helpers, hooks), SIGKILL 3 s later if anything is left. A program
#:   in its own session would otherwise survive the kill.
#: * ``exec 3<&0 … <&3``: an asynchronous command's stdin would be ``/dev/null`` otherwise.
#: * Without ``setsid`` (minimal distributions) the program simply runs in the foreground.
RUN_SCRIPT = """\
cd -- "$1" || exit 128
shift
command -v setsid >/dev/null 2>&1 || exec "$@"
exec 3<&0
setsid "$@" <&3 3<&- &
p=$!
exec 3<&-
trap 'kill -TERM "-$p" 2>/dev/null; (sleep 3; kill -KILL "-$p" 2>/dev/null) &' HUP INT TERM
while :; do
  wait "$p"
  r=$?
  kill -0 "$p" 2>/dev/null || exit "$r"
done"""


def parse_wsl_mode(value: object, default: WslMode = "inside") -> WslMode:
    """A WSL mode setting value (``"inside"`` / ``"windows"``); anything else → ``default``."""
    if isinstance(value, str):
        v = value.strip().lower()
        if v == "inside":
            return "inside"
        if v == "windows":
            return "windows"
    return default


def wsl_command(
    wsl_exe: str,
    distro: str,
    linux_cwd: str,
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    unset: Iterable[str] = (),
) -> list[str]:
    """The Windows argv that runs ``argv`` in ``linux_cwd`` inside ``distro``:

    ``wsl.exe -d <distro> --cd / --exec env [-u NAME…] [K=V…] sh -c RUN_SCRIPT u3k <cwd>
    <argv…>``.

    ``--exec`` runs ``env`` without a shell and hands over every argument unchanged (spaces,
    quotes, Polish letters, empty strings, newlines — measured). Windows environment
    variables do not reach Linux programs (only those listed in ``WSLENV``), so ``env``
    carries ours; ``unset`` names are removed from the Linux environment first.
    """
    pairs = [f"{k}={v}" for k, v in (env or {}).items()]
    removed = [a for name in unset for a in ("-u", name)]
    return [
        wsl_exe,
        "-d",
        distro,
        "--cd",
        "/",
        "--exec",
        "env",
        *removed,
        *pairs,
        "sh",
        "-c",
        RUN_SCRIPT,
        "u3k",
        linux_cwd,
        *argv,
    ]


def wsl_display(distro: str, linux_cwd: str, argv: Sequence[str]) -> str:
    """A readable command line for logs: ``wsl.exe -d Ubuntu --cd /home/me/p git status``
    (without our wrapper and environment — what a user would type)."""
    return shlex.join(("wsl.exe", "-d", distro, "--cd", linux_cwd, *argv))


def is_service_error(returncode: int | None) -> bool:
    """``wsl.exe`` failed itself (the program did not start)."""
    return returncode is not None and returncode in (WSL_SERVICE_ERROR, -1)


def host_path(distro: str, linux_path: str) -> str:
    r"""A path printed by a Linux program, as the Windows side sees it: absolute Linux paths
    become ``\\wsl.localhost\<distro>\…`` (canonical form); anything else (relative paths,
    empty) is returned unchanged."""
    if not linux_path.startswith("/"):
        return linux_path
    rest = posixpath.normpath(linux_path).strip("/")
    return f"\\\\wsl.localhost\\{distro}\\" + rest.replace("/", "\\")
