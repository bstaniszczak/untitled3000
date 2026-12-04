"""``ctx.secrets`` (Plugin API 1.2.0): the editor's :class:`api.Secrets`, the warning when no
OS store is available, and forgetting a plugin's secrets (*Plugins: Forget Saved
Secrets…*, the question after an uninstall).

Threads: :class:`PluginSecrets`' coroutines run wherever the plugin awaits them (normally
the editor's asyncio loop); the store calls (:class:`~untitled3000.services.secrets.
SecretService`) go to that loop's executor, never the GUI thread; the password dialog is
posted to the GUI thread through the :class:`Dispatcher` and its answer comes back to the
loop with ``call_soon_threadsafe``. Nothing here logs a value.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
from collections.abc import Callable
from concurrent.futures import Executor
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from untitled3000 import api
from untitled3000.core.async_bridge import Dispatcher, run_async
from untitled3000.core.secrets_naming import secret_name
from untitled3000.platform.secrets import SecretStoreError

if TYPE_CHECKING:
    from untitled3000.services.secrets import SecretService
    from untitled3000.ui.app import Application
    from untitled3000.ui.main_frame import MainFrame
    from untitled3000.ui.plugins.host import PluginHost
    from untitled3000.ui.plugins.wx_runtime import PluginRuntime

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SecretRequest:
    """What the password dialog shows (no value in here)."""

    plugin: str  # the plugin's title
    key: str
    title: str
    message: str
    remember: bool
    can_remember: bool
    note: str  # where values go, or why the store is unavailable


#: ``ask(request) -> (value, remember) | None`` — runs on the GUI thread
type AskSecret = Callable[[SecretRequest], tuple[str, bool] | None]


class PluginSecrets(api.Secrets):
    """One plugin's :class:`api.Secrets`."""

    __slots__ = ("_ask", "_dispatcher", "_executor", "_plugin", "_service", "_stopped", "_title")

    def __init__(
        self,
        plugin: str,
        service: SecretService,
        dispatcher: Dispatcher,
        *,
        ask: AskSecret,
        stopped: Callable[[], bool] = lambda: False,
        title: str = "",
        executor: Executor | None = None,
    ) -> None:
        self._executor = executor  # the plugins' pool (None: the loop's default one)
        self._plugin = plugin
        self._service = service
        self._dispatcher = dispatcher
        self._ask = ask
        self._stopped = stopped
        self._title = title or plugin

    def __repr__(self) -> str:
        return f"<Secrets of the plugin {self._plugin}>"

    @property
    def available(self) -> bool:
        return self._service.available

    async def _run[T](self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(
                self._executor, functools.partial(fn, *args, **kwargs)
            )
        except SecretStoreError as e:
            raise api.SecretsError(str(e)) from None

    def _check(self, key: object) -> str:
        secret_name(self._plugin, key)  # ValueError (SecretNameError) for a bad key
        assert isinstance(key, str)
        return key

    async def get(self, key: str) -> str | None:
        return await self._run(self._service.get, self._plugin, self._check(key))

    async def set(self, key: str, value: str) -> None:
        await self._run(self._service.set, self._plugin, self._check(key), value)

    async def delete(self, key: str) -> bool:
        return await self._run(self._service.delete, self._plugin, self._check(key))

    async def prompt(
        self, key: str, title: str, *, message: str = "", remember: bool = True
    ) -> str | None:
        key = self._check(key)
        for what, text in (("title", title), ("message", message)):
            if not isinstance(text, str):
                raise TypeError(f"{what} must be a str, not {type(text).__name__}")
        reason = await self._run(self._service.probe)
        service = self._service
        note = (
            f"Saved in {service.display_name}."
            if reason is None
            else f"No system keychain ({reason}): kept until the editor quits."
        )
        request = SecretRequest(
            self._title, key, title, message, bool(remember), reason is None, note
        )
        answer = await self._ask_on_gui_thread(request)
        if answer is None or self._stopped():
            return None
        value, keep = answer
        await self._run(service.set, self._plugin, key, value, remember=keep)
        return value

    def _ask_on_gui_thread(self, request: SecretRequest) -> asyncio.Future[tuple[str, bool] | None]:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[tuple[str, bool] | None] = loop.create_future()

        def settle(fn: Callable[[], None]) -> None:
            def run() -> None:
                if not fut.done():
                    fn()

            loop.call_soon_threadsafe(run)

        def show() -> None:
            if self._stopped():
                settle(lambda: fut.set_result(None))
                return
            try:
                answer = self._ask(request)
            except Exception as e:
                settle(functools.partial(fut.set_exception, e))
                return
            settle(lambda: fut.set_result(answer))

        self._dispatcher.post(show)
        return fut


# -- the host's side ----------------------------------------------------------------------------
def make_service(host: PluginHost) -> SecretService:
    """The editor's secret service: the OS store, the index in the user data folder."""
    from untitled3000.platform.secrets import native_store
    from untitled3000.services.secrets import INDEX_FILE, SecretService

    app = host.app

    def unavailable(plugin: str, reason: str) -> None:  # a worker thread, once per session
        app.dispatcher.post(lambda: _warn_unavailable(host, plugin, reason))

    return SecretService(
        native_store(), app.paths.data_dir / INDEX_FILE, on_unavailable=unavailable
    )


def _warn_unavailable(host: PluginHost, plugin: str, reason: str) -> None:
    text = (
        f"No system keychain for plugin secrets ({reason}) — "
        "they are kept in memory until the editor quits"
    )
    host.log.write(plugin, "warning", text)
    frame = host.app.active_window()
    if frame is not None:
        frame.set_status_message(text, timeout=10.0)


def for_runtime(rt: PluginRuntime) -> PluginSecrets:
    """``ctx.secrets`` of one activation; starts checking the store in the background."""
    host = rt.host
    service = host.secrets
    app = host.app
    if not service.checked:
        with contextlib.suppress(RuntimeError):  # the pool is shut down
            app.runtime.plugin_executor.submit(service.probe)
    return PluginSecrets(
        rt.name,
        service,
        app.dispatcher,
        ask=lambda request: ask_secret(app, request),
        stopped=lambda: rt.stopped,
        title=rt.record.title,
        executor=app.runtime.plugin_executor,
    )


def ask_secret(app: Application, request: SecretRequest) -> tuple[str, bool] | None:
    """The password dialog (GUI thread), parented to the active window."""
    from untitled3000.ui import dialogs

    return dialogs.ask_secret(
        app.active_window(),
        request.title,
        request.message,
        plugin=request.plugin,
        remember=request.remember,
        can_remember=request.can_remember,
        note=request.note,
    )


def in_background[T](
    app: Application,
    fn: Callable[..., T],
    *args: Any,
    on_done: Callable[[T], None],
    on_error: Callable[[BaseException], None] | None = None,
) -> None:
    """Run the blocking ``fn(*args)`` in the loop's executor; ``on_done`` on the GUI thread."""

    async def work() -> T:
        return await asyncio.get_running_loop().run_in_executor(
            app.runtime.plugin_executor, functools.partial(fn, *args)
        )

    def failed(exc: BaseException) -> None:
        if on_error is not None:
            on_error(exc)
            return
        frame = app.active_window()
        if frame is not None:
            frame.show_error(str(exc))

    run_async(app.runtime, app.dispatcher, work(), on_done=on_done, on_error=failed)


def forget(host: PluginHost, frame: MainFrame | None, plugin: str, *, ask: bool = True) -> None:
    """Delete ``plugin``'s saved secrets (asks first, listing the key names)."""
    service = host.secrets
    app = host.app

    def got(keys: list[str]) -> None:
        win = frame if frame else app.active_window()
        title = _title(host, plugin)
        if not keys:
            if win is not None:
                win.set_status_message(f"{title} has no saved secrets")
            return
        if ask:
            from untitled3000.ui import dialogs

            if not dialogs.confirm(win, _forget_question(title, keys, service), action="Forget"):
                return
        in_background(
            app, service.forget_plugin, plugin, on_done=lambda r: _forgotten(app, title, r)
        )

    in_background(app, service.keys, plugin, on_done=got)


def offer_forget_after_uninstall(host: PluginHost, plugin: str, title: str) -> None:
    """After an uninstall: when the plugin saved secrets, ask *Also remove the plugin's
    saved secrets?* (no: they stay, and come back with a reinstall)."""
    service = host.secrets
    app = host.app

    def got(keys: list[str]) -> None:
        if not keys:
            return
        from untitled3000.ui import dialogs

        names = ", ".join(keys[:10]) + (" …" if len(keys) > 10 else "")
        question = (
            f"Also remove the plugin's saved secrets?\n\n{title} saved {_count(len(keys))} in "
            f"{service.display_name}: {names}"
        )
        if dialogs.confirm(app.active_window(), question, action="Remove Secrets"):
            in_background(
                app, service.forget_plugin, plugin, on_done=lambda r: _forgotten(app, title, r)
            )

    in_background(app, service.keys, plugin, on_done=got)


def _title(host: PluginHost, plugin: str) -> str:
    rec = host.records.get(plugin)
    return rec.title if rec is not None else plugin


def _count(n: int) -> str:
    return f"{n} secret" if n == 1 else f"{n} secrets"


def _forget_question(title: str, keys: list[str], service: SecretService) -> str:
    names = "\n".join(f"  • {k}" for k in keys[:15]) + ("\n  …" if len(keys) > 15 else "")
    return (
        f"Forget the {_count(len(keys))} {title} saved in {service.display_name}?\n\n{names}\n\n"
        "The plugin asks for them again when it needs them."
    )


def _forgotten(app: Application, title: str, result: tuple[int, list[str]]) -> None:
    deleted, errors = result
    frame = app.active_window()
    if frame is None:
        return
    if errors:
        frame.show_error(f"Could not forget every secret of {title}: {errors[0]}")
    else:
        frame.set_status_message(f"Forgot {_count(deleted)} of {title}")
