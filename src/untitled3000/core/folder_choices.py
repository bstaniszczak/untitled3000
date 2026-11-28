r"""What the Open Folder quick picker offers (pure; the panel lives in ``ui/folder_picker.py``).

Sections, in this order (a folder appears once — in the first section that lists it):

1. **Browse…** — the native folder dialog (always first);
2. **Recent** — recent projects, newest first (without the project already open);
3. **Pinned** — the ``projects.pinned_roots`` setting: folders you keep projects in;
4. **Linux (WSL)** — per distribution its root ``\\wsl.localhost\<distro>\`` and, for a
   running one, each ``/home/<user>``. No section without WSL / distributions.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from untitled3000.core.paths import display_name, normalize_path, path_key, wsl_path
from untitled3000.core.wsl import Distro

type ChoiceKind = Literal["browse", "recent", "pinned", "wsl"]

SECTION_TITLES: dict[ChoiceKind, str] = {
    "browse": "",
    "recent": "Recent",
    "pinned": "Pinned",
    "wsl": "Linux (WSL)",
}


@dataclass(frozen=True, slots=True)
class PinnedRoot:
    path: Path
    name: str = ""


@dataclass(frozen=True, slots=True)
class FolderChoice:
    kind: ChoiceKind
    title: str
    path: Path | None = None  # None for "Browse…"
    note: str = ""  # extra hint, e.g. "stopped"

    @property
    def section(self) -> str:
        return SECTION_TITLES[self.kind]


def parse_pinned_roots(value: Any) -> list[PinnedRoot]:
    """The ``projects.pinned_roots`` setting: a list of paths or ``{"path", "name"}``
    objects; anything else is ignored. Paths are normalised (``\\wsl$`` → ``\\wsl.localhost``,
    ``~`` expanded)."""
    out: list[PinnedRoot] = []
    if not isinstance(value, list):
        return out
    for entry in value:
        name = ""
        if isinstance(entry, dict):
            name_v = entry.get("name")
            name = name_v.strip() if isinstance(name_v, str) else ""
            entry = entry.get("path")
        if isinstance(entry, str) and entry.strip():
            out.append(PinnedRoot(normalize_path(Path(entry.strip()).expanduser()), name))
    return out


def folder_choices(
    *,
    recent: Sequence[Path] = (),
    pinned: Sequence[PinnedRoot] = (),
    distros: Iterable[Distro] = (),
    current: Path | None = None,
) -> list[FolderChoice]:
    """The picker's entries (see the module docstring for the order and the rules)."""
    seen: set[str] = set()
    if current is not None:
        seen.add(path_key(current))
    out = [FolderChoice("browse", "Browse…")]

    def add(kind: ChoiceKind, title: str, path: Path, note: str = "") -> None:
        key = path_key(path)
        if key not in seen:
            seen.add(key)
            out.append(FolderChoice(kind, title, path, note))

    for p in recent:
        add("recent", display_name(p), p)
    for pin in pinned:
        add("pinned", pin.name or display_name(pin.path), pin.path)
    for d in distros:
        add("wsl", f"{d.name}: /", wsl_path(d.name), "" if d.running else "not running")
        for user in d.homes:
            add("wsl", f"{d.name}: /home/{user}", wsl_path(d.name, f"/home/{user}"))
    return out
