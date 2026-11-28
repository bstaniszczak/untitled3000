"""Manual end-to-end check: the real ``claude`` CLI connects to our bridge.

Not collected by pytest (it starts the real Claude Code, which must be installed and logged
in). It never types anything into Claude Code and never sends a prompt: it starts the bridge
(``services/claude_bridge``), writes **its own** lock file to the real ``~/.claude/ide``
(removed afterwards), starts ``claude`` in a pseudo console (Windows ConPTY / a pty
elsewhere) with ``CLAUDE_CODE_SSE_PORT`` + ``ENABLE_IDE_INTEGRATION``, waits until it has
connected and initialized (plus a few seconds for its first requests), then kills it and
prints what Claude Code sent.

By default ``claude`` runs with an empty temporary ``CLAUDE_CONFIG_DIR`` (no login, so it
cannot send anything to a model; the lock file goes there — ``claude`` reads
``$CLAUDE_CONFIG_DIR/ide``); ``--real-config`` uses your configuration and writes the lock
file to ``~/.claude/ide`` instead.

The check never answers a question Claude Code asks at startup (the folder trust question,
one-time announcements such as "Claude in Chrome extension detected"): answering would
change Claude Code's settings. If one appears (the check prints the last terminal output),
start ``claude`` once yourself in that folder, answer it, and run the check again. Use a
folder you already trusted in Claude Code:

    uv run python tests/manual/claude_e2e.py [folder] [--wait SECONDS]

Exit code 0 = connected and initialized; 1 = not.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.fake_claude import ThreadDispatcher

from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.core.claude_target import bridge_env, make_target
from untitled3000.services.claude_bridge import protocol as P
from untitled3000.services.claude_bridge.placement import DefaultPlacer
from untitled3000.services.claude_bridge.server import Bridge, ClientInfo, ToolCall

events: list[tuple[Any, ...]] = []
received: list[Any] = []
_parse = P.parse_message


def _recording_parse(text: str | bytes) -> Any:  # every message Claude Code sends
    msg = _parse(text)
    received.append(msg)
    return msg


P.parse_message = _recording_parse


class Host:
    """Answers like an editor with nothing open."""

    def call_tool(self, bridge: Bridge, call: ToolCall, reply: Any) -> None:
        events.append(("tools/call", call.name, call.arguments))
        if call.name == P.GET_DIAGNOSTICS:
            reply(P.json_result([]))
        elif call.name == P.GET_OPEN_EDITORS:
            reply(P.json_result({"tabs": []}))
        elif call.name == P.GET_WORKSPACE_FOLDERS:
            root = call.cwd
            reply(
                P.json_result(
                    {
                        "success": True,
                        "folders": [{"name": "x", "uri": P.file_uri(root), "path": root}],
                        "rootPath": root,
                    }
                )
            )
        else:
            reply(P.failure("manual end-to-end check: nothing open"))

    def clients_changed(self, bridge: Bridge) -> None:
        events.append(
            ("clients", [(c.name, c.version, c.pid, c.initialized) for c in bridge.clients()])
        )

    def client_gone(self, bridge: Bridge, client: ClientInfo) -> None:
        events.append(("gone", client.name))


# -- pseudo consoles ----------------------------------------------------------------------
class _Pty:
    proc_alive: Any
    kill: Any


def spawn_windows(argv: list[str], cwd: Path, env: dict[str, str]) -> Any:
    import ctypes
    from ctypes import wintypes as w

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    HPCON = ctypes.c_void_p

    class COORD(ctypes.Structure):
        _fields_ = [("X", w.SHORT), ("Y", w.SHORT)]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR),
            ("lpTitle", w.LPWSTR), ("dwX", w.DWORD), ("dwY", w.DWORD), ("dwXSize", w.DWORD),
            ("dwYSize", w.DWORD), ("dwXCountChars", w.DWORD), ("dwYCountChars", w.DWORD),
            ("dwFillAttribute", w.DWORD), ("dwFlags", w.DWORD), ("wShowWindow", w.WORD),
            ("cbReserved2", w.WORD), ("lpReserved2", ctypes.c_void_p), ("hStdInput", w.HANDLE),
            ("hStdOutput", w.HANDLE), ("hStdError", w.HANDLE),
        ]  # fmt: skip

    class STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", w.HANDLE), ("hThread", w.HANDLE),
            ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD),
        ]  # fmt: skip

    k32.CreatePseudoConsole.argtypes = [COORD, w.HANDLE, w.HANDLE, w.DWORD, ctypes.POINTER(HPCON)]
    k32.ClosePseudoConsole.argtypes = [HPCON]
    k32.CreatePipe.argtypes = [
        ctypes.POINTER(w.HANDLE),
        ctypes.POINTER(w.HANDLE),
        ctypes.c_void_p,
        w.DWORD,
    ]
    k32.InitializeProcThreadAttributeList.argtypes = [
        ctypes.c_void_p,
        w.DWORD,
        w.DWORD,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    k32.UpdateProcThreadAttribute.argtypes = [
        ctypes.c_void_p,
        w.DWORD,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    k32.CreateProcessW.argtypes = [
        w.LPCWSTR,
        w.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        w.BOOL,
        w.DWORD,
        ctypes.c_void_p,
        w.LPCWSTR,
        ctypes.c_void_p,
        ctypes.POINTER(PROCESS_INFORMATION),
    ]
    k32.ReadFile.argtypes = [
        w.HANDLE,
        ctypes.c_void_p,
        w.DWORD,
        ctypes.POINTER(w.DWORD),
        ctypes.c_void_p,
    ]
    k32.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
    k32.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    k32.CloseHandle.argtypes = [w.HANDLE]

    in_r, in_w, out_r, out_w = w.HANDLE(), w.HANDLE(), w.HANDLE(), w.HANDLE()
    assert k32.CreatePipe(ctypes.byref(in_r), ctypes.byref(in_w), None, 0)
    assert k32.CreatePipe(ctypes.byref(out_r), ctypes.byref(out_w), None, 0)
    hpc = HPCON()
    hr = k32.CreatePseudoConsole(COORD(120, 40), in_r, out_w, 0, ctypes.byref(hpc))
    if hr != 0:
        raise OSError(f"CreatePseudoConsole failed: {hr:#x}")
    k32.CloseHandle(in_r)
    k32.CloseHandle(out_w)
    size = ctypes.c_size_t()
    k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
    attrs = ctypes.create_string_buffer(size.value)
    assert k32.InitializeProcThreadAttributeList(attrs, 1, 0, ctypes.byref(size))
    PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
    assert k32.UpdateProcThreadAttribute(
        attrs, 0, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE, hpc, ctypes.sizeof(HPCON), None, None
    )
    si = STARTUPINFOEXW()
    si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
    # no std handles of ours (they may be pipes): the child must use the pseudo console
    si.StartupInfo.dwFlags = 0x00000100  # STARTF_USESTDHANDLES with NULL handles
    si.lpAttributeList = ctypes.cast(attrs, ctypes.c_void_p)
    pi = PROCESS_INFORMATION()
    block = "".join(f"{k}={v}\0" for k, v in env.items()) + "\0"
    env_buf = ctypes.create_unicode_buffer(block, len(block))
    cmdline = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
    EXTENDED_STARTUPINFO_PRESENT, CREATE_UNICODE_ENVIRONMENT = 0x00080000, 0x00000400
    ok = k32.CreateProcessW(
        None, cmdline, None, None, False,
        EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT,
        env_buf, str(cwd), ctypes.byref(si), ctypes.byref(pi),
    )  # fmt: skip
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    output = bytearray()

    def drain() -> None:  # the console blocks when nobody reads its output
        buf = ctypes.create_string_buffer(65536)
        n = w.DWORD()
        while k32.ReadFile(out_r, buf, len(buf), ctypes.byref(n), None) and n.value:
            output.extend(buf.raw[: n.value])

    threading.Thread(target=drain, daemon=True).start()

    class Proc:
        out = output

        def alive(self) -> bool:
            return k32.WaitForSingleObject(pi.hProcess, 0) != 0

        def kill(self) -> None:
            k32.TerminateProcess(pi.hProcess, 1)
            k32.WaitForSingleObject(pi.hProcess, 5000)
            k32.ClosePseudoConsole(hpc)
            for h in (pi.hProcess, pi.hThread, in_w):
                k32.CloseHandle(h)

    return Proc()


def spawn_posix(argv: list[str], cwd: Path, env: dict[str, str]) -> Any:
    import pty

    master, slave = pty.openpty()
    proc = subprocess.Popen(
        argv, cwd=cwd, env=env, stdin=slave, stdout=slave, stderr=slave, start_new_session=True
    )
    os.close(slave)
    output = bytearray()

    def drain() -> None:
        while True:
            try:
                data = os.read(master, 65536)
            except OSError:
                return
            if not data:
                return
            output.extend(data)

    threading.Thread(target=drain, daemon=True).start()

    class Proc:
        out = output

        def alive(self) -> bool:
            return proc.poll() is None

        def kill(self) -> None:
            proc.kill()
            proc.wait(5)
            os.close(master)

    return Proc()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", nargs="?", default=str(Path.cwd()))
    ap.add_argument("--wait", type=float, default=30.0)
    ap.add_argument(
        "--real-config",
        action="store_true",
        help="use your Claude Code configuration (logged in) instead of an empty temporary one",
    )
    ns = ap.parse_args()
    claude = shutil.which("claude") or str(
        Path.home() / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude")
    )
    folder = Path(ns.folder).resolve()
    rt = AsyncRuntime("e2e").start()
    disp = ThreadDispatcher()
    target = make_target(folder, "e2e")
    env_no_test = {k: v for k, v in os.environ.items() if k != "U3K_CLAUDE_HOME"}
    placement = DefaultPlacer(environ=env_no_test).place_now(target)
    assert placement is not None
    isolated = None if ns.real_config else Path(tempfile.mkdtemp(prefix="u3k-claude-e2e-"))
    if isolated is not None:  # no credentials: Claude Code cannot send any request to a model
        placement = dataclasses.replace(placement, lock_dir=isolated / "ide")
        # seeded with "onboarding done" and "folder trusted" only, so it starts straight away
        seed = {
            "hasCompletedOnboarding": True,
            "theme": "dark",
            "projects": {folder.as_posix(): {"hasTrustDialogAccepted": True}},
        }
        (isolated / ".claude.json").write_text(json.dumps(seed), encoding="utf-8")
    bridge = Bridge(rt, disp, Host(), project_root=target.project_root, editor_pid=os.getpid())
    ep = disp.run(lambda: bridge.open_endpoint(placement, target))
    deadline = time.monotonic() + 5
    while not ep.lock_path.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    print(f"bridge on 127.0.0.1:{ep.port}, lock file {ep.lock_path}")
    env = {**os.environ, **bridge_env(target.with_bridge(bridge.bridge_endpoint(ep), ep.lock_path))}
    if isolated is not None:
        env["CLAUDE_CONFIG_DIR"] = str(isolated)
        for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"):
            env.pop(name, None)
    spawn = spawn_windows if os.name == "nt" else spawn_posix
    proc = spawn([claude], folder, env)
    ok = False
    try:
        deadline = time.monotonic() + ns.wait
        while time.monotonic() < deadline and proc.alive():
            time.sleep(0.2)
            if any(c.initialized for c in bridge.clients()):
                ok = True
                time.sleep(5)  # let it send its first requests
                break
    finally:
        proc.kill()
        disp.run(bridge.stop).result(10)
        time.sleep(0.3)
        rt.shutdown()
        disp.close()
    print("lock file removed:", not ep.lock_path.exists())
    if isolated is not None:
        shutil.rmtree(isolated, ignore_errors=True)
    print("connected and initialized:", ok)
    print("messages from Claude Code:")
    for m in received:
        print(" ", m)
    print("bridge events:")
    for e in events:
        print(" ", e)
    if not ok:
        tail = bytes(proc.out[-2000:]).decode("utf-8", "replace")
        print("--- last terminal output ---\n", tail)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
