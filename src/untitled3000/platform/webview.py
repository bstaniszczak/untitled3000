"""Native web view calls wx does not offer: running JavaScript without wx's ``eval()``
wrapper (Linux, macOS) and, on Linux, marking a plugin page scheme as secure
(:func:`register_secure_scheme`).

``wx.html2.WebView.RunScript[Async]`` wraps the script in ``eval("…")`` to capture its
result. Our preview page forbids ``eval`` (CSP ``script-src 'self'``, no ``'unsafe-eval'`` —
docs/dev/markdown-preview.md), and WebKitGTK and WKWebView enforce that for injected
scripts, so every ``U3K.setDocument(…)`` call was blocked there. (WebView2 on Windows runs
the wrapper outside the page's CSP, so Windows keeps using wx.)

These functions hand the script to the engine directly — fire and forget, no result:

* Linux: ``webkit_web_view_evaluate_javascript`` (WebKitGTK ≥ 2.40), else the older
  ``webkit_web_view_run_javascript``, from the WebKitGTK library wx already loaded
  (``libwebkit2gtk-4.1`` or ``-4.0``: only one already in the process is used, never a
  second WebKit loaded next to wx's);
* macOS: ``-[WKWebView evaluateJavaScript:completionHandler:]`` through the Objective-C
  runtime.

``native`` is ``WebView.GetNativeBackend()`` (the ``WebKitWebView*`` / ``WKWebView*``).
Must run on the GUI thread. Returns False when the direct path is unavailable — the caller
then falls back to wx.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import os
import sys
from functools import cache
from typing import Any

log = logging.getLogger(__name__)

WEBKITGTK_LIBS = ("libwebkit2gtk-4.1.so.0", "libwebkit2gtk-4.0.so.37")
#: ``dlopen`` flags: only a library already in the process (Linux ``RTLD_NOLOAD``)
_NOLOAD = getattr(os, "RTLD_NOLOAD", 0x4) | getattr(os, "RTLD_LAZY", 0x1)


_found: dict[str, Any] = {}  # what _webkit_lib found (a miss is asked again next time)


def _webkit_lib() -> Any:
    """The WebKitGTK library wx's web view uses — whichever of :data:`WEBKITGTK_LIBS` is
    already loaded (``RTLD_NOLOAD``), or ``None``. Loading one by name could bring in a
    second WebKit (4.1 next to wx's 4.0, or the reverse) with its own GLib types: calls into
    it with wx's ``WebKitWebView*`` would crash or misbehave."""
    if "lib" in _found:
        return _found["lib"]
    for name in WEBKITGTK_LIBS:
        try:
            lib = ctypes.CDLL(name, mode=_NOLOAD)
        except OSError:
            continue
        _found["lib"] = lib
        return lib
    log.debug("no WebKitGTK library loaded in this process")
    return None


def _gtk_functions() -> tuple[Any, Any] | None:
    if "functions" not in _found:
        funcs = _load_gtk_functions()
        if funcs is None:
            return None
        _found["functions"] = funcs
    return _found["functions"]


def _load_gtk_functions() -> tuple[Any, Any] | None:
    lib = _webkit_lib()
    if lib is not None:
        evaluate = getattr(lib, "webkit_web_view_evaluate_javascript", None)
        if evaluate is not None:
            evaluate.argtypes = [
                ctypes.c_void_p,  # WebKitWebView*
                ctypes.c_char_p,  # script
                ctypes.c_ssize_t,  # length (-1: NUL-terminated)
                ctypes.c_char_p,  # world name (NULL: the page's world)
                ctypes.c_char_p,  # source URI
                ctypes.c_void_p,  # GCancellable*
                ctypes.c_void_p,  # GAsyncReadyCallback
                ctypes.c_void_p,  # user data
            ]
            evaluate.restype = None
        run = getattr(lib, "webkit_web_view_run_javascript", None)
        if run is not None:
            run.argtypes = [ctypes.c_void_p, ctypes.c_char_p] + [ctypes.c_void_p] * 3
            run.restype = None
        if evaluate is not None or run is not None:
            return evaluate, run
    return None


def _run_gtk(native: int, script: bytes) -> bool:
    funcs = _gtk_functions()
    if funcs is None:
        return False
    evaluate, run = funcs
    if evaluate is not None:
        evaluate(native, script, -1, None, None, None, None, None)
    else:
        run(native, script, None, None, None)
    return True


@cache
def _objc() -> Any:
    path = ctypes.util.find_library("objc")
    if not path:
        return None
    objc = ctypes.CDLL(path)
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    return objc


def _run_mac(native: int, script: bytes) -> bool:
    objc = _objc()
    if objc is None:
        return False
    send: Any = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
    if not send:
        return False
    # objc_msgSend must be called through a prototype of the exact method (arm64 ABI)
    vp = ctypes.c_void_p
    make_string: Any = ctypes.CFUNCTYPE(vp, vp, vp, ctypes.c_char_p)(send)
    evaluate: Any = ctypes.CFUNCTYPE(None, vp, vp, vp, vp)(send)
    text = make_string(
        objc.objc_getClass(b"NSString"), objc.sel_registerName(b"stringWithUTF8String:"), script
    )
    if not text:
        return False
    evaluate(native, objc.sel_registerName(b"evaluateJavaScript:completionHandler:"), text, None)
    return True


def _gtk_security() -> tuple[Any, Any, Any, Any] | None:
    if "security" not in _found:
        funcs = _load_gtk_security()
        if funcs is None:
            return None
        _found["security"] = funcs
    return _found["security"]


def _load_gtk_security() -> tuple[Any, Any, Any, Any] | None:
    lib = _webkit_lib()
    if lib is not None:
        try:
            context = lib.webkit_web_view_get_context
            manager = lib.webkit_web_context_get_security_manager
            secure = lib.webkit_security_manager_register_uri_scheme_as_secure
            cors = lib.webkit_security_manager_register_uri_scheme_as_cors_enabled
        except AttributeError:
            return None
        context.argtypes = [ctypes.c_void_p]
        context.restype = ctypes.c_void_p
        manager.argtypes = [ctypes.c_void_p]
        manager.restype = ctypes.c_void_p
        for fn in (secure, cors):
            fn.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
            fn.restype = None
        return context, manager, secure, cors
    return None


def register_secure_scheme(native: object, scheme: str) -> bool:
    """Linux: tell WebKitGTK that ``scheme`` (a plugin page scheme served by our
    ``wx.html2.WebViewHandler``) is secure and CORS-enabled, like ``https`` — so module
    scripts, ``fetch`` and workers of a page from it behave as on WebView2 / WKWebView. wx
    registers the scheme handler but not these properties. Call it before the page loads;
    False elsewhere or when WebKitGTK lacks the functions."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        handle = int(native)  # pyright: ignore[reportArgumentType]  (sip.voidptr)
    except TypeError, ValueError:
        return False
    funcs = _gtk_security()
    if not handle or funcs is None:
        return False
    context, manager, secure, cors = funcs
    try:
        ctx = context(handle)
        sm = manager(ctx) if ctx else None
        if not sm:
            return False
        name = scheme.encode("ascii")
        secure(sm, name)
        cors(sm, name)
    except OSError, ctypes.ArgumentError:
        log.debug("could not register %s as a secure scheme", scheme, exc_info=True)
        return False
    return True


def run_script(native: object, script: str) -> bool:
    """Run ``script`` in the web view ``native``; False → use ``WebView.RunScriptAsync``."""
    try:
        handle = int(native)  # pyright: ignore[reportArgumentType]  (sip.voidptr)
    except TypeError, ValueError:
        return False
    if not handle:
        return False
    data = script.encode("utf-8")
    try:
        if sys.platform.startswith("linux"):
            return _run_gtk(handle, data)
        if sys.platform == "darwin":
            return _run_mac(handle, data)
    except OSError, AttributeError, ctypes.ArgumentError:
        log.debug("direct script call failed; falling back to wx", exc_info=True)
    return False
