"""Host services of Plugin API 1.3.0, GUI side: :class:`PendingResult` (``api.Pending``),
``ctx.settings.set`` / ``unset`` (:func:`write_setting`).

* **Settings**: checked at once (``core.plugin_host``), written in the background
  (``services/settings_writer``), then the layer read back in the same worker is applied on
  the GUI thread — the user layer directly, a project's through ``project_config_changed``
  (every window showing it, and the features with their own section of ``project.json``)
  plus directly when it is the loaded project layer — so :meth:`api.Settings.get` sees the
  value when the :class:`PendingResult` is done.
"""

from __future__ import annotations

import concurrent.futures
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from untitled3000 import api
from untitled3000.core import plugin_host as rules
from untitled3000.core.paths import path_key

if TYPE_CHECKING:
    from untitled3000.ui.plugins.wx_api import PluginRuntime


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
def write_setting(
    rt: PluginRuntime, key: Any, value: Any, *, scope: Any, remove: bool
) -> PendingResult[None]:
    """``ctx.settings.set`` (``remove=False``) / ``unset``."""
    from untitled3000.core.project import CONFIG_DIR, CONFIG_FILE
    from untitled3000.core.settings import read_project_layer

    if rt.stopped:
        raise RuntimeError("the plugin has stopped")
    path = rules.setting_path(rt.name, key)  # TypeError / ValueError
    scope = rules.check_scope(scope)
    if not remove:
        rules.check_setting_value(value)
    app = rt.host.app
    loader = app.settings_loader
    root: Path | None = None
    if scope == "project":
        frame = app.active_window()
        root = frame.project_root if frame is not None else None
        if root is None:
            raise ValueError('scope="project": no project is open in the active window')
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
