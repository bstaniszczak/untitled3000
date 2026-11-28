"""Import from Sublime Text — the thin UI over :mod:`untitled3000.core.importers`.

Flow: scan Sublime's folders and build the plan on the async runtime (reading
``.sublime-package`` zips can take a moment) → show the preview (:func:`review`, modal) →
apply it on the runtime → reload settings, keymap and theme. The modal functions are module
attributes so tests can answer them.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import wx

from untitled3000.core import jsonc
from untitled3000.core.async_bridge import run_async
from untitled3000.core.importers import plan as plan_mod
from untitled3000.core.importers import resources
from untitled3000.core.importers.plan import ImportPlan

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

TITLE = "Import from Sublime Text"


def _run(
    frame: MainFrame, fn: Callable[..., Any], *args: Any, on_done: Callable[[Any], None]
) -> None:
    call = functools.partial(fn, *args)

    async def work() -> Any:
        return await asyncio.get_running_loop().run_in_executor(None, call)

    def on_error(exc: BaseException) -> None:
        log.warning("settings import failed", exc_info=exc)
        if frame:
            frame.set_status_message("")
            show_message(frame, f"The import failed:\n\n{exc}", error=True)

    app = frame.app
    run_async(app.runtime, app.dispatcher, work(), on_done=on_done, on_error=on_error)


def _folders(frame: MainFrame) -> tuple[str | None, str | None]:
    """``import.source_data_dir`` / ``import.source_install_dir`` (None = the standard places)."""
    s = frame.app.settings
    return (
        str(s.get("import.source_data_dir", "") or "") or None,
        str(s.get("import.source_install_dir", "") or "") or None,
    )


def _not_found(frame: MainFrame) -> None:
    show_message(
        frame,
        "Sublime Text was not found.\n\nIts data folder (with Packages\\User) is looked for in "
        'the standard place; set "import.source_data_dir" (and "import.source_install_dir" for the '
        "bundled colour schemes) in your settings if it is elsewhere.",
        error=True,
    )


def _build(
    folders: tuple[str | None, str | None],
    targets: plan_mod.Targets,
    base_theme_path: Path,
    parts: tuple[str, ...],
    scheme: str | None,
    existing: list[Any],
    known: list[str],
) -> ImportPlan | None:
    install = resources.locate(data_dir=folders[0], app_dir=folders[1])
    if install is None:
        return None
    index = resources.scan(install)
    base = jsonc.load(base_theme_path)
    return plan_mod.build_plan(
        index,
        targets,
        parts=parts,
        scheme=scheme,
        base_theme=base,
        existing_bindings=existing,
        known_commands=known,
        platform=resources.platform_name(),
    )


def start(frame: MainFrame, parts: Iterable[str], *, scheme: str | None = None) -> None:
    """Build the plan in the background, preview it, write it when confirmed."""
    from untitled3000.ui.app import USER_KEYMAP_TEMPLATE, USER_SETTINGS_TEMPLATE

    app = frame.app
    targets = plan_mod.targets_for(
        app.paths,
        app.data_dir / "default_settings.jsonc",
        settings_template=USER_SETTINGS_TEMPLATE,
        keymap_template=USER_KEYMAP_TEMPLATE,
    )
    existing = app.keymap.bindings()
    known = [c.id for c in app.registry.all()]
    frame.set_status_message("Reading Sublime Text's files…", timeout=0)

    def built(p: ImportPlan | None) -> None:
        if not frame:
            return
        frame.set_status_message("")
        if p is None:
            _not_found(frame)
            return
        if p.is_empty:
            show_message(frame, p.preview_text())
            return
        if not review(frame, p.preview_text()):
            return
        _run(frame, plan_mod.apply_plan, p, on_done=lambda r: _applied(frame, r))

    _run(
        frame,
        _build,
        _folders(frame),
        targets,
        app.data_dir / "themes" / "untitled-dark.jsonc",
        tuple(parts),
        scheme,
        existing,
        known,
        on_done=built,
    )


def _applied(frame: MainFrame, result: plan_mod.ApplyResult) -> None:
    if not frame:
        return
    frame.run_command("preferences.reload")
    n = len(result.written)
    backups = f"; backups: {', '.join(b.name for b in result.backups)}" if result.backups else ""
    frame.set_status_message(f"Imported from Sublime Text: {n} file(s) written{backups}", 10)


def pick_scheme(frame: MainFrame, on_pick: Callable[[str], None]) -> None:
    """List the colour schemes of the Sublime installation in the quick panel."""
    from untitled3000.ui.palette import QuickItem

    frame.set_status_message("Looking for Sublime colour schemes…", timeout=0)

    def listed(schemes: list[tuple[str, str]] | None) -> None:
        if not frame:
            return
        frame.set_status_message("")
        if schemes is None:
            _not_found(frame)
            return
        if not schemes:
            show_message(frame, "No colour schemes found in Sublime Text's packages.")
            return
        items = [
            QuickItem(PurePosixPath(r).stem, f"{pkg} · {PurePosixPath(r).suffix[1:]}", r)
            for r, pkg in schemes
        ]
        frame.quick_panel().show(
            items, lambda it: on_pick(str(it.payload)), placeholder="Sublime colour scheme"
        )

    folders = _folders(frame)

    def work() -> list[tuple[str, str]] | None:
        install = resources.locate(data_dir=folders[0], app_dir=folders[1])
        return None if install is None else plan_mod.list_schemes(resources.scan(install))

    _run(frame, work, on_done=listed)


# -- modal dialogs (monkeypatched in tests) ----------------------------------------------------
def review(parent: wx.Window | None, text: str) -> bool:
    """The preview with Import / Cancel; True = write the files."""
    dlg = PreviewDialog(parent, text)
    try:
        return dlg.ShowModal() == wx.ID_OK
    finally:
        dlg.Destroy()


def show_message(parent: wx.Window | None, text: str, *, error: bool = False) -> None:
    style = wx.OK | wx.CENTRE | (wx.ICON_WARNING if error else wx.ICON_INFORMATION)
    dlg = wx.MessageDialog(parent, text, TITLE, style)
    try:
        dlg.ShowModal()
    finally:
        dlg.Destroy()


class PreviewDialog(wx.Dialog):
    """Read-only, copyable preview text; the OK button says Import."""

    def __init__(self, parent: wx.Window | None, text: str) -> None:
        super().__init__(
            parent, title=TITLE, size=(980, 620), style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER
        )
        head = wx.StaticText(
            self,
            label="These files will be written (each existing one is backed up next to it). "
            "Nothing is changed in Sublime Text.",
        )
        box = wx.TextCtrl(
            self, value=text, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_DONTWRAP | wx.TE_RICH2
        )
        box.SetFont(wx.Font(wx.FontInfo(9).Family(wx.FONTFAMILY_TELETYPE)))
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(head, 0, wx.EXPAND | wx.ALL, 8)
        s.Add(box, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        buttons = self.CreateButtonSizer(wx.OK | wx.CANCEL)
        s.Add(buttons, 0, wx.EXPAND | wx.ALL, 8)
        ok = self.FindWindow(wx.ID_OK)
        if ok is not None:
            ok.SetLabel("Import")
        self.SetSizer(s)
        self.text = box
