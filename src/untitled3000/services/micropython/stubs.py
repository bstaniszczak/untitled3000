"""Which type stub package matches a board, and how to wire it into basedpyright.

The `micropython-stubs <https://github.com/Josverl/micropython-stubs>`_ project publishes
one package per MicroPython port and release (``micropython-rp2-stubs==1.24.*``) and,
for many boards, per board (``micropython-rp2-rpi_pico_w-stubs``). Nothing is installed
automatically: :func:`stub_advice` produces the commands and settings for the user.
Installing into ``<project>/typings`` needs no configuration (basedpyright's default
``stubPath``) and keeps the stubs out of the project's virtual environment.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from untitled3000.services.micropython.models import DeviceInfo

# (regex on sys.implementation._machine, board directory name in MicroPython's ports tree)
_BOARDS: tuple[tuple[str, str], ...] = (
    (r"Pico ?2 ?W\b", "rpi_pico2_w"),
    (r"Pico ?2\b", "rpi_pico2"),
    (r"Pico ?W\b", "rpi_pico_w"),
    (r"Raspberry Pi Pico\b", "rpi_pico"),
    (r"ESP32-?S3", "esp32_generic_s3"),
    (r"ESP32-?S2", "esp32_generic_s2"),
    (r"ESP32-?C3", "esp32_generic_c3"),
    (r"ESP32-?C6", "esp32_generic_c6"),
    (r"Generic ESP32 module", "esp32_generic"),
    (r"PYBv1\.1|PYBv1\.0", "pybv11"),
    (r"PYBD", "pybd_sf2"),
)


@dataclass(frozen=True, slots=True)
class StubAdvice:
    port: str  # "rp2"
    version: str  # "1.24" (major.minor of the firmware)
    package: str  # "micropython-rp2-stubs"
    requirement: str  # "micropython-rp2-stubs==1.24.*"
    board_package: str | None = None  # "micropython-rp2-rpi_pico_w-stubs" — check PyPI
    target_dir: str = "typings"
    install_commands: tuple[str, ...] = ()
    pyright_settings: dict[str, Any] = field(default_factory=dict)
    text: str = ""


def board_name(machine: str) -> str | None:
    """MicroPython board directory name guessed from ``sys.implementation._machine``."""
    for pattern, name in _BOARDS:
        if re.search(pattern, machine, re.IGNORECASE):
            return name
    return None


def stub_advice(info: DeviceInfo, *, target_dir: str = "typings") -> StubAdvice:
    port = info.port_name.replace("-", "_")
    version = f"{info.version[0]}.{info.version[1]}"
    package = f"micropython-{port}-stubs"
    requirement = f"{package}=={version}.*"
    board = board_name(info.machine)
    board_package = f"micropython-{port}-{board}-stubs" if board else None
    cmds = (
        f'uv pip install --target {target_dir} "{requirement}"',
        f'python -m pip install --no-user --target {target_dir} "{requirement}"',
    )
    settings: dict[str, Any] = {
        "basedpyright": {
            "analysis": {
                "stubPath": target_dir,
                "diagnosticSeverityOverrides": {"reportMissingModuleSource": "none"},
            }
        }
    }
    lines = [
        f"Board: {info.summary} (port {port}, MicroPython {info.version_str}).",
        "",
        f"Type stubs: {requirement}",
    ]
    if board_package:
        lines.append(
            f"Board-specific stubs (if published for this release — check PyPI): "
            f"{board_package}=={version}.*"
        )
    lines += [
        "",
        f"Install them into the project's {target_dir}/ folder (not into the virtual "
        "environment), from the project root:",
        *(f"    {c}" for c in cmds),
        "",
        f"basedpyright reads stubs from {target_dir}/ by default (stubPath). To silence "
        '"import could not be resolved from source" for board modules, add to '
        "lsp.servers.basedpyright.settings (or [tool.basedpyright] in pyproject.toml):",
        '    "analysis": {"diagnosticSeverityOverrides": {"reportMissingModuleSource": "none"}}',
        "",
        f"Add {target_dir}/ to micropython.sync_exclude (it is excluded by default) so the "
        "stubs are never copied to the board.",
    ]
    return StubAdvice(
        port=port,
        version=version,
        package=package,
        requirement=requirement,
        board_package=board_package,
        target_dir=target_dir,
        install_commands=cmds,
        pyright_settings=settings,
        text="\n".join(lines),
    )
