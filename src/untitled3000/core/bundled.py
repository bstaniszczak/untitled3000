"""Programs shipped inside the installed editor ("the bundle"), used when nothing else is.

An installed build (Windows setup / portable zip, AppImage, macOS ``.app``) carries a
``tools`` folder with the programs the editor needs to be useful without installing anything
(``packaging/bundle_tools.py`` builds it; ``docs/dev/packaging.md``)::

    <app>/_internal/tools/                 Windows, Linux (``Contents/Resources/tools`` on macOS)
        manifest.json                      versions, licences (written at build time)
        ruff/ruff[.exe]                    Python linter / formatter + language server
        node/node[.exe]                    Node.js runtime for basedpyright
        basedpyright/langserver.index.js   basedpyright's language server (+ dist/, typeshed)
        python/                            standalone CPython (python.exe | bin/python3)
        rg/rg[.exe]                        ripgrep (Find in Files, project index)
        uv/uv[.exe]                        uv (plugin environments)
        git/cmd/git.exe                    MinGit (Windows only)
        LICENSES/<tool>/…                  licence texts

Every lookup that can use a bundled program asks in the same order — the user's explicit
setting, the project (e.g. its ``.venv``), ``PATH``, and only then the bundle — so a project's
or the user's own tools always win. The one exception is uv for plugin environments
(``services/plugin_env.find_uv``): the bundled, pinned uv first, then ``plugins.uv_path``,
then ``PATH`` — the environments are the editor's own, built with a uv it was tested with.
Running from source there is no bundle (:func:`tools_dir` is ``None``) and nothing changes.

Pure logic (file checks only): no ``wx``, safe on any thread.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from functools import cache
from pathlib import Path
from typing import Any

from untitled3000.core.paths import is_frozen

log = logging.getLogger(__name__)

IS_WINDOWS = os.name == "nt"
MANIFEST = "manifest.json"
TOOLS = "tools"

#: The bundled programs by command name: their argv prefix, relative to the tools folder.
#: ``packaging/bundle_tools.py`` lays the folder out from this table.
_WINDOWS_LAYOUT: dict[str, tuple[str, ...]] = {
    "ruff": ("ruff/ruff.exe",),
    "node": ("node/node.exe",),
    "basedpyright-langserver": ("node/node.exe", "basedpyright/langserver.index.js"),
    "python": ("python/python.exe",),
    "rg": ("rg/rg.exe",),
    "uv": ("uv/uv.exe",),
    "git": ("git/cmd/git.exe",),
}
_POSIX_LAYOUT: dict[str, tuple[str, ...]] = {
    "ruff": ("ruff/ruff",),
    "node": ("node/node",),
    "basedpyright-langserver": ("node/node", "basedpyright/langserver.index.js"),
    "python": ("python/bin/python3",),
    "rg": ("rg/rg",),
    "uv": ("uv/uv",),
}
#: Other names a command may be configured under.
ALIASES = {"python3": "python", "py": "python"}


def layout(windows: bool = IS_WINDOWS) -> dict[str, tuple[str, ...]]:
    """Command name → argv prefix (paths relative to the tools folder) for that OS."""
    return dict(_WINDOWS_LAYOUT if windows else _POSIX_LAYOUT)


@cache
def tools_dir() -> Path | None:
    """The bundle's ``tools`` folder of an installed build, ``None`` when running from
    source or when the build has none (identified by its ``manifest.json``)."""
    if not is_frozen():
        return None
    meipass = Path(vars(sys)["_MEIPASS"])
    # Windows / Linux: <app>/_internal/tools; macOS: _MEIPASS is Contents/Frameworks and
    # the tools live in Contents/Resources (code signing wants no loose files there).
    for d in (meipass / TOOLS, meipass.parent / "Resources" / TOOLS):
        if (d / MANIFEST).is_file():
            return d
    return None


def command_name(exe: str) -> str:
    """``argv[0]`` as a bundle key: the file name, without ``.exe`` / ``.cmd`` / ``.bat`` and
    lower-cased on Windows (``Ruff.EXE`` → ``ruff``)."""
    name = Path(exe).name
    if IS_WINDOWS:
        name = name.lower()
        for suffix in (".exe", ".cmd", ".bat"):
            if name.endswith(suffix):
                name = name[: -len(suffix)]
                break
    return ALIASES.get(name, name)


def program(name: str, tools: Path | None = None) -> list[str] | None:
    """The argv prefix that runs the bundled ``name`` (``"ruff"``, ``"python3"``, …), or
    ``None`` when it is not bundled (no bundle, unknown name, files missing). ``tools``
    defaults to :func:`tools_dir`."""
    tools = tools if tools is not None else tools_dir()
    if tools is None:
        return None
    rel = layout().get(command_name(name))
    if not rel:
        return None
    argv = [str(tools / r) for r in rel]
    if not all(os.path.isfile(a) for a in argv):
        log.debug("bundled %s: missing %s", name, argv)
        return None
    return argv


def is_bundled(path: str | os.PathLike[str] | None, tools: Path | None = None) -> bool:
    """``path`` lies inside the bundle (a command we resolved to a bundled program)."""
    tools = tools if tools is not None else tools_dir()
    if tools is None or not path:
        return False
    try:
        p = os.path.normcase(os.path.abspath(os.fspath(path)))
        base = os.path.normcase(os.path.abspath(tools))
        return os.path.commonpath([p, base]) == base
    except ValueError:  # different drives
        return False


def manifest(tools: Path | None = None) -> dict[str, Any]:
    """The bundle's ``manifest.json`` (``{"tools": {name: {"version": …}}}``), ``{}`` without a
    bundle or when it cannot be read."""
    tools = tools if tools is not None else tools_dir()
    if tools is None:
        return {}
    try:
        data = json.loads((tools / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        log.warning("bundled tools: cannot read %s: %s", tools / MANIFEST, e)
        return {}
    return data if isinstance(data, dict) else {}


def versions(tools: Path | None = None) -> dict[str, str]:
    """Bundled tool → version (``{"ruff": "0.17.6", …}``) for the About box and logs."""
    entries = manifest(tools).get("tools")
    if not isinstance(entries, dict):
        return {}
    return {
        str(k): str(v.get("version", "?"))
        for k, v in entries.items()
        if isinstance(v, dict)  # pyright: ignore[reportUnknownVariableType]
    }
