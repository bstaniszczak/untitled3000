"""Host services of Plugin API 1.3.0, GUI side: :class:`PendingResult` (``api.Pending``),
``ctx.settings.set`` / ``unset`` (:func:`write_setting`), ``ctx.settings.schema()``
(:func:`setting_infos`, API 1.6.0), the native file dialogs
(:func:`file_dialog`) and ``ctx.clipboard`` (:class:`WxClipboard`).

* **Settings**: checked at once (``core.plugin_host``; another plugin's or the editor's
  settings only with the permission ``settings.write_any``, against the schema and the
  folder's trust: ``core.settings_access``), written in the background
  (``services/settings_writer``), then the layer read back in the same worker is applied on
  the GUI thread — the user layer directly, a project's through ``project_config_changed``
  (every window showing it, and the features with their own section of ``project.json``)
  plus directly when it is the loaded project layer — so :meth:`api.Settings.get` sees the
  value when the :class:`PendingResult` is done.
* **File dialogs**: the arguments are checked at once; whether ``default_path`` is a folder
  is asked in a worker (a ``\\wsl.localhost`` path may wake WSL); the dialog opens from the
  dispatcher, never inside the plugin's call (``ui/dialogs.ask_file_paths``, modal to the
  window or to a plugin dialog open over it).
* **Clipboard**: ``wx.TheClipboard`` opened and closed around each call, text as
  ``wx.TextDataObject`` (Unicode text on every platform). ``set_text`` retries briefly
  while another program holds the clipboard; on Windows it then flushes (the text is
  rendered at once, so clipboard viewers never wait for the editor's message loop and the
  text outlives the editor).
"""

from __future__ import annotations

import concurrent.futures
import copy
import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import wx

from untitled3000 import api
from untitled3000.core import plugin_host as rules
from untitled3000.core.async_bridge import run_async
from untitled3000.core.paths import path_key

if TYPE_CHECKING:
    from untitled3000.core.settings_access import SettingTarget
    from untitled3000.core.settings_schema import SettingSpec
    from untitled3000.ui.main_frame import MainFrame
    from untitled3000.ui.plugins.host import PluginHost, PluginRecord
    from untitled3000.ui.plugins.wx_runtime import PluginRuntime


class PendingResult[T](api.Pending[T]):
    """An :class:`api.Pending` over a ``concurrent.futures.Future``; callbacks run guarded on
    the GUI thread, never after the plugin stopped."""

    def __init__(self, rt: PluginRuntime, what: str) -> None:
        self._rt = rt
        self._what = what
        self._future: concurrent.futures.Future[T] = concurrent.futures.Future()

    def __repr__(self) -> str:
        state = "done" if self.done else "pending"
        return f"<Pending {self._what} {state}>"

    # -- api.Pending -------------------------------------------------------------------------
    @property
    def done(self) -> bool:
        return self._future.done()

    def result(self) -> T:
        if not self._future.done():
            raise RuntimeError(f"{self._what}: the result is not there yet")
        return self._future.result()

    def then(
        self, fn: Callable[[T], None], on_error: Callable[[BaseException], None] | None = None
    ) -> None:
        if not callable(fn) or (on_error is not None and not callable(on_error)):
            raise TypeError("then needs functions")
        dispatcher = self._rt.host.app.dispatcher

        def arrived(f: concurrent.futures.Future[T]) -> None:
            dispatcher.post(lambda: self._deliver(f, fn, on_error))

        self._future.add_done_callback(arrived)

    def future(self) -> concurrent.futures.Future[T]:
        return self._future

    # -- the editor's side --------------------------------------------------------------------
    def _deliver(
        self,
        f: concurrent.futures.Future[T],
        fn: Callable[[T], None],
        on_error: Callable[[BaseException], None] | None,
    ) -> None:
        rt = self._rt
        if rt.stopped:
            return
        exc = f.exception()
        if exc is None:
            rt.guard(f"{self._what} callback", fn, f.result())
        elif on_error is not None:
            rt.guard(f"{self._what} error callback", on_error, exc)
        else:
            rt.host.report(rt.record, f"{self._what} failed", exc)

    def set_result(self, value: T) -> None:
        if not self._future.done():
            self._future.set_result(value)

    def set_exception(self, exc: BaseException) -> None:
        if not self._future.done():
            self._future.set_exception(exc)


# == settings ===================================================================================
def granted_permissions(host: PluginHost, rec: PluginRecord) -> frozenset[str]:
    """What plugin ``rec`` may do beyond its own things (``core.plugin_permissions``): what
    its loaded manifest asks for and the user accepted (``plugins.json``); a built-in
    plugin's manifest is enough."""
    from untitled3000.core.plugin_permissions import granted

    requested = rec.manifest.permissions if rec.manifest is not None else ()
    entry = None if rec.builtin else host.store.get(rec.name)
    return granted(requested, entry.permissions if entry else (), builtin=rec.builtin)


def setting_target(rt: PluginRuntime, key: Any) -> SettingTarget:
    """The setting ``key`` names when plugin ``rt`` may write / inspect it
    (``core.settings_access``): its own, or with ``settings.write_any`` any setting of the
    schema. ``TypeError`` / ``ValueError``."""
    from untitled3000.core import settings_access as access
    from untitled3000.core.plugin_permissions import WRITE_ANY_SETTING
    from untitled3000.core.settings_schema import editor_sections

    write_any = WRITE_ANY_SETTING in granted_permissions(rt.host, rt.record)
    known = {s.key: s for s in schema_specs(rt.host)} if write_any else {}
    reserved = (
        frozenset()
        if rt.record.builtin
        else editor_sections(rt.host.app.settings_loader.default_file)
    )
    return access.setting_target(rt.name, key, write_any=write_any, known=known, reserved=reserved)


def write_setting(
    rt: PluginRuntime, key: Any, value: Any, *, scope: Any, remove: bool
) -> PendingResult[None]:
    """``ctx.settings.set`` (``remove=False``) / ``unset``."""
    from untitled3000.core import settings_access as access
    from untitled3000.core.project import CONFIG_DIR, CONFIG_FILE
    from untitled3000.core.settings import read_project_layer

    if rt.stopped:
        raise RuntimeError("the plugin has stopped")
    target = setting_target(rt, key)  # TypeError / ValueError
    path = target.path
    scope = rules.check_scope(scope)
    if not remove:
        rules.check_setting_value(value)
        access.check_value(target, value)  # TypeError (schema settings)
    app = rt.host.app
    loader = app.settings_loader
    root: Path | None = None
    if scope == "project":
        frame = app.active_window()
        root = frame.project_root if frame is not None else None
        if root is None:
            raise ValueError('scope="project": no project is open in the active window')
        if not remove:
            access.check_project_trust(target, value, trusted=app.trust.is_trusted(root))
        file = root / CONFIG_DIR / CONFIG_FILE
        after: Callable[[], Any] = lambda: read_project_layer(file)  # noqa: E731
    else:
        file = loader.user_file
        after = loader.read_user_layer
    verb = "unset" if remove else "set"
    pending: PendingResult[None] = PendingResult(rt, f"settings.{verb}({key!r})")

    def applied(out: tuple[bool, Any]) -> None:
        changed, layer = out
        if changed:
            if scope == "user":
                data, errors = layer
                loader.set_user_layer(data, errors)
            else:
                assert root is not None
                loaded = loader.project_file
                if loaded is not None and path_key(loaded) == path_key(file):
                    loader.set_project_layer(layer)  # get() sees it now
                app.project_config_changed(root)  # every window and feature reads it again
        pending.set_result(None)

    writer = rt.host.settings_writer
    fut = writer.write(file, path, value, scope=scope, remove=remove, after=after)

    def done(f: concurrent.futures.Future[tuple[bool, Any]]) -> None:
        exc = f.exception()
        if exc is not None:
            app.dispatcher.post(lambda: pending.set_exception(exc))
        else:
            out = f.result()
            app.dispatcher.post(lambda: applied(out))

    fut.add_done_callback(done)
    return pending


def schema_specs(host: PluginHost) -> list[SettingSpec]:
    """Every setting (``core.settings_schema``): the editor's (the default file, parsed once
    per process), then the contributing plugins' by plugin name. Shared values: copy them."""
    from untitled3000.core.settings_schema import default_file_settings, plugin_settings

    out = list(default_file_settings(host.app.settings_loader.default_file))
    for name, rec in sorted(host.records.items()):
        if rec.contributed and rec.manifest is not None:
            out += plugin_settings(name, rec.manifest.settings)
    return out


def setting_infos(rt: PluginRuntime) -> list[api.SettingInfo]:
    """``ctx.settings.schema()``: :func:`schema_specs` as fresh copies."""
    return [
        api.SettingInfo(
            s.key,
            copy.deepcopy(s.default),
            s.type,
            s.description,
            s.section,
            s.scope,
            s.source,
            dict(s.docs),
        )
        for s in schema_specs(rt.host)
    ]


# == clipboard ==================================================================================
# another program (a clipboard history or viewer reading the last change) may hold the
# clipboard for a moment: try again after these pauses — at most ~0.25 s on the GUI thread
CLIPBOARD_RETRY_MS = (5, 10, 20, 40, 80, 100)
BUSY = "the clipboard is busy (another program has it open)"


class WxClipboard(api.Clipboard):
    """``ctx.clipboard``: the system clipboard through ``wx.TheClipboard`` (one per process,
    shared by every plugin)."""

    def get_text(self) -> str | None:
        _gui_thread("clipboard.get_text")
        cb = wx.TheClipboard
        for pause in (0, *CLIPBOARD_RETRY_MS):
            wx.MilliSleep(pause)
            with wx.LogNull():  # a busy clipboard is retried, not shown in a message box
                if not cb.Open():
                    continue
                try:
                    # asking for the formats needs no access (Windows: no OpenClipboard), so a
                    # clipboard without text is told at once; reading it may find it busy
                    if not cb.IsSupported(wx.DataFormat(wx.DF_UNICODETEXT)) and not (
                        cb.IsSupported(wx.DataFormat(wx.DF_TEXT))
                    ):
                        return None
                    data = wx.TextDataObject()
                    if cb.GetData(data):
                        return data.GetText()
                finally:
                    cb.Close()
        raise OSError(BUSY)

    def set_text(self, text: str) -> None:
        _gui_thread("clipboard.set_text")
        if not isinstance(text, str):
            raise TypeError(f"set_text needs a str, not {type(text).__name__}")
        size = len(text.encode("utf-8", "surrogatepass"))
        if size > api.MAX_CLIPBOARD_BYTES:
            raise ValueError(
                f"the text is {size} bytes as UTF-8, more than the clipboard's limit "
                f"({api.MAX_CLIPBOARD_BYTES})"
            )
        cb = wx.TheClipboard
        placed = False
        for pause in (0, *CLIPBOARD_RETRY_MS):
            wx.MilliSleep(pause)
            with wx.LogNull():
                if not cb.Open():
                    continue
                try:
                    ok = cb.SetData(wx.TextDataObject(text))
                finally:
                    cb.Close()
                # Windows: render the text into the clipboard now, so other programs
                # (clipboard history, viewers, WSLg's sync) never wait for this process
                # to hand it over — which it only does from its event loop — and it
                # outlives the editor; a failed flush is retried with a new placing
                if ok and (wx.Platform != "__WXMSW__" or cb.Flush()):
                    return
                placed = placed or ok
        if not placed:
            raise OSError(BUSY)
        # placed but not flushed: other programs get the text from the event loop


def _gui_thread(what: str) -> None:
    if not wx.IsMainThread():
        raise RuntimeError(f"{what} must be called on the GUI thread")


# == file dialogs ===============================================================================
type DialogMode = Literal["save", "open"]


def _check_str(what: str, value: object) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{what} must be a str, not {type(value).__name__}")
    return value


def file_dialog(
    rt: PluginRuntime,
    frame: MainFrame,
    mode: DialogMode,
    *,
    title: Any,
    default_path: Any,
    filters: Any,
    multiple: Any = False,
) -> PendingResult[Any]:
    """``window.save_file_dialog`` / ``open_file_dialog``."""
    from untitled3000.ui import dialogs

    if rt.stopped:
        raise RuntimeError("the plugin has stopped")
    _check_str("title", title)
    if default_path is not None and not isinstance(default_path, str | os.PathLike):
        raise TypeError(f"default_path must be a str or a Path, not {type(default_path).__name__}")
    if not isinstance(multiple, bool):
        raise TypeError(f"multiple must be a bool, not {type(multiple).__name__}")
    checked = rules.check_filters(filters)  # TypeError / ValueError
    wildcard = rules.file_wildcard(checked)
    root = frame.project_root
    target = rules.dialog_target(
        os.fspath(default_path) if default_path is not None else None,
        str(root) if root is not None else None,
        home=str(Path.home()),
        windows=os.name == "nt",
    )
    pending: PendingResult[Any] = PendingResult(rt, f"{mode}_file_dialog")
    app = rt.host.app

    def show(is_dir: bool) -> None:
        if rt.stopped or not frame:
            pending.set_result(None)
            return
        folder, name = rules.split_target(target, is_dir=is_dir, windows=os.name == "nt")
        parent = dialog_parent(frame)
        try:
            got = dialogs.ask_file_paths(
                parent,
                title=title,
                mode=mode,
                folder=folder,
                name=name,
                wildcard=wildcard,
                multiple=multiple and mode == "open",
            )
        except Exception as e:
            pending.set_exception(e)
            return
        pending.set_result(_result(got, mode, multiple, checked))

    async def look() -> bool:
        import asyncio

        return await asyncio.get_running_loop().run_in_executor(None, os.path.isdir, target)

    run_async(app.runtime, app.dispatcher, look(), on_done=show, on_error=lambda _e: show(False))
    return pending


def _result(
    got: tuple[list[str], int] | None,
    mode: DialogMode,
    multiple: bool,
    filters: Sequence[tuple[str, Sequence[str]]],
) -> Any:
    if not got or not got[0]:
        return None
    paths, index = got
    if mode == "save":
        globs = filters[index][1] if 0 <= index < len(filters) else ()
        return Path(rules.with_extension(paths[0], globs))
    if multiple:
        return [Path(p) for p in paths]
    return Path(paths[0])


def dialog_parent(frame: MainFrame) -> wx.Window:
    """The window a dialog of ``frame`` belongs to: a plugin dialog open over it (its other
    windows are disabled then), else the frame."""
    active = wx.GetActiveWindow()
    if isinstance(active, wx.Dialog) and active.IsShown():
        top = active.GetParent()
        while top is not None and top is not frame:
            top = top.GetParent()
        if top is frame:
            return active
    return frame
