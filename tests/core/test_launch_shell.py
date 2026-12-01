"""A launch configuration's "build" command line: substituted values are quoted for the
shell (core/launch.py substitute_shell), so a file name never becomes a second command."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from untitled3000.core.launch import (
    LaunchConfig,
    LaunchError,
    LaunchVariables,
    quote_for_shell,
    resolve,
    substitute_shell,
)
from untitled3000.services import process

WINDOWS = sys.platform == "win32"

NAMES = [
    "a & calc.c",
    "x | y.c",
    "w (1) ^ v.c",
    "50%PATH%off.c",
    "semi;colon.c",
    "it's.c",
    "dollar $(echo hi) `x`.c",
    "spaces  and\ttab.c",
    "plain.c",
]


def _run(command: str) -> list[str]:
    async def go() -> bytes:
        proc = await process.spawn_shell(command)
        out, _err = await proc.communicate()
        return out

    out = asyncio.run(go())
    return json.loads(out.decode("utf-8"))


@pytest.fixture(scope="module")
def echo_args(tmp_path_factory: pytest.TempPathFactory) -> str:
    """A command line prefix printing its arguments as JSON."""
    d = tmp_path_factory.mktemp("echo")
    script = d / "echo_args.py"
    script.write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    return f'"{sys.executable}" "{script}"'


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("template", ["{p} ${{file}} end", '{p} "${{file}}" end'])
def test_the_shell_passes_a_file_name_on_unchanged(
    echo_args: str, tmp_path: Path, name: str, template: str
) -> None:
    f = str(tmp_path / name)
    cmd = substitute_shell(template.format(p=echo_args), LaunchVariables(str(tmp_path), f))
    assert _run(cmd) == [f, "end"]


@pytest.mark.skipif(WINDOWS, reason="single quotes are POSIX sh")
def test_inside_single_quotes(echo_args: str, tmp_path: Path) -> None:
    f = str(tmp_path / "it's & more.c")
    cmd = substitute_shell(f"{echo_args} '${{file}}'", LaunchVariables(str(tmp_path), f))
    assert _run(cmd) == [f]


def test_drive_root_before_a_closing_quote() -> None:
    assert quote_for_shell("C:\\", None, windows=True) == '"C:\\\\"'
    assert quote_for_shell("C:\\", '"', windows=True, next_char='"') == "C:\\\\"
    assert quote_for_shell("a%b", None, windows=True) == '"a"^%"b"'
    assert quote_for_shell("a%b", '"', windows=True) == 'a"^%"b'


def test_cmd_refuses_what_it_cannot_carry() -> None:
    with pytest.raises(LaunchError):
        quote_for_shell('say "hi"', None, windows=True)
    with pytest.raises(LaunchError):
        quote_for_shell("two\nlines", None, windows=True)
    assert quote_for_shell('say "hi"', None, windows=False) == "'say \"hi\"'"


def test_build_strings_are_quoted_lists_are_not(tmp_path: Path) -> None:
    f = str(tmp_path / "a & b.c")
    v = LaunchVariables(str(tmp_path), f)
    as_list = resolve(LaunchConfig("x", program="p", build=("cc", "${file}")), v)
    assert as_list.build == ("cc", f)  # no shell: the value as is
    as_line = resolve(LaunchConfig("x", program="p", build="cc ${file}"), v)
    assert isinstance(as_line.build, str) and as_line.build != f"cc {f}"
    assert as_line.program is not None and "&" not in (as_line.program or "")
