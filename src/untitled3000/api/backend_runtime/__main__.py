"""The runner of a plugin backend (API 1.2.0): the process side of ``ctx.backend(...)``.

The editor starts it in the backend's Python (the plugin's environment or the project's
interpreter — any Python >= 3.10, which is why this file uses only the standard library and
nothing newer than 3.10)::

    python <...>/backend_runtime --plugin-dir <plugin folder> --module backend.server
                                 [--name main] [-- <args>]

(the folder is run as a script: this ``__main__.py``). It puts the plugin folder first on
``sys.path`` (instead of this folder), imports the module and calls its
``setup(server)`` with a :class:`Server`, then answers JSON-RPC 2.0 messages on
stdin / stdout (``Content-Length`` framing, like the Language Server Protocol)::

    def setup(server):
        @server.method("echo")
        def echo(params):                 # a plain function: runs in a worker thread
            return params

        @server.method("query")
        async def query(params):          # a coroutine: runs on the runner's asyncio loop
            for i, row in enumerate(rows(params["sql"])):
                server.progress({"rows": i})   # streamed to the editor's on_progress
                await asyncio.sleep(0)
            return {"done": True}

* **stdout is the protocol**: ``print`` / ``sys.stdout`` and anything written to file
  descriptor 1 (child processes too) go to stderr, which the editor shows in the Plugins
  log; stdin is ``/dev/null`` for handlers. Log with :meth:`Server.log` (or ``logging``).
* **Handlers** take one argument, the request's ``params`` (or none at all); their return
  value must be JSON. Exceptions become an error response (code -32000, the message
  ``"<Type>: <text>"``, the traceback in ``data``); raise ``server.Error(code, message,
  data)`` for an error of your own.
* **Cancellation** (``$/cancelRequest``: the editor's timeout, ``cancel_all``): a coroutine
  handler is cancelled (``asyncio.CancelledError``); a thread handler cannot be interrupted
  — check :meth:`Server.cancelled` in long loops.
* **Lifecycle**: ``$/ready`` is sent once ``setup`` returned; ``$/shutdown`` (or stdin
  closing) runs the :meth:`Server.on_shutdown` callbacks and ends the process. A
  ``setup`` that raises ends it with exit code 3 (the traceback on stderr).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import contextvars
import importlib
import inspect
import json
import os
import sys
import threading
import traceback
from collections.abc import Callable
from typing import Any

PROTOCOL = 1

# error codes: the same values as untitled3000.api.backend
METHOD_NOT_FOUND = -32601
INTERNAL_ERROR = -32603
HANDLER_ERROR = -32000
REQUEST_CANCELLED = -32800

EXIT_SETUP_FAILED = 3
EXIT_BAD_PYTHON = 4

_CHUNK = 1 << 16
EOF_GRACE_S = 3.0  # stdin closed: on_shutdown gets this long, then the process ends


class Error(Exception):
    """Raise it from a handler for an error response of your own (``code``: an int,
    ``data``: any JSON value) — :class:`untitled3000.api.BackendError` in the editor."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class _Request:
    __slots__ = ("cancelled", "id", "method", "task")

    def __init__(self, rid: Any, method: str) -> None:
        self.id = rid
        self.method = method
        self.cancelled = threading.Event()
        self.task: asyncio.Future[Any] | None = None


_current: contextvars.ContextVar[_Request | None] = contextvars.ContextVar(
    "u3k_backend_request", default=None
)


def encode_frame(obj: Any) -> bytes:
    try:
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except UnicodeEncodeError:  # lone surrogates: let json escape them
        body = json.dumps(obj, separators=(",", ":")).encode("ascii")
    return b"Content-Length: %d\r\n\r\n%s" % (len(body), body)


class FrameReader:
    """``Content-Length`` frames → decoded JSON bodies (a bad frame is skipped)."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self._need: int | None = None

    def feed(self, data: bytes) -> list[Any]:
        self._buf += data
        out: list[Any] = []
        while True:
            if self._need is None:
                end = self._buf.find(b"\r\n\r\n")
                if end < 0:
                    return out
                header = bytes(self._buf[:end])
                del self._buf[: end + 4]
                length = None
                for line in header.split(b"\r\n"):
                    name, sep, value = line.partition(b":")
                    if sep and name.strip().lower() == b"content-length":
                        try:
                            length = int(value.strip())
                        except ValueError:
                            length = None
                if length is None or length < 0:
                    _err("u3k backend: frame without a valid Content-Length skipped")
                    continue
                self._need = length
            if len(self._buf) < self._need:
                return out
            body = bytes(self._buf[: self._need])
            del self._buf[: self._need]
            self._need = None
            try:
                out.append(json.loads(body))
            except ValueError as e:
                _err(f"u3k backend: invalid JSON skipped: {e}")


def _err(text: str) -> None:
    try:
        sys.stderr.write(text + "\n")
        sys.stderr.flush()
    except (OSError, ValueError):
        pass


class Server:
    """What ``setup(server)`` gets. ``name``: the backend's name; ``args``: the extra
    arguments of ``ctx.backend(args=...)``; ``plugin_dir``: the plugin folder."""

    Error = Error

    def __init__(self, write: Callable[[bytes], None], name: str, args: list[str], plugin_dir: str):
        self.name = name
        self.args = list(args)
        self.plugin_dir = plugin_dir
        self._write = write
        self._lock = threading.Lock()
        self._handlers: dict[str, Callable[..., Any]] = {}
        self._takes_params: dict[str, bool] = {}
        self._shutdown: list[Callable[[], Any]] = []
        self._requests: dict[Any, _Request] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closing = False

    # -- for backend authors -------------------------------------------------------------
    def method(self, name: str | None = None) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Decorator: handle requests (and notifications) named ``name`` (default: the
        function's name). A plain function runs in a worker thread, a coroutine function
        on the runner's asyncio loop."""

        def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
            key = name or fn.__name__
            self._handlers[key] = fn
            self._takes_params[key] = _takes_params(fn)
            return fn

        return deco

    def notify(self, method: str, params: Any = None) -> None:
        """Send a notification to the editor (``backend.on_notification(method, fn)``).
        Safe from any thread."""
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)

    def progress(self, value: Any) -> None:
        """Stream ``value`` (any JSON) to the ``on_progress`` of the request being handled
        (a handler and what it runs, threads included). ``RuntimeError`` outside one."""
        req = _current.get()
        if req is None:
            raise RuntimeError("server.progress() is only possible while handling a request")
        self._send(
            {"jsonrpc": "2.0", "method": "$/progress", "params": {"id": req.id, "value": value}}
        )

    def cancelled(self) -> bool:
        """True once the request being handled was cancelled (False outside one)."""
        req = _current.get()
        return req is not None and req.cancelled.is_set()

    def log(self, *parts: Any) -> None:
        """Write a line to the Plugins log (stderr)."""
        _err(" ".join(str(p) for p in parts))

    def on_shutdown(self, fn: Callable[[], Any]) -> Callable[[], Any]:
        """Run ``fn()`` (or await it) when the editor stops the backend; usable as a
        decorator. Keep it short: the process is killed 2 s after the request to stop."""
        self._shutdown.append(fn)
        return fn

    # -- the protocol --------------------------------------------------------------------
    def _send(self, msg: Any) -> None:
        data = encode_frame(msg)
        # an OSError: the editor went away (stdin's EOF ends us)
        with self._lock, contextlib.suppress(OSError, ValueError):
            self._write(data)

    def _respond(self, rid: Any, result: Any) -> None:
        try:
            data = encode_frame({"jsonrpc": "2.0", "id": rid, "result": result})
        except (TypeError, ValueError) as e:
            self._error(rid, HANDLER_ERROR, f"the result is not JSON: {e}")
            return
        with self._lock, contextlib.suppress(OSError, ValueError):
            self._write(data)

    def _error(self, rid: Any, code: int, message: str, data: Any = None) -> None:
        err: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            err["data"] = data
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "error": err})
        except (TypeError, ValueError):  # data is not JSON
            self._send({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})

    def _dispatch(self, msg: Any) -> None:
        if isinstance(msg, list):
            for m in msg:
                self._dispatch(m)
            return
        if not isinstance(msg, dict) or not isinstance(msg.get("method"), str):
            return  # a response (the editor sends no requests we wait for) or junk
        method = msg["method"]
        params = msg.get("params")
        if "id" not in msg:
            if method == "$/cancelRequest":
                rid = params.get("id") if isinstance(params, dict) else None
                req = self._requests.get(rid)
                if req is not None:
                    req.cancelled.set()  # what a thread handler sees (server.cancelled())
                    if req.task is not None:
                        req.task.cancel()  # a coroutine handler: CancelledError
                return
            if method == "$/shutdown":
                assert self._loop is not None
                self._loop.create_task(self._close(0))
                return
            if method in self._handlers:
                req = _Request(None, method)
                assert self._loop is not None
                self._loop.create_task(self._run(req, params, respond=False))
            return
        rid = msg["id"]
        if method not in self._handlers:
            self._error(rid, METHOD_NOT_FOUND, f"method not found: {method}")
            return
        req = _Request(rid, method)
        self._requests[rid] = req
        assert self._loop is not None
        req.task = self._loop.create_task(self._run(req, params, respond=True))

    async def _run(self, req: _Request, params: Any, *, respond: bool) -> None:
        _current.set(req)  # the task's own context (and copied to its worker thread)
        fn = self._handlers[req.method]
        call_args = (params,) if self._takes_params[req.method] else ()
        try:
            if inspect.iscoroutinefunction(fn):
                result = await fn(*call_args)
            else:
                assert self._loop is not None
                ctx = contextvars.copy_context()
                result = await self._loop.run_in_executor(None, lambda: ctx.run(fn, *call_args))
                if inspect.isawaitable(result):
                    result = await result
        except asyncio.CancelledError:
            if respond:
                self._error(req.id, REQUEST_CANCELLED, "cancelled")
            if self._closing:
                raise
            return
        except Error as e:
            if respond:
                self._error(req.id, e.code, e.message, e.data)
            else:
                _err(f"notification {req.method}: {e.message}")
            return
        except Exception as e:
            tb = traceback.format_exc()
            if respond:
                data = {"type": type(e).__name__, "traceback": tb}
                self._error(req.id, HANDLER_ERROR, f"{type(e).__name__}: {e}", data)
            else:
                _err(f"notification {req.method} failed:\n{tb}")
            return
        finally:
            self._requests.pop(req.id, None)
        if not respond:
            return
        if req.cancelled.is_set():
            self._error(req.id, REQUEST_CANCELLED, "cancelled")
        else:
            self._respond(req.id, result)

    async def _close(self, code: int) -> None:
        if self._closing:
            return
        self._closing = True
        for fn in list(self._shutdown):
            try:
                result = fn()
                if inspect.isawaitable(result):
                    await result
            except Exception:
                _err("on_shutdown callback failed:\n" + traceback.format_exc())
        for req in list(self._requests.values()):
            req.cancelled.set()
            if req.task is not None:
                req.task.cancel()
        _exit(code)

    def _eof(self) -> None:
        assert self._loop is not None
        self._loop.create_task(self._close(0))


def _takes_params(fn: Callable[..., Any]) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return True
    for p in sig.parameters.values():
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL):
            return True
    return False


def _exit(code: int) -> None:
    """End now: worker threads still running a handler must not keep the process alive."""
    for stream in (sys.stderr, sys.__stderr__):
        try:
            if stream is not None:
                stream.flush()
        except (OSError, ValueError):
            pass
    os._exit(code)


def _protect_stdio() -> tuple[int, Callable[[bytes], None]]:
    """Keep the real stdin / stdout for the protocol; give everything else stderr and
    ``/dev/null`` (``print``, C extensions, child processes)."""
    proto_in = os.dup(0)
    proto_out = os.dup(1)
    if sys.platform == "win32":
        import msvcrt

        msvcrt.setmode(proto_in, os.O_BINARY)
        msvcrt.setmode(proto_out, os.O_BINARY)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    os.dup2(2, 1)
    reconfigure = getattr(sys.stderr, "reconfigure", None)
    if reconfigure is not None:
        with contextlib.suppress(ValueError, OSError):
            reconfigure(encoding="utf-8", errors="backslashreplace", line_buffering=True)
    sys.stdout = sys.stderr
    with contextlib.suppress(OSError):
        sys.stdin = open(os.devnull, encoding="utf-8")  # noqa: SIM115 - lives as long as we do

    def write(data: bytes) -> None:
        view = memoryview(data)
        while view:
            n = os.write(proto_out, view)
            view = view[n:]

    return proto_in, write


def _reader(fd: int, loop: asyncio.AbstractEventLoop, server: Server) -> None:
    frames = FrameReader()
    while True:
        try:
            chunk = os.read(fd, _CHUNK)
        except OSError:
            chunk = b""
        if not chunk:
            # the editor is gone (or killed its docker exec / wsl.exe): end, even when a
            # handler blocks the loop
            watchdog = threading.Timer(EOF_GRACE_S, _exit, (0,))
            watchdog.daemon = True
            watchdog.start()
            loop.call_soon_threadsafe(server._eof)
            return
        for msg in frames.feed(chunk):
            loop.call_soon_threadsafe(server._dispatch, msg)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="backend_runtime", add_help=False)
    p.add_argument("--plugin-dir", required=True)
    p.add_argument("--module", required=True)
    p.add_argument("--name", default="main")
    p.add_argument("rest", nargs=argparse.REMAINDER)
    ns = p.parse_args(argv)
    if ns.rest and ns.rest[0] == "--":
        ns.rest = ns.rest[1:]
    return ns


async def _main(ns: argparse.Namespace, proto_in: int, write: Callable[[bytes], None]) -> None:
    loop = asyncio.get_running_loop()
    server = Server(write, ns.name, ns.rest, ns.plugin_dir)
    server._loop = loop
    try:
        module = importlib.import_module(ns.module)
        setup = getattr(module, "setup", None)
        if not callable(setup):
            raise AttributeError(f"{ns.module} has no function setup(server)")
        result = setup(server)
        if inspect.isawaitable(result):
            await result
    except BaseException:
        _err(f"u3k backend {ns.name}: setup failed\n" + traceback.format_exc())
        _exit(EXIT_SETUP_FAILED)
    server.notify(
        "$/ready",
        {
            "protocol": PROTOCOL,
            "pid": os.getpid(),
            "python": sys.version.split()[0],
            "executable": sys.executable,
            "methods": sorted(server._handlers),
        },
    )
    threading.Thread(
        target=_reader, args=(proto_in, loop, server), name="u3k-backend-stdin", daemon=True
    ).start()
    await asyncio.Event().wait()  # forever: _close() ends the process


def main(argv: list[str] | None = None) -> None:
    if sys.version_info < (3, 10):  # noqa: UP036 - an old foreign Python gets a clear message
        sys.stderr.write("a plugin backend needs Python 3.10 or newer\n")
        sys.exit(EXIT_BAD_PYTHON)
    ns = _parse_args(sys.argv[1:] if argv is None else argv)
    proto_in, write = _protect_stdio()
    # the plugin folder first; the runner's own folder never (a plugin module may share a name)
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or os.curdir) != here]
    sys.path.insert(0, os.path.abspath(ns.plugin_dir))
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_main(ns, proto_in, write))
    _exit(0)


if __name__ == "__main__":
    main()
