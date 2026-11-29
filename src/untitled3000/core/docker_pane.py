"""The Docker pane's pure logic (no wx, no subprocesses) — docs/dev/docker.md.

* :func:`service_rows` — compose config + ``ps`` → one :class:`ServiceRow` per service
  (state / health / ports texts, a ``tone`` for colouring);
* :func:`operation` — the compose arguments and the label of start / stop / restart /
  rebuild / pull (one service or all), :func:`logs_args`, :data:`EVENTS_ARGS`;
* :func:`explain` — what the pane says when Docker can't be used (no compose file, no CLI,
  engine down, no Compose v2) and how to fix it, per platform and for projects inside WSL;
* :class:`Backoff` — restart delays of the ``events`` stream;
* :func:`strip_ansi` / :class:`LogBuffer` — log text without escape sequences, bounded;
* :func:`default_service`, :func:`choose_mode`, :func:`parse_command` — what a shell / a
  command in a container runs in.
"""

from __future__ import annotations

import re
import shlex
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from untitled3000.core.docker import ComposeProject, ContainerState, PortBinding

type Tone = Literal["running", "stopped", "problem", "none"]
type Action = Literal["start", "stop", "restart", "rebuild", "pull"]
type PaneState = Literal[
    "no_project", "no_compose", "checking", "no_cli", "no_engine", "no_compose_v2", "error", "ready"
]

ACTIONS: tuple[Action, ...] = ("start", "stop", "restart", "rebuild", "pull")
#: compose's own colours / progress bars off: the pane shows plain text
ANSI_NEVER = ("--ansi", "never")
EVENTS_ARGS = ("events", "--json")


# == service rows ============================================================================
@dataclass(frozen=True, slots=True)
class ServiceRow:
    name: str
    state: str  # "running", "exited (1)", "running 1/2", "not created" …
    health: str = ""  # healthy / unhealthy / starting / ""
    ports: str = ""  # "127.0.0.1:8000→8000"
    containers: tuple[str, ...] = ()  # container names
    tone: Tone = "none"
    buildable: bool = False  # the service has a build section
    in_config: bool = True  # False: a container of a service no longer in the compose file

    @property
    def running(self) -> bool:
        """At least one container of the service runs."""
        return self.state.startswith("running")


def ports_label(ports: Iterable[PortBinding]) -> str:
    """Published ports, e.g. ``127.0.0.1:8000→8000, 5678→5678/udp`` (unpublished left out,
    duplicates of IPv4 / IPv6 listings once)."""
    out: list[str] = []
    for p in ports:
        if not p.published or p.published == "0":
            continue
        host = f"{p.host_ip}:" if p.host_ip and p.host_ip not in ("0.0.0.0", "::") else ""
        proto = "" if p.protocol in ("", "tcp") else f"/{p.protocol}"
        text = f"{host}{p.published}→{p.target}{proto}"
        if text not in out:
            out.append(text)
    return ", ".join(out)


def _state_of(containers: Sequence[ContainerState]) -> tuple[str, str, Tone]:
    if not containers:
        return "not created", "", "none"
    running = [c for c in containers if c.running]
    healths = [c.health for c in running if c.health]
    health = (
        "unhealthy"
        if "unhealthy" in healths
        else "starting"
        if "starting" in healths
        else "healthy"
        if healths
        else ""
    )
    if len(containers) == 1:
        c = containers[0]
        state = c.state or "unknown"
        if state == "exited" and c.exit_code is not None:
            state = f"exited ({c.exit_code})"
        if c.running:
            tone: Tone = "problem" if health == "unhealthy" else "running"
        elif c.state in ("restarting", "dead") or (c.state == "exited" and c.exit_code):
            tone = "problem"
        else:
            tone = "stopped"
        return state, health, tone
    if len(running) == len(containers):
        return (
            f"running {len(running)}/{len(containers)}",
            health,
            ("problem" if health == "unhealthy" else "running"),
        )
    if running:
        return f"running {len(running)}/{len(containers)}", health, "problem"
    states = sorted({c.state for c in containers})
    return ", ".join(states), "", "stopped"


def service_rows(
    project: ComposeProject | None, containers: Sequence[ContainerState]
) -> list[ServiceRow]:
    """One row per service of the compose file (its order: by name), then services that
    only have containers (removed from the compose file since)."""
    by_service: dict[str, list[ContainerState]] = {}
    for c in containers:
        by_service.setdefault(c.service, []).append(c)
    rows: list[ServiceRow] = []
    names = project.service_names if project is not None else []
    for name in names:
        svc = project.service(name) if project is not None else None
        rows.append(_row(name, by_service.get(name, []), svc.build if svc else False, True))
    for name in sorted(set(by_service) - set(names)):
        rows.append(_row(name, by_service[name], False, project is None))
    return rows


def _row(name: str, cs: list[ContainerState], build: bool, in_config: bool) -> ServiceRow:
    state, health, tone = _state_of(cs)
    ports = ports_label(p for c in cs for p in c.ports)
    return ServiceRow(name, state, health, ports, tuple(c.name for c in cs), tone, build, in_config)


# == operations ==============================================================================
_VERBS: dict[Action, tuple[str, str]] = {
    "start": ("Starting", "Start"),
    "stop": ("Stopping", "Stop"),
    "restart": ("Restarting", "Restart"),
    "rebuild": ("Rebuilding", "Rebuild"),
    "pull": ("Pulling", "Pull"),
}


@dataclass(frozen=True, slots=True)
class Operation:
    action: Action
    service: str | None  # None = all services
    args: tuple[str, ...]  # after "compose [-f …]"
    label: str  # "Rebuilding web"

    @property
    def target(self) -> str:
        return self.service or "all services"


def operation(action: Action, service: str | None = None) -> Operation:
    """``compose`` arguments of a pane action. Start = ``up -d`` (creates missing
    containers), rebuild = ``up -d --build``, pull skips services that are built
    (``--ignore-buildable``: their image does not exist in a registry)."""
    svc = [service] if service else []
    args: list[str] = {
        "start": ["up", "-d"],
        "stop": ["stop"],
        "restart": ["restart"],
        "rebuild": ["up", "-d", "--build"],
        "pull": ["pull", "--ignore-buildable"],
    }[action]
    label = f"{_VERBS[action][0]} {service or 'all services'}"
    return Operation(action, service, (*ANSI_NEVER, *args, *svc), label)


def action_title(action: Action) -> str:
    return _VERBS[action][1]


def logs_args(service: str, tail: int) -> tuple[str, ...]:
    """``compose logs -f`` of one service: the last ``tail`` lines, then live."""
    return ("logs", "-f", "--tail", str(max(0, tail)), "--no-color", service)


# == explanations ============================================================================
@dataclass(frozen=True, slots=True)
class Explanation:
    headline: str
    details: str = ""


def explain(
    state: PaneState,
    *,
    problem: str = "",
    distro: str | None = None,
    platform: str = "windows",
) -> Explanation:
    """What the pane shows instead of the services, with how to fix it. The editor never
    installs or starts anything itself."""
    where = f" inside WSL ({distro})" if distro else ""
    if state == "no_project":
        return Explanation(
            "No project open.", "Open a folder with a compose file to see its services."
        )
    if state == "no_compose":
        if problem:  # project.json names compose files that are not there
            return Explanation(
                "The compose file named in .untitled/project.json was not found.",
                f'{problem}\n\nCheck "docker": {{"compose_files": […]}} in '
                ".untitled/project.json (relative to the project, absolute or ~/…; Docker: "
                "Configure Project…), then press Refresh.",
            )
        return Explanation(
            "This project has no compose file.",
            "Docker support works with docker compose projects: compose.yaml, compose.yml, "
            "docker-compose.yaml or docker-compose.yml in the project folder. For other "
            'names — or compose files in another folder or repository — set "docker": '
            '{"compose_files": ["…"]} in .untitled/project.json (Docker: Configure '
            "Project…).",
        )
    if state == "checking":
        return Explanation("Checking Docker…")
    if state == "no_cli":
        if distro:
            fix = (
                f"With Docker Desktop: Settings → Resources → WSL integration → turn on "
                f"{distro}, then Apply & restart. Or install Docker Engine inside {distro} "
                "(https://docs.docker.com/engine/install/)."
            )
        elif platform == "windows":
            fix = (
                "Install Docker Desktop (https://docs.docker.com/desktop/) and restart the "
                "editor so it sees the new PATH — or point the setting docker.docker_path at "
                "docker.exe."
            )
        elif platform == "macos":
            fix = (
                "Install Docker Desktop for Mac (or another engine with a docker CLI, e.g. "
                "Colima or OrbStack). An editor started from the Dock or Finder does not see "
                "your shell's PATH: set docker.docker_path (e.g. /usr/local/bin/docker)."
            )
        else:
            fix = (
                "Install Docker Engine (https://docs.docker.com/engine/install/) or Docker "
                "Desktop, or set docker.docker_path."
            )
        return Explanation(f"The docker command was not found{where}.", fix)
    if state == "no_engine":
        low = problem.lower()
        if "permission denied" in low:
            return Explanation(
                f"docker may not talk to the Docker engine{where} (permission denied).",
                "Add your user to the docker group (sudo usermod -aG docker $USER), then log "
                "out and in again"
                + (f" (for WSL: wsl --terminate {distro})." if distro else ".")
                + (f"\n\n{problem}" if problem else ""),
            )
        if distro:
            fix = (
                "Start Docker Desktop and check Settings → Resources → WSL integration for "
                f"{distro}. A Docker Engine installed inside the distribution must be started "
                "there (sudo service docker start)."
            )
        elif platform in ("windows", "macos"):
            fix = "Start Docker Desktop, then press Refresh."
        else:
            fix = (
                "Start the Docker service (sudo systemctl start docker), or Docker Desktop, "
                "then press Refresh."
            )
        return Explanation(
            f"The Docker engine is not running{where}.",
            fix + (f"\n\n{problem}" if problem else ""),
        )
    if state == "no_compose_v2":
        return Explanation(
            f"docker compose (Compose v2) is missing{where}.",
            "Docker Desktop includes it; with Docker Engine install the docker-compose-plugin "
            "package. The old standalone docker-compose (v1) is not supported.",
        )
    if state == "error":
        return Explanation("Docker reported a problem.", problem)
    return Explanation("")


# == the events stream =======================================================================
class Backoff:
    """Delays before restarting a stream that ended: ``initial`` doubling up to ``maximum``;
    a stream that ran at least ``stable`` seconds starts over at ``initial``."""

    def __init__(self, initial: float = 1.0, maximum: float = 30.0, stable: float = 30.0) -> None:
        self.initial, self.maximum, self.stable = initial, maximum, stable
        self.current = 0.0

    def next_delay(self, ran_for: float) -> float:
        if ran_for >= self.stable or self.current == 0.0:
            self.current = self.initial
        else:
            self.current = min(self.maximum, self.current * 2)
        return self.current

    def reset(self) -> None:
        self.current = 0.0


# == text ====================================================================================
_ANSI = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"  # CSI (colours, cursor movement)
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC (titles, links)
    r"|\x1b[PX^_][^\x1b]*\x1b\\"  # DCS / SOS / PM / APC
    r"|\x1b[@-Z\\-_]"  # other two-character sequences
)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def strip_ansi(line: str) -> str:
    """One output line as plain text: escape sequences removed, a carriage return keeps
    only what was printed after it (progress bars), other control characters dropped."""
    line = _ANSI.sub("", line)
    if "\r" in line:
        parts = [p for p in line.split("\r") if p]
        line = parts[-1] if parts else ""
    return _CONTROL.sub("", line)


class LogBuffer:
    """The last ``max_lines`` lines of a log / an operation's output."""

    def __init__(self, max_lines: int = 5000) -> None:
        self.max_lines = max(1, max_lines)
        self.lines: deque[str] = deque()
        self.dropped = 0  # lines dropped from the start so far

    def append(self, lines: Iterable[str]) -> int:
        """Add lines; returns how many lines fell off the start."""
        before = self.dropped
        for line in lines:
            self.lines.append(line)
            if len(self.lines) > self.max_lines:
                self.lines.popleft()
                self.dropped += 1
        return self.dropped - before

    def clear(self) -> None:
        self.lines.clear()

    def text(self) -> str:
        return "".join(f"{line}\n" for line in self.lines)

    def __len__(self) -> int:
        return len(self.lines)


# == shells and commands =====================================================================
def default_service(
    project: ComposeProject | None,
    containers: Sequence[ContainerState] = (),
    preferred: str = "",
) -> str | None:
    """The service a shell / test run uses without asking: ``preferred`` (the profile's or
    project.json's) when it exists → the only service → the first running one → the first."""
    names = (
        project.service_names if project is not None else sorted({c.service for c in containers})
    )
    if preferred and preferred in names:
        return preferred
    if len(names) == 1:
        return names[0]
    running = [c.service for c in containers if c.running and c.service in names]
    if running:
        return sorted(running)[0]
    return names[0] if names else None


def choose_mode(setting: str, running: bool) -> Literal["exec", "run"]:
    """``docker.run_mode``: ``exec`` / ``run`` as set; ``auto`` = exec into the running
    container, else a new one (``run --rm``)."""
    if setting in ("exec", "run"):
        return "exec" if setting == "exec" else "run"
    return "exec" if running else "run"


def parse_command(text: str) -> list[str]:
    """A command typed by the user → arguments (POSIX shell quoting: it runs in Linux)."""
    try:
        args = shlex.split(text, posix=True)
    except ValueError as e:
        raise ValueError(f"cannot parse the command: {e}") from None
    if not args:
        raise ValueError("no command")
    return args
