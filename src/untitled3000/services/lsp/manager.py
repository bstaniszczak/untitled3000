"""Per-project LSP manager: the one object the UI talks to (see ``docs/dev/lsp.md``).

Threading
---------
* All state lives on the :class:`~untitled3000.core.async_bridge.AsyncRuntime` loop.
* Document sync methods (:meth:`LspManager.open`, :meth:`~LspManager.change`, …) are called
  on the GUI thread; they only enqueue (``loop.call_soon_threadsafe``), so they never block,
  are thread-safe and keep their order.
* Requests (:meth:`~LspManager.completion`, …) return ``concurrent.futures.Future``\\ s.
  ``future.cancel()`` sends ``$/cancelRequest``. Pending ``didChange``\\ s of the document are
  flushed before a request is sent, so the server sees the text the request refers to.
* The event ``sink`` is called on the loop thread (the UI wraps it with ``dispatcher.post``).

Positions
---------
Everything the UI sends or receives uses UTF-8 ``(line, byte column)`` in the usual LSP
shapes (``character`` = byte column). The manager converts per server with the negotiated
``positionEncoding``, using its text mirror for open documents and reading files that are
not open from disk (executor, cached per request).

Routing
-------
Servers are asked in configured order (``specs`` order). Single-answer requests go to all
capable servers at once and return the first non-empty answer in that order; code actions
and workspace symbols are merged. Diagnostics are kept and emitted per (uri, server).
``ServerSpec.disabled_features`` removes a feature from a server.

Sync
----
``didChange`` is debounced (``change_debounce``) and flushed early before any request on
the document; incremental when the server supports it, else the mirror's full text. An edit
whose ``deleted`` text does not match the mirror marks the document desynced and emits
:class:`ResyncNeededEvent`; further edits are ignored until :meth:`LspManager.resync`.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import functools
import logging
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from untitled3000.core import bundled
from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.core.jsonrpc import ErrorCode, ResponseError
from untitled3000.core.paths import normalize_path
from untitled3000.core.positions import split_lines
from untitled3000.core.textfile import decode_bytes
from untitled3000.services.lsp import capabilities as caps_mod
from untitled3000.services.lsp import convert
from untitled3000.services.lsp import types as T
from untitled3000.services.lsp.client import LanguageClient, ServerNotRunning
from untitled3000.services.lsp.convert import PositionMapper, UriCollector
from untitled3000.services.lsp.documents import Change, DocumentMirror
from untitled3000.services.lsp.events import (
    ApplyEditRequest,
    DiagnosticsEvent,
    LogMessageEvent,
    LspEvent,
    ProgressEvent,
    ResyncNeededEvent,
    ServerDetails,
    ServerState,
    ServerStateEvent,
    ShowMessageEvent,
    ShowMessageRequest,
    once,
)
from untitled3000.services.lsp.globs import glob_match
from untitled3000.services.lsp.servers import (
    SWITCH_SOURCE_HEADER,
    ServerSpec,
    effective_command,
    effective_settings,
    resolve_command,
    wire_language_id,
)
from untitled3000.services.lsp.uris import path_to_uri, uri_key, uri_to_path

log = logging.getLogger(__name__)

LspError = ResponseError  # error responses surface as this exception
MAX_CRASHES = 3  # within CRASH_WINDOW seconds, then the server stays down
CRASH_WINDOW = 60.0
RESTART_BACKOFF = 0.5  # seconds, doubled per recent crash
ORIGINS_LIMIT = 5000
_SOFT_ERRORS = (T.LSPErrorCodes.RequestCancelled, T.LSPErrorCodes.ContentModified)

type Sink = Callable[[LspEvent], None]
type Triggers = tuple[frozenset[str], frozenset[str]]  # (completion, signature help)


@dataclass(eq=False)
class _Doc:
    uri: str
    key: str
    language_id: str
    mirror: DocumentMirror
    version: int = 1
    pending: list[Change] = field(default_factory=list)
    flush_handle: asyncio.TimerHandle | None = None
    desynced: bool = False
    stamp: int | None = None  # the UI's stamp of the text in the mirror (see change())
    synced_stamp: int | None = None  # … of the text last sent to the servers


@dataclass(eq=False)
class _Server:
    spec: ServerSpec
    client: LanguageClient | None = None
    state: ServerState = "stopped"
    crashes: deque[float] = field(default_factory=deque)
    restart_handle: asyncio.TimerHandle | None = None
    gave_up: bool = False
    opened: set[str] = field(default_factory=set)  # doc keys opened on the current client
    raw_diagnostics: dict[str, list[T.Diagnostic]] = field(default_factory=dict)
    # id(converted diagnostic) → server original, per doc key (code action context)
    diag_origin: dict[str, dict[int, tuple[T.Diagnostic, T.Diagnostic]]] = field(
        default_factory=dict
    )
    diag_seq: dict[str, int] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.spec.name

    def ready_client(self) -> LanguageClient | None:
        c = self.client
        return c if c is not None and c.running else None


@dataclass(frozen=True, slots=True)
class _Origin:
    server: str
    client: LanguageClient
    uri: str
    raw: Any


def missing_message(name: str, exe: str) -> str:
    """Why a server did not start and how to fix it (status bar, details tab)."""
    return (
        f"{exe} not found (looked in the project's virtual environment, PATH and the editor's "
        f"own folder) — install it, e.g. `uv tool install {exe}` or `pipx install {exe}` (or "
        f"into the project's .venv), or set lsp.servers.{name}.command"
    )


class LspManager:
    """LSP servers of one project root; see the module docstring for the contract."""

    def __init__(
        self,
        runtime: AsyncRuntime,
        root: Path,
        specs: Sequence[ServerSpec],
        sink: Sink,
        *,
        change_debounce: float = 0.1,
        request_timeout: float = 10.0,
        search_path: str | None = None,
        trusted: bool = False,
        single_file: bool = False,
    ) -> None:
        self._runtime = runtime
        # no workspace: ``root`` is only the servers' working directory (initialize_params)
        self.single_file = single_file
        # the project folder is trusted: its .venv and project-relative commands may be used
        self._trusted = trusted
        self._loop = runtime.loop
        self.root = normalize_path(root)
        self._sink = sink
        self._debounce = change_debounce
        self._timeout = request_timeout
        self._search_path = search_path
        self._servers: dict[str, _Server] = {s.name: _Server(s) for s in specs}
        self._docs: dict[str, _Doc] = {}
        self._origins: OrderedDict[int, tuple[Any, _Origin]] = OrderedDict()
        self._closed = False
        self._tasks: set[asyncio.Task[Any]] = set()
        # Snapshots readable from any thread (replaced, never mutated).
        self._states: dict[str, ServerState] = {s.name: "stopped" for s in specs}
        self._triggers: dict[str, Triggers] = {}
        # settings overlays (name → (language, settings tree)), see set_overlay
        self._overlays: dict[str, tuple[str, Mapping[str, Any]]] = {}

    # == GUI-thread API: document sync (non-blocking, ordered) ================================
    def open(self, uri: str, language_id: str, text: str, *, stamp: int | None = None) -> None:
        """A document was opened (or re-opened with another language). ``stamp``: see
        :meth:`change`."""
        self._post(self._open, uri, language_id, text, stamp)

    def change(
        self,
        uri: str,
        line: int,
        col: int,
        deleted: str,
        inserted: str,
        *,
        stamp: int | None = None,
    ) -> None:
        """One Scintilla modification at UTF-8 ``(line, col)``: ``deleted`` was removed and
        ``inserted`` inserted there (either may be empty). ``stamp``: the UI's counter of
        the text after it (the view's change counter) — handed back with server-initiated
        edits (:class:`ApplyEditRequest`) so the UI knows which text they fit."""
        self._post(self._change, uri, line, col, deleted, inserted, stamp)

    def change_many(
        self,
        uri: str,
        edits: Sequence[tuple[int, int, str, str]],
        *,
        stamp: int | None = None,
    ) -> None:
        """Several :meth:`change`\\ s in order, with one thread hop (replace all, undo groups).
        ``stamp``: the UI's change counter of the text after the whole batch."""
        self._post(self._change_many, uri, list(edits), stamp)

    def resync(self, uri: str, text: str, *, stamp: int | None = None) -> None:
        """Replace the whole text (reload from disk, after :class:`ResyncNeededEvent`)."""
        self._post(self._resync, uri, text, stamp)

    def save(self, uri: str, text: str | None = None) -> None:
        """The document was saved (``text``: the saved text, if the UI has it at hand)."""
        self._post(self._save, uri, text)

    def close(self, uri: str) -> None:
        self._post(self._close, uri)

    def files_changed(self, changes: Sequence[tuple[str, int]]) -> None:
        """Files changed on disk: ``(uri, types.FileChangeType)``. Forwarded as
        ``workspace/didChangeWatchedFiles`` to servers whose registered watchers match."""
        self._post(self._files_changed, list(changes))

    def update_specs(self, specs: Sequence[ServerSpec]) -> None:
        """New server configuration (settings changed). Settings-only changes are sent as
        ``workspace/didChangeConfiguration``; command/env/init option changes restart the
        server; removed or disabled servers are stopped."""
        self._post(self._update_specs, list(specs))

    def set_overlay(
        self, name: str, settings: Mapping[str, Any] | None, *, language: str = "python"
    ) -> None:
        """Settings the editor adds for this project to every server of ``language`` (e.g.
        Docker support's ``extraPaths`` for the container's packages), merged over the
        spec settings by :func:`~untitled3000.services.lsp.servers.merge_overlay` (the
        user's values win). ``None`` removes the overlay ``name``. Running servers get
        ``workspace/didChangeConfiguration`` when their settings change — no restart."""
        self._post(self._set_overlay, name, settings, language)

    def set_trusted(self, trusted: bool) -> None:
        """The folder's trust changed: every server is started again (its program and the
        interpreter it is given depend on it)."""
        self._post(self._set_trusted, trusted)

    def configure(
        self, *, change_debounce: float | None = None, request_timeout: float | None = None
    ) -> None:
        if change_debounce is not None:
            self._debounce = change_debounce
        if request_timeout is not None:
            self._timeout = request_timeout

    # == any-thread snapshots ================================================================
    def server_states(self) -> dict[str, ServerState]:
        return dict(self._states)

    def describe(self) -> concurrent.futures.Future[list[ServerDetails]]:
        """Every configured server: state, pid, command, server info, position encoding and
        the tail of its stderr (taken on the loop thread)."""

        async def snapshot() -> list[ServerDetails]:
            out = []
            for srv in self._servers.values():
                c = srv.client
                info = c.server_info if c is not None and c.server_info else {}
                out.append(
                    ServerDetails(
                        name=srv.name,
                        state=srv.state,
                        languages=tuple(srv.spec.languages),
                        command=tuple(c.argv if c is not None else srv.spec.command),
                        pid=c.pid if c is not None else None,
                        server_info={k: str(v) for k, v in info.items()},
                        encoding=c.encoding if c is not None and c.running else None,
                        stderr=tuple(c.stderr_tail) if c is not None else (),
                        gave_up=srv.gave_up,
                        bundled=c is not None and bool(c.argv) and bundled.is_bundled(c.argv[0]),
                    )
                )
            return out

        return self._submit(snapshot())

    def trigger_characters(self, language_id: str) -> Triggers:
        """``(completion triggers, signature help triggers)`` of the running servers."""
        return self._triggers.get(language_id, (frozenset(), frozenset()))

    # == GUI-thread API: requests ============================================================
    def completion(
        self, uri: str, pos: T.Position, context: T.CompletionContext | None = None
    ) -> concurrent.futures.Future[T.CompletionList | None]:
        return self._submit(self._completion(uri, pos, context))

    def completion_resolve(
        self, item: T.CompletionItem
    ) -> concurrent.futures.Future[T.CompletionItem]:
        """Resolve an item of a :meth:`completion` result — pass the very object received."""
        return self._submit(self._completion_resolve(item))

    def hover(self, uri: str, pos: T.Position) -> concurrent.futures.Future[T.Hover | None]:
        return self._submit(self._hover(uri, pos))

    def signature_help(
        self, uri: str, pos: T.Position, context: T.SignatureHelpContext | None = None
    ) -> concurrent.futures.Future[T.SignatureHelp | None]:
        """Parameter label offsets in the result are UTF-8 byte offsets into the label."""
        return self._submit(self._signature_help(uri, pos, context))

    def definition(self, uri: str, pos: T.Position) -> concurrent.futures.Future[list[T.Location]]:
        return self._submit(self._locations("definition", "textDocument/definition", uri, pos))

    def declaration(self, uri: str, pos: T.Position) -> concurrent.futures.Future[list[T.Location]]:
        return self._submit(self._locations("declaration", "textDocument/declaration", uri, pos))

    def type_definition(
        self, uri: str, pos: T.Position
    ) -> concurrent.futures.Future[list[T.Location]]:
        return self._submit(
            self._locations("type_definition", "textDocument/typeDefinition", uri, pos)
        )

    def implementation(
        self, uri: str, pos: T.Position
    ) -> concurrent.futures.Future[list[T.Location]]:
        return self._submit(
            self._locations("implementation", "textDocument/implementation", uri, pos)
        )

    def references(
        self, uri: str, pos: T.Position, include_declaration: bool = True
    ) -> concurrent.futures.Future[list[T.Location]]:
        ctx: T.ReferenceContext = {"includeDeclaration": include_declaration}
        return self._submit(
            self._locations("references", "textDocument/references", uri, pos, {"context": ctx})
        )

    def prepare_rename(
        self, uri: str, pos: T.Position
    ) -> concurrent.futures.Future[T.PrepareRenameResult | None]:
        """``Range`` / ``{range, placeholder}`` / ``{defaultBehavior: true}`` (also when the
        renaming server has no prepare support) or ``None`` (cannot rename here)."""
        return self._submit(self._prepare_rename(uri, pos))

    def rename(
        self, uri: str, pos: T.Position, new_name: str
    ) -> concurrent.futures.Future[T.WorkspaceEdit | None]:
        return self._submit(self._rename(uri, pos, new_name))

    def formatting(
        self, uri: str, options: T.FormattingOptions
    ) -> concurrent.futures.Future[list[T.TextEdit]]:
        return self._submit(self._formatting(uri, None, options))

    def range_formatting(
        self, uri: str, rng: T.Range, options: T.FormattingOptions
    ) -> concurrent.futures.Future[list[T.TextEdit]]:
        return self._submit(self._formatting(uri, rng, options))

    def code_actions(
        self,
        uri: str,
        rng: T.Range,
        diagnostics: Sequence[T.Diagnostic] | None = None,
        only: Sequence[str] | None = None,
        trigger_kind: int | None = None,
    ) -> concurrent.futures.Future[list[T.CodeAction | T.Command]]:
        """Merged from all capable servers (configured order). ``diagnostics=None``: each
        server gets its own diagnostics overlapping ``rng``. Diagnostic objects received in
        a :class:`DiagnosticsEvent` are routed back to the server that sent them."""
        diags = list(diagnostics) if diagnostics is not None else None
        return self._submit(self._code_actions(uri, rng, diags, only, trigger_kind))

    def code_action_resolve(self, action: T.CodeAction) -> concurrent.futures.Future[T.CodeAction]:
        """Resolve (fill ``edit``) an action of a :meth:`code_actions` result — pass the very
        object received. Returns it unchanged when its server has no resolve support."""
        return self._submit(self._code_action_resolve(action))

    def execute_command(
        self, command: str, arguments: list[Any] | None = None
    ) -> concurrent.futures.Future[Any]:
        """``workspace/executeCommand`` on the server that advertises ``command``."""
        return self._submit(self._execute_command(command, arguments))

    def document_symbols(
        self, uri: str
    ) -> concurrent.futures.Future[list[T.DocumentSymbol] | list[T.SymbolInformation]]:
        return self._submit(self._document_symbols(uri))

    def workspace_symbols(
        self, query: str
    ) -> concurrent.futures.Future[list[T.SymbolInformation | T.WorkspaceSymbol]]:
        return self._submit(self._workspace_symbols(query))

    def switch_source_header(self, uri: str) -> concurrent.futures.Future[str | None]:
        """clangd's ``textDocument/switchSourceHeader``: the URI of the header of a source
        file (or the source of a header), ``None`` if unknown. No capability announces it, so
        every ready server of the document's language is asked; one that does not know the
        method counts as "no answer". Disable with the feature name ``switch_source_header``."""
        return self._submit(self._switch_source_header(uri))

    def stop(self) -> concurrent.futures.Future[None]:
        """Shut every server down (``shutdown`` ≤ 2 s → ``exit`` → kill tree)."""
        self._closed = True
        return self._runtime.submit(self._stop_all())

    # == plumbing ===========================================================================
    def _post(self, fn: Callable[..., None], *args: Any) -> None:
        if self._closed:
            return
        try:
            self._runtime.call_soon(functools.partial(self._guard, fn, *args))
        except RuntimeError:
            log.debug("LSP manager: loop not running, dropped %s", fn.__name__)

    @staticmethod
    def _guard(fn: Callable[..., None], *args: Any) -> None:
        try:
            fn(*args)
        except Exception:
            log.exception("LSP manager: %s failed", fn.__name__)

    def _submit[R](self, coro: Coroutine[Any, Any, R]) -> concurrent.futures.Future[R]:
        return self._runtime.submit(coro)

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _emit(self, ev: LspEvent) -> None:
        try:
            self._sink(ev)
        except Exception:
            log.exception("LSP event sink failed for %r", type(ev).__name__)

    def _set_state(self, srv: _Server, state: ServerState, message: str = "", **kw: Any) -> None:
        srv.state = state
        if self._servers.get(srv.name) is srv:
            self._states = {**self._states, srv.name: state}
        self._update_triggers()
        self._emit(ServerStateEvent(srv.name, state, message, **kw))

    def _update_triggers(self) -> None:
        out: dict[str, tuple[set[str], set[str]]] = {}
        for srv in self._servers.values():
            c = srv.ready_client()
            if c is None:
                continue
            comp, sig = caps_mod.trigger_characters(c.capabilities)
            for lang in srv.spec.languages:
                a, b = out.setdefault(lang, (set(), set()))
                if c.supports("completion"):
                    a.update(comp)
                if c.supports("signature_help"):
                    b.update(sig)
        self._triggers = {k: (frozenset(a), frozenset(b)) for k, (a, b) in out.items()}

    def _server_of(self, client: LanguageClient) -> _Server | None:
        srv = self._servers.get(client.name)
        return srv if srv is not None and srv.client is client else None

    def _doc(self, uri: str) -> _Doc | None:
        return self._docs.get(uri_key(uri))

    def _servers_for(self, language_id: str) -> list[_Server]:
        return [s for s in self._servers.values() if s.spec.handles(language_id)]

    # == server lifecycle ===================================================================
    def _ensure_started(self, srv: _Server) -> None:
        if (
            self._closed
            or srv.client is not None
            or srv.gave_up
            or srv.restart_handle is not None
            or not srv.spec.enabled
        ):
            return
        command = effective_command(srv.spec, self.root)
        argv = resolve_command(
            command, self.root, search_path=self._search_path, trusted=self._trusted
        )
        if argv is None:
            srv.gave_up = True
            self._set_state(srv, "missing", missing_message(srv.name, srv.spec.command[0]))
            return
        settings = self._settings_for(srv.spec)
        client = LanguageClient(
            srv.spec, argv, self.root, self, settings=settings, single_file=self.single_file
        )
        srv.client = client
        srv.opened = set()
        self._set_state(srv, "starting", " ".join(argv))
        self._spawn(self._start(srv, client))

    async def _start(self, srv: _Server, client: LanguageClient) -> None:
        t0 = time.perf_counter()
        try:
            await client.start()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            if srv.client is client:
                self._handle_crash(srv, f"failed to start: {e!r}")
            return
        log.info(
            "LSP %s ready in %.2f s (pid %s, %s, positionEncoding %s)",
            client.name,
            time.perf_counter() - t0,
            client.pid,
            client.server_info,
            client.encoding,
        )

    # ClientHooks ---------------------------------------------------------------------------
    def on_spawned(self, client: LanguageClient) -> None:
        srv = self._server_of(client)
        if srv is not None:
            self._set_state(srv, "initializing", f"pid {client.pid}")

    def on_ready(self, client: LanguageClient) -> None:
        srv = self._server_of(client)
        if srv is None:
            return
        info = client.server_info or {}
        label = " ".join(x for x in (info.get("name"), info.get("version")) if x)
        self._set_state(srv, "running", label or client.name)
        for doc in list(self._docs.values()):
            if srv.spec.handles(doc.language_id):
                self._open_on(srv, client, doc)

    def on_exit(self, client: LanguageClient, returncode: int | None, message: str) -> None:
        srv = self._server_of(client)
        if srv is not None:
            self._handle_crash(srv, message)

    def _handle_crash(self, srv: _Server, message: str) -> None:
        srv.client = None
        srv.opened = set()
        self._clear_diagnostics(srv)
        now = time.monotonic()
        srv.crashes.append(now)
        while srv.crashes and now - srv.crashes[0] > CRASH_WINDOW:
            srv.crashes.popleft()
        if self._closed:
            return
        log.warning("LSP %s crashed: %s", srv.name, message)
        if len(srv.crashes) >= MAX_CRASHES:
            srv.gave_up = True
            self._set_state(
                srv,
                "crashed",
                f"{message}\n(gave up after {MAX_CRASHES} crashes in {CRASH_WINDOW:.0f} s)",
            )
            return
        delay = RESTART_BACKOFF * 2 ** (len(srv.crashes) - 1)
        srv.restart_handle = self._loop.call_later(delay, self._restart, srv)
        self._set_state(srv, "crashed", message, will_restart=True)

    def _restart(self, srv: _Server) -> None:
        srv.restart_handle = None
        if any(srv.spec.handles(d.language_id) for d in self._docs.values()):
            self._ensure_started(srv)

    def _clear_diagnostics(self, srv: _Server) -> None:
        for key in list(srv.raw_diagnostics):
            doc = self._docs.get(key)
            uri = doc.uri if doc is not None else key
            srv.diag_seq[key] = srv.diag_seq.get(key, 0) + 1
            self._emit(DiagnosticsEvent(uri, srv.name, None, []))
        srv.raw_diagnostics.clear()
        srv.diag_origin.clear()

    async def _stop_server(self, srv: _Server) -> None:
        if srv.restart_handle is not None:
            srv.restart_handle.cancel()
            srv.restart_handle = None
        client, srv.client = srv.client, None
        srv.opened = set()
        if client is None:
            return
        try:
            await client.stop()
        finally:
            if srv.client is None:  # not restarted meanwhile
                self._set_state(srv, "stopped")

    async def _stop_all(self) -> None:
        self._closed = True
        for doc in self._docs.values():
            if doc.flush_handle is not None:
                doc.flush_handle.cancel()
        await asyncio.gather(
            *(self._stop_server(s) for s in self._servers.values()), return_exceptions=True
        )
        for t in list(self._tasks):
            t.cancel()

    def _settings_for(self, spec: ServerSpec) -> dict[str, Any]:
        overlays = [
            tree
            for _name, (language, tree) in sorted(self._overlays.items())
            if language in spec.languages
        ]
        return effective_settings(
            spec, self.root, search_path=self._search_path, overlays=overlays, trusted=self._trusted
        )

    @staticmethod
    def _send_settings(c: LanguageClient, settings: dict[str, Any]) -> None:
        c.settings = settings
        params: T.DidChangeConfigurationParams = {"settings": dict(settings)}
        c.notify("workspace/didChangeConfiguration", params)

    def _set_overlay(self, name: str, settings: Mapping[str, Any] | None, language: str) -> None:
        old = self._overlays.get(name)
        if settings is None:
            self._overlays.pop(name, None)
        else:
            self._overlays[name] = (language, settings)
        affected = {language} | ({old[0]} if old is not None else set())
        for srv in self._servers.values():
            c = srv.client
            if c is None or not affected & set(srv.spec.languages):
                continue  # not started: the overlay is applied when it starts
            new = self._settings_for(srv.spec)
            if new == c.settings:
                continue
            if c.running:
                self._send_settings(c, new)
            else:  # still starting: its workspace/configuration requests get the new tree
                c.settings = new

    def _set_trusted(self, trusted: bool) -> None:
        if trusted == self._trusted:
            return
        self._trusted = trusted
        for srv in self._servers.values():
            if srv.restart_handle is not None:
                srv.restart_handle.cancel()
            old_client = srv.client
            srv.client, srv.restart_handle, srv.opened = None, None, set()
            self._clear_diagnostics(srv)
            if old_client is not None:
                self._spawn(old_client.stop())
            srv.gave_up = False
            srv.crashes.clear()
            self._set_state(srv, "stopped", "folder trust changed")
        for srv in self._servers.values():
            if any(srv.spec.handles(d.language_id) for d in self._docs.values()):
                self._ensure_started(srv)

    def _update_specs(self, specs: list[ServerSpec]) -> None:
        new = {s.name: s for s in specs}
        for name in list(self._servers):
            if name not in new:
                srv = self._servers.pop(name)
                self._clear_diagnostics(srv)  # else its problems stay in the UI for good
                self._spawn(self._stop_server(srv))
        servers: dict[str, _Server] = {}
        for spec in specs:
            srv = self._servers.get(spec.name)
            if srv is None:
                srv = _Server(spec)
            elif not srv.spec.same_process(spec):
                if srv.restart_handle is not None:
                    srv.restart_handle.cancel()
                old_client = srv.client
                srv.client, srv.restart_handle, srv.opened = None, None, set()
                self._clear_diagnostics(srv)
                if old_client is not None:
                    self._spawn(old_client.stop())
                srv.spec, srv.gave_up = spec, False
                srv.crashes.clear()
                self._set_state(srv, "stopped", "configuration changed")
            else:
                old_spec, srv.spec = srv.spec, spec
                c = srv.ready_client()
                if c is not None and dict(old_spec.settings) != dict(spec.settings):
                    self._send_settings(c, self._settings_for(spec))
                if "diagnostics" in spec.disabled_features - old_spec.disabled_features:
                    self._clear_diagnostics(srv)
            servers[spec.name] = srv
        self._servers = servers
        self._states = {n: s.state for n, s in servers.items()}
        self._update_triggers()
        for srv in servers.values():
            if any(srv.spec.handles(d.language_id) for d in self._docs.values()):
                self._ensure_started(srv)

    # == document sync ======================================================================
    def _open(self, uri: str, language_id: str, text: str, stamp: int | None = None) -> None:
        key = uri_key(uri)
        old = self._docs.get(key)
        if old is not None:
            if old.language_id == language_id:
                self._resync(uri, text, stamp)
                return
            self._close(uri)
        doc = _Doc(uri, key, language_id, DocumentMirror(text), stamp=stamp, synced_stamp=stamp)
        self._docs[key] = doc
        for srv in self._servers_for(language_id):
            c = srv.ready_client()
            if c is not None:
                self._open_on(srv, c, doc)
            else:
                self._ensure_started(srv)

    def _open_on(self, srv: _Server, client: LanguageClient, doc: _Doc) -> None:
        self._flush(doc)  # other servers must not miss edits made before this point
        if not caps_mod.wants_open_close(client.capabilities):
            return
        item: T.TextDocumentItem = {
            "uri": doc.uri,
            "languageId": wire_language_id(doc.language_id, doc.uri),
            "version": doc.version,
            "text": doc.mirror.text,
        }
        params: T.DidOpenTextDocumentParams = {"textDocument": item}
        client.notify("textDocument/didOpen", params)
        srv.opened.add(doc.key)

    def _change_many(
        self, uri: str, edits: list[tuple[int, int, str, str]], stamp: int | None = None
    ) -> None:
        for edit in edits:
            self._change(uri, *edit, stamp)

    def _change(
        self, uri: str, line: int, col: int, deleted: str, inserted: str, stamp: int | None = None
    ) -> None:
        doc = self._doc(uri)
        if doc is None:
            return
        doc.stamp = stamp
        if doc.desynced:
            return
        change = doc.mirror.apply(line, col, deleted, inserted)
        if change is None:
            log.warning(
                "LSP mirror of %s out of sync at %d:%d (deleted %r)", uri, line, col, deleted[:40]
            )
            self._flush(doc)
            doc.desynced = True
            self._emit(ResyncNeededEvent(doc.uri, f"edit at {line}:{col} does not match"))
            return
        doc.pending.append(change)
        if doc.flush_handle is not None:
            doc.flush_handle.cancel()
        doc.flush_handle = self._loop.call_later(self._debounce, self._flush, doc)

    def _opened_clients(self, doc: _Doc) -> list[tuple[_Server, LanguageClient]]:
        out: list[tuple[_Server, LanguageClient]] = []
        for srv in self._servers.values():
            c = srv.ready_client()
            if c is not None and doc.key in srv.opened:
                out.append((srv, c))
        return out

    def _flush(self, doc: _Doc) -> None:
        if doc.flush_handle is not None:
            doc.flush_handle.cancel()
            doc.flush_handle = None
        if not doc.pending:
            return
        changes, doc.pending = doc.pending, []
        doc.version += 1
        doc.synced_stamp = doc.stamp
        for _srv, c in self._opened_clients(doc):
            kind = caps_mod.sync_kind(c.capabilities)
            if kind == T.TextDocumentSyncKind.None_:
                continue
            content: list[T.TextDocumentContentChangeEvent]
            if kind == T.TextDocumentSyncKind.Incremental:
                content = []
                for ch in changes:
                    (sl, sc), (el, ec) = ch.range(c.encoding)
                    rng: T.Range = {
                        "start": {"line": sl, "character": sc},
                        "end": {"line": el, "character": ec},
                    }
                    content.append({"range": rng, "text": ch.inserted})
            else:
                content = [{"text": doc.mirror.text}]
            self._send_change(c, doc, content)

    @staticmethod
    def _send_change(
        c: LanguageClient, doc: _Doc, content: list[T.TextDocumentContentChangeEvent]
    ) -> None:
        params: T.DidChangeTextDocumentParams = {
            "textDocument": {"uri": doc.uri, "version": doc.version},
            "contentChanges": content,
        }
        c.notify("textDocument/didChange", params)

    def _resync(self, uri: str, text: str, stamp: int | None = None) -> None:
        doc = self._doc(uri)
        if doc is None:
            return
        if stamp is not None:
            doc.stamp = stamp
        doc.synced_stamp = doc.stamp
        if doc.flush_handle is not None:
            doc.flush_handle.cancel()
            doc.flush_handle = None
        doc.pending = []
        doc.desynced = False
        doc.mirror.set_text(text)
        doc.version += 1
        for _srv, c in self._opened_clients(doc):
            if caps_mod.sync_kind(c.capabilities) != T.TextDocumentSyncKind.None_:
                self._send_change(c, doc, [{"text": text}])

    def _save(self, uri: str, text: str | None) -> None:
        doc = self._doc(uri)
        if doc is None:
            return
        self._flush(doc)
        if text is not None and text != doc.mirror.text:
            self._resync(uri, text)
        for _srv, c in self._opened_clients(doc):
            send, include = caps_mod.save_options(c.capabilities)
            if not send:
                continue
            params: T.DidSaveTextDocumentParams = {"textDocument": {"uri": doc.uri}}
            if include:
                params["text"] = doc.mirror.text
            c.notify("textDocument/didSave", params)

    def _close(self, uri: str) -> None:
        doc = self._docs.pop(uri_key(uri), None)
        if doc is None:
            return
        if doc.flush_handle is not None:
            doc.flush_handle.cancel()
        for srv in self._servers.values():
            c = srv.ready_client()
            if c is not None and doc.key in srv.opened:
                params: T.DidCloseTextDocumentParams = {"textDocument": {"uri": doc.uri}}
                c.notify("textDocument/didClose", params)
            srv.opened.discard(doc.key)
            srv.raw_diagnostics.pop(doc.key, None)
            srv.diag_origin.pop(doc.key, None)

    def _files_changed(self, changes: list[tuple[str, int]]) -> None:
        for srv in self._servers.values():
            c = srv.ready_client()
            if c is None:
                continue
            watchers: list[T.FileSystemWatcher] = []
            for reg in c.registrations.values():
                if reg.get("method") == "workspace/didChangeWatchedFiles":
                    opts = cast(
                        T.DidChangeWatchedFilesRegistrationOptions, reg.get("registerOptions") or {}
                    )
                    watchers.extend(opts.get("watchers") or [])
            if not watchers:
                continue
            events: list[T.FileEvent] = [
                {"uri": uri, "type": typ}
                for uri, typ in changes
                if any(self._watch_match(w, uri, typ) for w in watchers)
            ]
            if events:
                params: T.DidChangeWatchedFilesParams = {"changes": events}
                c.notify("workspace/didChangeWatchedFiles", params)

    def _watch_match(self, w: T.FileSystemWatcher, uri: str, typ: int) -> bool:
        try:
            return self._watch_match_unsafe(w, uri, typ)
        except KeyError, TypeError, AttributeError, ValueError:
            return False  # a malformed watcher from the server matches nothing

    def _watch_match_unsafe(self, w: T.FileSystemWatcher, uri: str, typ: int) -> bool:
        kind = w.get("kind", T.WatchKind.Create | T.WatchKind.Change | T.WatchKind.Delete)
        bit = {
            T.FileChangeType.Created: T.WatchKind.Create,
            T.FileChangeType.Changed: T.WatchKind.Change,
            T.FileChangeType.Deleted: T.WatchKind.Delete,
        }.get(typ, 0)
        if not kind & bit:
            return False
        path = uri_to_path(uri)
        if path is None:
            return False
        pattern = w["globPattern"]
        if isinstance(pattern, str):
            candidates = [path.as_posix()]
            with contextlib.suppress(ValueError):
                candidates.append(normalize_path(path).relative_to(self.root).as_posix())
            return any(glob_match(pattern, p) for p in candidates)
        base = pattern["baseUri"]
        base_uri = base if isinstance(base, str) else base["uri"]
        base_path = uri_to_path(base_uri)
        if base_path is None:
            return False
        try:
            rel = normalize_path(path).relative_to(normalize_path(base_path))
        except ValueError:
            return False
        return glob_match(pattern["pattern"], rel.as_posix())

    # == notifications & requests from servers ==============================================
    def on_notification(self, client: LanguageClient, method: str, params: Any) -> None:
        srv = self._server_of(client)
        if srv is None:
            return
        if method == "textDocument/publishDiagnostics":
            self._on_diagnostics(srv, client, cast(T.PublishDiagnosticsParams, params))
        elif method == "window/logMessage":
            lm = cast(T.LogMessageParams, params)
            log.debug("LSP %s log: %s", srv.name, lm.get("message"))
            self._emit(LogMessageEvent(srv.name, lm.get("type", 4), lm.get("message", "")))
        elif method == "window/showMessage":
            sm = cast(T.ShowMessageParams, params)
            self._emit(ShowMessageEvent(srv.name, sm.get("type", 3), sm.get("message", "")))
        elif method == "$/progress":
            self._on_progress(srv, cast(T.ProgressParams, params))
        elif method not in ("telemetry/event", "$/logTrace"):
            log.debug("LSP %s: ignored notification %s", srv.name, method)

    def _on_progress(self, srv: _Server, params: T.ProgressParams) -> None:
        value = params.get("value")
        if not isinstance(value, dict) or value.get("kind") not in ("begin", "report", "end"):
            return
        v = cast(dict[str, Any], value)
        self._emit(
            ProgressEvent(
                srv.name,
                params["token"],
                v["kind"],
                title=v.get("title"),
                message=v.get("message"),
                percentage=v.get("percentage"),
                cancellable=bool(v.get("cancellable", False)),
            )
        )

    def _on_diagnostics(
        self, srv: _Server, client: LanguageClient, params: T.PublishDiagnosticsParams
    ) -> None:
        if not client.supports("diagnostics"):
            return
        uri = params["uri"]
        key = uri_key(uri)
        raw = list(params.get("diagnostics") or [])
        srv.raw_diagnostics[key] = raw
        seq = srv.diag_seq.get(key, 0) + 1
        srv.diag_seq[key] = seq
        version = params.get("version")

        async def convert_and_emit() -> None:
            out = await self._to_utf8(client, lambda m: convert.diagnostics(m, uri, raw))
            if srv.diag_seq.get(key) != seq:
                return  # a newer publish (or a crash) overtook this one
            srv.diag_origin[key] = {id(c): (c, r) for c, r in zip(out, raw, strict=True)}
            doc = self._docs.get(key)
            self._emit(DiagnosticsEvent(doc.uri if doc else uri, srv.name, version, out))

        self._spawn(convert_and_emit())

    async def on_request(self, client: LanguageClient, method: str, params: Any) -> Any:
        srv = self._server_of(client)
        if srv is None:
            raise ResponseError(ErrorCode.INTERNAL_ERROR, "server was replaced")
        if method == "workspace/applyEdit":
            return await self._apply_edit(srv, client, cast(T.ApplyWorkspaceEditParams, params))
        if method == "window/showMessageRequest":
            smr = cast(T.ShowMessageRequestParams, params)
            fut: asyncio.Future[Any] = self._loop.create_future()
            reply = once(functools.partial(self._reply_threadsafe, fut))
            self._emit(
                ShowMessageRequest(
                    srv.name,
                    smr.get("type", 3),
                    smr.get("message", ""),
                    list(smr.get("actions") or []),
                    _reply=lambda action: reply(action),
                )
            )
            return await fut
        raise ResponseError(ErrorCode.METHOD_NOT_FOUND, f"unsupported request: {method}")

    async def _apply_edit(
        self, srv: _Server, client: LanguageClient, params: T.ApplyWorkspaceEditParams
    ) -> T.ApplyWorkspaceEditResult:
        raw = params.get("edit") or {}
        stale = self._stale(raw)
        if stale is not None:  # computed for text the server no longer has: never shown
            log.info("LSP %s: workspace/applyEdit refused: %s", srv.name, stale)
            return {"applied": False, "failureReason": stale}
        edit = await self._to_utf8(client, lambda m: convert.workspace_edit(m, raw))
        stale = self._stale(raw)  # typing went on while files were read for the conversion
        if stale is not None:
            return {"applied": False, "failureReason": stale}
        stamps: dict[str, int | None] = {}
        for uri in _edit_uris(raw):
            doc = self._doc(uri)
            if doc is not None:  # the text the server has (typing not yet sent is newer)
                stamps[self._ui_uri(uri)] = doc.synced_stamp
        fut: asyncio.Future[Any] = self._loop.create_future()
        reply = once(functools.partial(self._reply_threadsafe, fut))

        def answer(applied: bool, failure: str | None = None) -> None:
            res: T.ApplyWorkspaceEditResult = {"applied": bool(applied)}
            if failure:
                res["failureReason"] = failure
            reply(res)

        self._emit(
            ApplyEditRequest(srv.name, edit, params.get("label"), stamps=stamps, _reply=answer)
        )
        return await fut

    def _raise_if_stale(self, edit: Any) -> None:
        reason = self._stale(edit)
        if reason is not None:
            raise StaleEditError(reason)

    def _stale(self, edit: Any) -> str | None:
        """Why ``edit`` (as the server sent it) does not fit the open documents' text: a
        ``TextDocumentEdit`` for a version other than the document's current one (or with
        edits not yet sent to the server), or a document out of sync. None: it fits (or
        names no versions)."""
        if not isinstance(edit, dict):
            return None
        for uri in _edit_uris(edit):
            doc = self._doc(uri)
            if doc is not None and doc.desynced:
                return f"{_name(uri)}: the language server's copy is out of sync — run it again"
        for ch in edit.get("documentChanges") or []:
            if not isinstance(ch, dict) or "kind" in ch:
                continue
            td = ch.get("textDocument") or {}
            version = td.get("version")
            doc = self._doc(str(td.get("uri", "")))
            if doc is None or not isinstance(version, int) or isinstance(version, bool):
                continue  # not open (the file on disk is meant) or no version given
            if version != doc.version:
                return f"{_name(doc.uri)}: the file changed — run it again"
        return None

    def _reply_threadsafe(self, fut: asyncio.Future[Any], value: Any) -> None:
        def settle() -> None:
            if not fut.done():
                fut.set_result(value)

        try:
            self._loop.call_soon_threadsafe(settle)
        except RuntimeError:
            log.debug("LSP reply after loop shutdown dropped")

    # == position conversion ================================================================
    def _open_line(self, uri: str, n: int) -> str | None:
        doc = self._docs.get(uri_key(uri))
        return doc.mirror.line(n) if doc is not None else None

    def _from_utf8(self, client: LanguageClient) -> PositionMapper:
        return PositionMapper(client.encoding, to_utf8=False, lines=self._open_line)

    async def _to_utf8[R](self, client: LanguageClient, fn: Callable[[PositionMapper], R]) -> R:
        if client.encoding == "utf-8":
            return fn(
                PositionMapper("utf-8", to_utf8=True, lines=self._open_line, uris=self._ui_uri)
            )
        collector = UriCollector(client.encoding)
        fn(collector)
        missing = sorted(u for u in collector.uris if uri_key(u) not in self._docs)
        files: dict[str, list[str] | None] = {}
        if missing:
            files = await self._loop.run_in_executor(None, _read_lines, missing)

        def lines(uri: str, n: int) -> str | None:
            doc = self._docs.get(uri_key(uri))
            if doc is not None:
                return doc.mirror.line(n)
            content = files.get(uri)
            return content[n] if content is not None and 0 <= n < len(content) else None

        return fn(PositionMapper(client.encoding, to_utf8=True, lines=lines, uris=self._ui_uri))

    def _ui_uri(self, uri: str) -> str:
        """The URI the UI knows: the open document's, else one canonical spelling."""
        doc = self._docs.get(uri_key(uri))
        if doc is not None:
            return doc.uri
        path = uri_to_path(uri)
        return path_to_uri(path) if path is not None and path.is_absolute() else uri

    # == request routing ====================================================================
    async def _capable(self, uri: str | None, feature: str) -> list[tuple[_Server, LanguageClient]]:
        """Servers for ``uri``'s language (all servers for workspace requests) that are ready
        and offer ``feature``; waits for servers that are still starting. Flushes pending
        changes (of ``uri``, or of all documents) last."""
        doc = self._doc(uri) if uri is not None else None
        if doc is not None:
            candidates = self._servers_for(doc.language_id)
        else:
            candidates = [s for s in self._servers.values() if s.client is not None]
        clients = [(s, s.client) for s in candidates if s.client is not None]
        ready = await asyncio.gather(*(self._wait_ready(c) for _s, c in clients))
        out = [
            (s, c)
            for (s, c), ok in zip(clients, ready, strict=True)
            if ok and s.client is c and c.supports(feature)
        ]
        self._flush_for(doc)
        return out

    async def _wait_ready(self, client: LanguageClient) -> bool:
        """A starting server delays a request by at most ``request_timeout``."""
        try:
            return await asyncio.wait_for(client.wait_ready(), self._timeout)
        except TimeoutError:
            return False

    def _flush_for(self, doc: _Doc | None) -> None:
        """Before a request: flush ``doc``, or every document for workspace requests."""
        for d in [doc] if doc is not None else list(self._docs.values()):
            self._flush(d)

    async def _first[R, D](
        self,
        servers: list[tuple[_Server, LanguageClient]],
        ask: Callable[[_Server, LanguageClient], Awaitable[R | None]],
        is_empty: Callable[[R], bool],
        default: D,
    ) -> R | D:
        """Ask all ``servers`` at once; first non-empty answer in configured order wins."""
        if not servers:
            return default
        tasks = [asyncio.ensure_future(ask(s, c)) for s, c in servers]
        fallback: R | None = None
        errors: list[BaseException] = []
        try:
            for (srv, _c), task in zip(servers, tasks, strict=True):
                try:
                    result = await task
                except (ResponseError, ServerNotRunning, TimeoutError) as e:
                    if not (isinstance(e, ResponseError) and e.code in _SOFT_ERRORS):
                        log.info("LSP %s: request failed: %r", srv.name, e)
                        errors.append(e)
                    continue
                if result is None:
                    continue
                if not is_empty(result):
                    return result
                if fallback is None:
                    fallback = result
            if fallback is not None:
                return fallback
            if errors and len(errors) == len(tasks):
                raise errors[0]
            return default
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()

    async def _gather[R](
        self,
        servers: list[tuple[_Server, LanguageClient]],
        ask: Callable[[_Server, LanguageClient], Awaitable[list[R]]],
    ) -> list[R]:
        """Ask all ``servers`` at once and concatenate their answers in configured order."""
        results = await asyncio.gather(*(ask(s, c) for s, c in servers), return_exceptions=True)
        out: list[R] = []
        for (srv, _c), res in zip(servers, results, strict=True):
            if isinstance(res, BaseException):
                if isinstance(res, asyncio.CancelledError):
                    raise res
                if not (isinstance(res, ResponseError) and res.code in _SOFT_ERRORS):
                    log.info("LSP %s: request failed: %r", srv.name, res)
                continue
            out.extend(res)
        return out

    def _remember(self, converted: Any, origin: _Origin) -> None:
        self._origins[id(converted)] = (converted, origin)
        while len(self._origins) > ORIGINS_LIMIT:
            self._origins.popitem(last=False)

    def _origin(self, obj: Any) -> _Origin | None:
        hit = self._origins.get(id(obj))
        if hit is None or hit[0] is not obj:
            return None
        return hit[1]

    def _tdp(self, c: LanguageClient, uri: str, pos: T.Position) -> T.TextDocumentPositionParams:
        return {"textDocument": {"uri": uri}, "position": self._from_utf8(c).pos(uri, pos)}

    # == request implementations ============================================================
    async def _completion(
        self, uri: str, pos: T.Position, context: T.CompletionContext | None
    ) -> T.CompletionList | None:
        async def ask(srv: _Server, c: LanguageClient) -> T.CompletionList | None:
            params = cast(T.CompletionParams, self._tdp(c, uri, pos))
            if context is not None:
                params["context"] = context
            raw = await c.request("textDocument/completion", params, timeout=self._timeout)
            lst = convert.normalize_completion(raw)
            if lst is None:
                return None
            out = await self._to_utf8(c, lambda m: convert.completion_list(m, uri, lst))
            for conv, orig in zip(out["items"], lst["items"], strict=True):
                self._remember(conv, _Origin(srv.name, c, uri, orig))
            return out

        servers = await self._capable(uri, "completion")
        return await self._first(servers, ask, lambda r: not r["items"], None)

    async def _completion_resolve(self, item: T.CompletionItem) -> T.CompletionItem:
        origin = self._origin(item)
        if (
            origin is None
            or not origin.client.running
            or not origin.client.supports("completion_resolve")
        ):
            return item
        c = origin.client
        raw = await c.request("completionItem/resolve", origin.raw, timeout=self._timeout)
        if not isinstance(raw, dict):
            return item
        resolved = cast(T.CompletionItem, raw)
        out = await self._to_utf8(c, lambda m: convert.completion_item(m, origin.uri, resolved))
        self._remember(out, _Origin(origin.server, c, origin.uri, resolved))
        return out

    async def _hover(self, uri: str, pos: T.Position) -> T.Hover | None:
        async def ask(srv: _Server, c: LanguageClient) -> T.Hover | None:
            raw = await c.request(
                "textDocument/hover", self._tdp(c, uri, pos), timeout=self._timeout
            )
            if not isinstance(raw, dict) or "contents" not in raw:
                return None
            h = cast(T.Hover, raw)
            return await self._to_utf8(c, lambda m: convert.hover(m, uri, h))

        servers = await self._capable(uri, "hover")
        return await self._first(servers, ask, _hover_empty, None)

    async def _signature_help(
        self, uri: str, pos: T.Position, context: T.SignatureHelpContext | None
    ) -> T.SignatureHelp | None:
        async def ask(srv: _Server, c: LanguageClient) -> T.SignatureHelp | None:
            params = cast(T.SignatureHelpParams, self._tdp(c, uri, pos))
            if context is not None:
                params["context"] = context
            raw = await c.request("textDocument/signatureHelp", params, timeout=self._timeout)
            if not isinstance(raw, dict):
                return None
            sh = cast(T.SignatureHelp, raw)
            return convert.signature_help(self._label_mapper(c, to_utf8=True), sh)

        servers = await self._capable(uri, "signature_help")
        return await self._first(servers, ask, lambda r: not r.get("signatures"), None)

    @staticmethod
    def _label_mapper(c: LanguageClient, *, to_utf8: bool) -> PositionMapper:
        return PositionMapper(c.encoding, to_utf8=to_utf8, lines=lambda _u, _n: None)

    async def _locations(
        self,
        feature: str,
        method: str,
        uri: str,
        pos: T.Position,
        extra: dict[str, Any] | None = None,
    ) -> list[T.Location]:
        async def ask(srv: _Server, c: LanguageClient) -> list[T.Location]:
            params: dict[str, Any] = {**self._tdp(c, uri, pos), **(extra or {})}
            raw = await c.request(method, params, timeout=self._timeout)
            return await self._to_utf8(c, lambda m: convert.locations(m, raw))

        servers = await self._capable(uri, feature)
        return await self._first(servers, ask, lambda r: not r, [])

    async def _prepare_rename(self, uri: str, pos: T.Position) -> T.PrepareRenameResult | None:
        async def ask(srv: _Server, c: LanguageClient) -> T.PrepareRenameResult | None:
            if not c.supports("prepare_rename"):
                return {"defaultBehavior": True}
            raw = await c.request(
                "textDocument/prepareRename", self._tdp(c, uri, pos), timeout=self._timeout
            )
            return await self._to_utf8(c, lambda m: convert.prepare_rename(m, uri, raw))

        servers = await self._capable(uri, "rename")
        return await self._first(servers, ask, lambda r: False, None)

    async def _rename(self, uri: str, pos: T.Position, new_name: str) -> T.WorkspaceEdit | None:
        async def ask(srv: _Server, c: LanguageClient) -> T.WorkspaceEdit | None:
            params = {**self._tdp(c, uri, pos), "newName": new_name}
            raw = await c.request("textDocument/rename", params, timeout=self._timeout)
            if not isinstance(raw, dict):
                return None
            edit = cast(T.WorkspaceEdit, raw)
            self._raise_if_stale(edit)
            return await self._to_utf8(c, lambda m: convert.workspace_edit(m, edit))

        servers = await self._capable(uri, "rename")
        return await self._first(
            servers, ask, lambda r: not (r.get("changes") or r.get("documentChanges")), None
        )

    async def _formatting(
        self, uri: str, rng: T.Range | None, options: T.FormattingOptions
    ) -> list[T.TextEdit]:
        feature = "formatting" if rng is None else "range_formatting"

        async def ask(srv: _Server, c: LanguageClient) -> list[T.TextEdit] | None:
            params: dict[str, Any] = {"textDocument": {"uri": uri}, "options": options}
            method = "textDocument/formatting"
            if rng is not None:
                params["range"] = convert.range_(self._from_utf8(c), uri, rng)
                method = "textDocument/rangeFormatting"
            raw = await c.request(method, params, timeout=self._timeout)
            if raw is None:
                return None
            return await self._to_utf8(c, lambda m: convert.text_edits(m, uri, raw))

        servers = await self._capable(uri, feature)
        return await self._first(servers, ask, lambda r: not r, [])

    async def _code_actions(
        self,
        uri: str,
        rng: T.Range,
        diagnostics: list[T.Diagnostic] | None,
        only: Sequence[str] | None,
        trigger_kind: int | None,
    ) -> list[T.CodeAction | T.Command]:
        key = uri_key(uri)

        async def ask(srv: _Server, c: LanguageClient) -> list[T.CodeAction | T.Command]:
            m = self._from_utf8(c)
            r = convert.range_(m, uri, rng)
            if diagnostics is None:
                diags = [d for d in srv.raw_diagnostics.get(key, []) if _overlaps(d["range"], r)]
            else:
                origins = srv.diag_origin.get(key, {})
                foreign = {
                    id(d)
                    for s in self._servers.values()
                    if s is not srv
                    for d, _raw in s.diag_origin.get(key, {}).values()
                }
                diags = []
                for d in diagnostics:
                    hit = origins.get(id(d))
                    if hit is not None and hit[0] is d:
                        diags.append(hit[1])
                    elif id(d) not in foreign:
                        diags.append(convert.diagnostic(m, uri, d))
            ctx: T.CodeActionContext = {"diagnostics": diags}
            if only:
                ctx["only"] = list(only)
            if trigger_kind is not None:
                ctx["triggerKind"] = trigger_kind
            params: T.CodeActionParams = {"textDocument": {"uri": uri}, "range": r, "context": ctx}
            raw = await c.request("textDocument/codeAction", params, timeout=self._timeout)
            out: list[T.CodeAction | T.Command] = []
            for item in raw if isinstance(raw, list) else []:
                if convert.is_command(item):
                    out.append(cast(T.Command, item))
                    self._remember(item, _Origin(srv.name, c, uri, item))
                    continue
                action = cast(T.CodeAction, item)
                conv = await self._to_utf8(c, lambda mm, a=action: convert.code_action(mm, uri, a))
                self._remember(conv, _Origin(srv.name, c, uri, action))
                out.append(conv)
            return out

        servers = await self._capable(uri, "code_actions")
        return await self._gather(servers, ask)

    async def _code_action_resolve(self, action: T.CodeAction) -> T.CodeAction:
        origin = self._origin(action)
        if (
            origin is None
            or not origin.client.running
            or not origin.client.supports("code_action_resolve")
        ):
            return action
        c = origin.client
        raw = await c.request("codeAction/resolve", origin.raw, timeout=self._timeout)
        if not isinstance(raw, dict):
            return action
        resolved = cast(T.CodeAction, raw)
        self._raise_if_stale(resolved.get("edit"))
        out = await self._to_utf8(c, lambda m: convert.code_action(m, origin.uri, resolved))
        self._remember(out, _Origin(origin.server, c, origin.uri, resolved))
        return out

    async def _execute_command(self, command: str, arguments: list[Any] | None) -> Any:
        target: LanguageClient | None = None
        for srv in self._servers.values():
            c = srv.client
            if c is None or not await self._wait_ready(c) or not c.supports("execute_command"):
                continue
            if command in _commands_of(c):
                target = c
                break
        if target is None:
            raise ResponseError(ErrorCode.METHOD_NOT_FOUND, f"no server provides {command!r}")
        self._flush_for(None)  # commands usually act on documents
        params: T.ExecuteCommandParams = {"command": command}
        if arguments is not None:
            params["arguments"] = arguments
        return await target.request("workspace/executeCommand", params, timeout=self._timeout)

    async def _document_symbols(
        self, uri: str
    ) -> list[T.DocumentSymbol] | list[T.SymbolInformation]:
        async def ask(
            srv: _Server, c: LanguageClient
        ) -> list[T.DocumentSymbol] | list[T.SymbolInformation]:
            params: T.DocumentSymbolParams = {"textDocument": {"uri": uri}}
            raw = await c.request("textDocument/documentSymbol", params, timeout=self._timeout)
            return await self._to_utf8(c, lambda m: convert.document_symbols(m, uri, raw))

        servers = await self._capable(uri, "document_symbols")
        empty: list[T.DocumentSymbol] = []
        return await self._first(servers, ask, lambda r: not r, empty)

    async def _workspace_symbols(self, query: str) -> list[T.SymbolInformation | T.WorkspaceSymbol]:
        async def ask(
            srv: _Server, c: LanguageClient
        ) -> list[T.SymbolInformation | T.WorkspaceSymbol]:
            params: T.WorkspaceSymbolParams = {"query": query}
            raw = await c.request("workspace/symbol", params, timeout=self._timeout)
            return await self._to_utf8(c, lambda m: convert.workspace_symbols(m, raw))

        servers = await self._capable(None, "workspace_symbols")
        return await self._gather(servers, ask)

    async def _switch_source_header(self, uri: str) -> str | None:
        doc = self._doc(uri)
        if doc is None:
            return None
        clients = [
            (s, s.client)
            for s in self._servers_for(doc.language_id)
            if s.client is not None and SWITCH_SOURCE_HEADER not in s.spec.disabled_features
        ]
        ready = await asyncio.gather(*(self._wait_ready(c) for _s, c in clients))
        servers = [
            (s, c) for (s, c), ok in zip(clients, ready, strict=True) if ok and s.client is c
        ]
        self._flush_for(doc)

        async def ask(srv: _Server, c: LanguageClient) -> str | None:
            try:
                raw = await c.request(
                    "textDocument/switchSourceHeader", {"uri": uri}, timeout=self._timeout
                )
            except ResponseError as e:
                if e.code == ErrorCode.METHOD_NOT_FOUND:
                    return None
                raise
            return self._ui_uri(raw) if isinstance(raw, str) and raw else None

        return await self._first(servers, ask, lambda r: not r, None)


def _hover_empty(h: T.Hover) -> bool:
    c = h.get("contents")
    if isinstance(c, dict):
        return not c.get("value")
    return not c


def _overlaps(a: T.Range, b: T.Range) -> bool:
    def key(p: T.Position) -> tuple[int, int]:
        return p["line"], p["character"]

    return key(a["start"]) <= key(b["end"]) and key(b["start"]) <= key(a["end"])


def _edit_uris(edit: Any) -> list[str]:
    """The documents a raw ``WorkspaceEdit`` changes with text edits."""
    if not isinstance(edit, dict):
        return []
    out = [str(u) for u in (edit.get("changes") or {})]
    for ch in edit.get("documentChanges") or []:
        if isinstance(ch, dict) and "kind" not in ch:
            out.append(str((ch.get("textDocument") or {}).get("uri", "")))
    return out


def _name(uri: str) -> str:
    path = uri_to_path(uri)
    return path.name if path is not None and path.name else uri


class StaleEditError(Exception):
    """A server's edit was computed for another version of a document than the one open
    now (``TextDocumentEdit.version``): applying it would damage the text."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.message = reason


def _commands_of(c: LanguageClient) -> set[str]:
    out = set((c.capabilities.get("executeCommandProvider") or {}).get("commands") or [])
    for reg in c.registrations.values():
        if reg.get("method") == "workspace/executeCommand":
            opts = reg.get("registerOptions") or {}
            out.update(opts.get("commands") or [])
    return out


#: line texts of recently converted closed files: path → (mtime_ns, size, lines). A server
#: answering in UTF-16 names the same closed files in answer after answer (references,
#: workspace symbols): they are read again only when they changed on disk
_LINES_CACHE: OrderedDict[str, tuple[int, int, list[str]]] = OrderedDict()
_LINES_CACHE_SIZE = 64
_LINES_LOCK = threading.Lock()


def _read_lines(uris: list[str]) -> dict[str, list[str] | None]:
    """Executor: line texts of files that are not open (for position conversion)."""
    out: dict[str, list[str] | None] = {}
    for uri in uris:
        path = uri_to_path(uri)
        out[uri] = _file_lines(path) if path is not None else None
    return out


def _file_lines(path: Path) -> list[str] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    key = str(path)
    with _LINES_LOCK:
        hit = _LINES_CACHE.get(key)
        if hit is not None and hit[:2] == (st.st_mtime_ns, st.st_size):
            _LINES_CACHE.move_to_end(key)
            return hit[2]
    try:
        data = path.read_bytes()
    except OSError:
        return None
    lines = split_lines(decode_bytes(data)[0])
    with _LINES_LOCK:
        _LINES_CACHE[key] = (st.st_mtime_ns, st.st_size, lines)
        _LINES_CACHE.move_to_end(key)
        while len(_LINES_CACHE) > _LINES_CACHE_SIZE:
            _LINES_CACHE.popitem(last=False)
    return lines
