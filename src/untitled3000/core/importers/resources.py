r"""Finding a Sublime Text installation and reading its resources (loose files and zips).

Sublime keeps two folders:

* the **data folder** — ``%APPDATA%\Sublime Text`` (also ``Sublime Text 3``),
  ``~/.config/sublime-text`` (``sublime-text-3``), ``~/Library/Application Support/Sublime
  Text``; a portable install keeps it as ``Data`` next to the program. It holds
  ``Packages/User`` (the user's settings, keymaps, colour schemes), other unpacked packages in
  ``Packages/<name>/`` and ``Installed Packages/*.sublime-package`` (zips from Package
  Control);
* the **install folder** — ``C:\Program Files\Sublime Text``, ``/opt/sublime_text``,
  ``/Applications/Sublime Text.app/Contents/MacOS`` — whose ``Packages/*.sublime-package``
  zips are the bundled packages (``Default``, ``Color Scheme - Default`` …).

A resource is addressed like in Sublime: ``Packages/<package>/<path>``. Precedence, lowest
first: bundled zip → installed zip of the same package (replaces it) → loose file in the data
folder's ``Packages/<package>/``. Zips are only opened to read their directory and the members
asked for; nothing is extracted or copied.

Scanning touches the disk (many folders, zip directories) — run it off the GUI thread.
"""

from __future__ import annotations

import json
import os
import sys
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from untitled3000.core import jsonc

SUFFIXES = (
    ".sublime-settings",
    ".sublime-keymap",
    ".sublime-color-scheme",
    ".tmtheme",  # compared lower-case
)


class ImportSourceError(ValueError):
    pass


def loads(text: str, *, source: str | None = None) -> Any:
    """Parse Sublime's JSON: comments, trailing commas and raw control characters (tabs)
    inside strings, which Sublime accepts and strict JSON does not."""
    if text.startswith("\ufeff"):
        text = text[1:]
    cleaned = jsonc.strip_jsonc(text)
    if not cleaned.strip():
        return None
    try:
        return json.loads(cleaned, strict=False)
    except json.JSONDecodeError as e:
        raise jsonc.JsoncError(e.msg, e.lineno, e.colno, source) from None


@dataclass(frozen=True)
class SourceInstall:
    data_dir: Path | None  # has Packages/ (User) and Installed Packages/
    app_dir: Path | None  # has Packages/*.sublime-package (bundled)

    @property
    def user_dir(self) -> Path | None:
        return self.data_dir / "Packages" / "User" if self.data_dir else None

    def describe(self) -> str:
        parts = []
        if self.data_dir:
            parts.append(f"data folder {self.data_dir}")
        if self.app_dir:
            parts.append(f"install folder {self.app_dir}")
        return ", ".join(parts) or "nothing found"


def platform_name(system: str = sys.platform) -> str:
    """Sublime's platform name in file names: ``Windows`` / ``Linux`` / ``OSX``."""
    if system.startswith("win"):
        return "Windows"
    if system == "darwin":
        return "OSX"
    return "Linux"


def candidate_data_dirs(env: Mapping[str, str], system: str, home: Path) -> list[Path]:
    """Possible data folders, most likely first (newest Sublime first)."""
    plat = platform_name(system)
    if plat == "Windows":
        appdata = env.get("APPDATA")
        base = Path(appdata) if appdata else home / "AppData" / "Roaming"
        return [base / "Sublime Text", base / "Sublime Text 3"]
    if plat == "OSX":
        base = home / "Library" / "Application Support"
        return [base / "Sublime Text", base / "Sublime Text 3"]
    xdg = env.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else home / ".config"
    return [base / "sublime-text", base / "sublime-text-3"]


def candidate_app_dirs(env: Mapping[str, str], system: str) -> list[Path]:
    plat = platform_name(system)
    if plat == "Windows":
        out = []
        for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
            v = env.get(var)
            if v:
                out += [Path(v) / "Sublime Text", Path(v) / "Sublime Text 3"]
        local = env.get("LOCALAPPDATA")
        if local:
            out.append(Path(local) / "Programs" / "Sublime Text")
        return list(dict.fromkeys(out))
    if plat == "OSX":
        return [
            Path("/Applications/Sublime Text.app/Contents/MacOS"),
            Path("/Applications/Sublime Text 3.app/Contents/MacOS"),
        ]
    return [Path("/opt/sublime_text"), Path("/opt/sublime_text_3"), Path("/usr/share/sublime_text")]


def locate(
    *,
    data_dir: str | os.PathLike[str] | None = None,
    app_dir: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    system: str = sys.platform,
    home: Path | None = None,
) -> SourceInstall | None:
    """The Sublime installation to import from. An explicit folder replaces the search of
    the standard locations (one without a ``Packages`` folder counts as missing — a typo
    never silently imports from elsewhere). ``None`` when neither folder exists."""
    env = os.environ if env is None else env
    home = Path.home() if home is None else home
    data: Path | None
    if data_dir:
        data = Path(data_dir)
        if not (data / "Packages").is_dir():
            # an install folder with a portable Data folder next to the program
            data = data / "Data" if (data / "Data" / "Packages").is_dir() else None
    else:
        data = next(
            (d for d in candidate_data_dirs(env, system, home) if (d / "Packages").is_dir()),
            None,
        )
    app: Path | None
    if app_dir:
        app = Path(app_dir) if (Path(app_dir) / "Packages").is_dir() else None
    else:
        app = next((a for a in candidate_app_dirs(env, system) if (a / "Packages").is_dir()), None)
    if data is None and app is None:
        return None
    return SourceInstall(data, app)


@dataclass(frozen=True)
class _Source:
    zip_path: Path | None  # member of a zip
    member: str | None
    file: Path | None  # loose file


@dataclass
class ResourceIndex:
    """All interesting resources of an installation: ``Packages/<pkg>/<path>`` → source."""

    install: SourceInstall
    entries: dict[str, _Source] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def names(self, suffixes: Iterable[str] = SUFFIXES) -> list[str]:
        wanted = tuple(s.lower() for s in suffixes)
        return sorted(r for r in self.entries if r.lower().endswith(wanted))

    def __contains__(self, resource: object) -> bool:
        return resource in self.entries

    def read_bytes(self, resource: str) -> bytes:
        src = self.entries.get(resource)
        if src is None:
            raise ImportSourceError(f"resource not found: {resource}")
        if src.file is not None:
            return src.file.read_bytes()
        assert src.zip_path is not None and src.member is not None
        with zipfile.ZipFile(src.zip_path) as z:
            return z.read(src.member)

    def read_text(self, resource: str) -> str:
        return self.read_bytes(resource).decode("utf-8-sig", errors="replace")

    def location(self, resource: str) -> str:
        """Human-readable origin (file path or ``zip > member``)."""
        src = self.entries.get(resource)
        if src is None:
            return resource
        if src.file is not None:
            return str(src.file)
        return f"{src.zip_path} > {src.member}"

    def find(self, name: str) -> str | None:
        """Resolve a scheme / file reference as Sublime does.

        ``Packages/Pkg/x.sublime-color-scheme`` is looked up as is; a bare file name
        (``Monokai.sublime-color-scheme``, Sublime 4 style) is searched in every package —
        a match in ``User`` last, as Sublime prefers the package that defines the scheme.
        """
        name = name.replace("\\", "/").strip()
        if name in self.entries:
            return name
        low = {r.lower(): r for r in self.entries}
        if name.lower() in low:
            return low[name.lower()]
        base = PurePosixPath(name).name.lower()
        hits = [r for r in self.entries if PurePosixPath(r).name.lower() == base]
        if not hits:
            return None
        hits.sort(key=lambda r: (r.startswith("Packages/User/"), r))
        return hits[0]


def _package_zips(folder: Path) -> dict[str, Path]:
    if not folder.is_dir():
        return {}
    return {p.stem: p for p in sorted(folder.glob("*.sublime-package")) if p.is_file()}


def scan(install: SourceInstall, suffixes: Iterable[str] = SUFFIXES) -> ResourceIndex:
    """Index the resources with the given suffixes (case-insensitive). Blocking I/O."""
    wanted = tuple(s.lower() for s in suffixes)
    index = ResourceIndex(install)
    zips: dict[str, Path] = {}
    if install.app_dir is not None:
        zips.update(_package_zips(install.app_dir / "Packages"))
    if install.data_dir is not None:
        zips.update(_package_zips(install.data_dir / "Installed Packages"))
    for pkg, zpath in sorted(zips.items()):
        try:
            with zipfile.ZipFile(zpath) as z:
                for member in z.namelist():
                    if member.endswith("/") or not member.lower().endswith(wanted):
                        continue
                    index.entries[f"Packages/{pkg}/{member}"] = _Source(zpath, member, None)
        except (OSError, zipfile.BadZipFile) as e:
            index.errors.append(f"cannot read {zpath}: {e}")
    if install.data_dir is not None:
        packages = install.data_dir / "Packages"
        if packages.is_dir():
            for root, dirs, files in os.walk(packages):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for f in files:
                    if not f.lower().endswith(wanted):
                        continue
                    p = Path(root) / f
                    rel = p.relative_to(packages).as_posix()
                    index.entries[f"Packages/{rel}"] = _Source(None, None, p)
    return index
