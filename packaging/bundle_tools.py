"""Put the programs an installed editor ships with into its ``tools`` folder.

Run by the build scripts after PyInstaller, with the build environment's Python (the one
``uv sync`` made: ruff, basedpyright and nodejs-wheel are dev dependencies there)::

    python packaging/bundle_tools.py <tools dir> [--cache DIR]   # assemble + check
    python packaging/bundle_tools.py <tools dir> --check-only     # check an assembled folder

What goes in (the layout is :data:`untitled3000.core.bundled` 's table; versions end up in
``<tools>/manifest.json`` and in the About box):

* **ruff** — the build environment's ``ruff`` executable (version from ``uv.lock``);
* **basedpyright** — its language server JavaScript (``langserver.index.js``,
  ``dist/pyright-langserver.js``) and the bundled typeshed, *not* the CLI or source maps;
* **node** — the Node.js binary of the ``nodejs-wheel-binaries`` wheel basedpyright uses;
* **python** — a standalone CPython (python-build-standalone, installed by uv into the
  cache, never into the user's uv folders); tkinter / IDLE / turtle / the test suite left
  out, pip kept;
* **rg** — ripgrep from its GitHub release (pinned version + SHA-256 below);
* **uv** — uv from its GitHub release (pinned version + SHA-256 below; Linux: the static
  musl build), for plugin environments;
* **git** — Windows only: MinGit from the Git for Windows release (pinned + SHA-256), with
  ``SOURCE.txt`` pointing at the exact source (GPL-2.0).

Licence texts go to ``<tools>/LICENSES/<tool>/``. Downloads are cached in ``--cache``
(default ``build/tools-cache``) and verified. Updating: ruff / basedpyright / Node = bump
them in ``uv.lock``; ripgrep / MinGit = change the pins below (version + the SHA-256 the
release publishes); uv = :data:`UV_VERSION` + :data:`UV_ASSETS` (the ``<asset>.sha256``
files of the release); Python = :data:`PYTHON_REQUEST` (an exact patch release that the
pinned uv knows: ``uv python list 3.12 --all-versions``; a newer one may need a newer uv).

``--fetch-rg DIR`` only downloads the pinned ripgrep into ``DIR`` and prints the folder of
``rg`` last (CI puts it on PATH for the Find in Files tests: the verified build we ship).

Pure standard library + ``untitled3000.core.bundled``; no wx.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import time
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from untitled3000.core import bundled

ROOT = Path(__file__).resolve().parents[1]
IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
EXE = ".exe" if IS_WIN else ""
MACHINE = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "arm64", "aarch64": "arm64"}.get(
    platform.machine().lower(), platform.machine().lower()
)
OS = "windows" if IS_WIN else "macos" if IS_MAC else "linux"

#: The standalone Python bundled for users' projects (run / debug a project without a venv,
#: basedpyright's fallback interpreter): this exact patch release (python-build-standalone,
#: installed by uv; the build fails when uv installs anything else). Independent of the
#: Python the editor itself runs on (``requires-python`` in pyproject.toml,
#: ``.python-version``): change only this line to bundle another version.
PYTHON_REQUEST = "3.12.16"

RIPGREP_VERSION = "16.0.0"
#: (os, machine) → (release asset suffix, SHA-256 from the release's .sha256 file)
RIPGREP_ASSETS = {
    ("windows", "x86_64"): (
        "x86_64-pc-windows-msvc.zip",
        "f418ae83e63046a94a7b5f3a44bf3a169f66e689164856ecee02547131c73931",
    ),
    ("linux", "x86_64"): (
        "x86_64-unknown-linux-musl.tar.gz",
        "54268ab4643c00a290a29b0086066d64b3f56236dd805ec64629a86f9bd29fd0",
    ),
    ("macos", "arm64"): (
        "aarch64-apple-darwin.tar.gz",
        "5a145656d5067144001bfce6648767fd3254599aa736f1ffdb7fb907760b8ca1",
    ),
    ("macos", "x86_64"): (
        "x86_64-apple-darwin.tar.gz",
        "aa9183b0e0bfac03c5818895ad18b75001c402d230063898abfe5a58cd413caa",
    ),
}

UV_VERSION = "0.13.10"
#: (os, machine) → (release asset, SHA-256 from the release's <asset>.sha256 file); the
#: Linux build is the static musl one (no glibc requirement)
UV_ASSETS = {
    ("windows", "x86_64"): (
        "uv-x86_64-pc-windows-msvc.zip",
        "297b3881fe1adfb922becc2c1613202abb41dc83ea5ff43d472aa087ca1f8683",
    ),
    ("linux", "x86_64"): (
        "uv-x86_64-unknown-linux-musl.tar.gz",
        "5597970380083a340b7983af05a84824b4db1c62b7059c796935b7fd6dc95fd2",
    ),
    ("macos", "arm64"): (
        "uv-aarch64-apple-darwin.tar.gz",
        "e419bf07533bdbf48795fc793601c834dd79db57a8c49ce8e25cfe3a8639958d",
    ),
    ("macos", "x86_64"): (
        "uv-x86_64-apple-darwin.tar.gz",
        "153e03197588204c04fc4c81cc4bafbfa4280222a385e4ee36a87aeec0ae63b4",
    ),
}

MINGIT_VERSION = "2.56.1"
MINGIT_TAG = "v2.56.1.windows.1"
MINGIT_ASSET = "MinGit-2.56.1-64-bit.zip"
MINGIT_SHA256 = "4a92850b6e917da4fd010669b614b55dccf5b0ec333a534cc4be4700dfefdafd"

GITHUB = "https://github.com"

# Left out of the standalone Python (paths relative to its stdlib / install folder).
_PY_DROP_STDLIB = {"idlelib", "tkinter", "turtledemo", "test", "turtle.py"}
_PY_DROP_NAMES_PREFIX = ("_tkinter", "_test", "_ctypes_test", "xxlimited", "_xxtestfuzz")
_PY_DROP_DIRS_WIN = {"tcl"}
_PY_DROP_LIB_PREFIX_POSIX = ("libtcl", "libtk", "tcl8", "tk8", "itcl", "thread2", "tdbc")


def log(msg: str) -> None:
    print(f"bundle: {msg}", flush=True)


# == helpers ==================================================================================
def _dist_files(dist: str, part: str) -> list[Path]:
    files = importlib.metadata.distribution(dist).files or []
    out = []
    for f in files:
        if part in str(f).replace("\\", "/"):
            p = Path(str(f.locate()))
            if p.is_file():
                out.append(p)
    return out


def _package_dir(name: str) -> Path:
    spec = importlib.util.find_spec(name)
    if spec is None or not spec.submodule_search_locations:
        raise SystemExit(f"bundle: package {name} is not installed (run uv sync)")
    return Path(next(iter(spec.submodule_search_locations)))


def _download(url: str, target: Path, sha256: str | None = None) -> Path:
    if target.is_file() and (sha256 is None or _sha256(target) == sha256):
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    log(f"downloading {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "untitled3000-build"})
    part = target.with_name(target.name + ".part")
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=120) as r, part.open("wb") as f:
                shutil.copyfileobj(r, f)
            break
        except OSError as e:
            if attempt == 2:
                raise
            log(f"download failed ({e}), retrying")
            time.sleep(2)
    if sha256 is not None and (got := _sha256(part)) != sha256:
        part.unlink()
        raise SystemExit(f"bundle: SHA-256 mismatch for {url}: {got} != {sha256}")
    part.replace(target)
    return target


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(p.lstat().st_size for p in path.rglob("*") if p.is_file() or p.is_symlink())


def _run(argv: list[str], **kw: Any) -> str:
    out = subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False, **kw)
    if out.returncode != 0:
        raise SystemExit(f"bundle: {argv} failed ({out.returncode}): {out.stderr or out.stdout}")
    return out.stdout.strip()


def _rel(tools: Path, name: str) -> list[Path]:
    """The layout's argv prefix of ``name`` as paths (from ``core.bundled``)."""
    return [tools / r for r in bundled.layout()[name]]


# == components ================================================================================
def bundle_ruff(tools: Path, lic: Path) -> dict[str, Any]:
    src = Path(sysconfig.get_path("scripts")) / f"ruff{EXE}"
    if not src.is_file():
        found = shutil.which("ruff")
        if found is None:
            raise SystemExit("bundle: ruff not found in the build environment")
        src = Path(found)
    (dst,) = _rel(tools, "ruff")
    _copy(src, dst)
    for f in _dist_files("ruff", "/licenses/"):
        _copy(f, lic / "ruff" / f.name)
    return {"version": importlib.metadata.version("ruff"), "license": "MIT"}


def bundle_node(tools: Path, lic: Path, cache: Path) -> dict[str, Any]:
    pkg = _package_dir("nodejs_wheel")
    src = pkg / "node.exe" if IS_WIN else pkg / "bin" / "node"
    (dst,) = _rel(tools, "node")
    _copy(src, dst)
    version = _run([str(dst), "--version"]).lstrip("v")
    for f in _dist_files("nodejs-wheel-binaries", "/licenses/"):
        _copy(f, lic / "node" / f"nodejs-wheel-{f.name}")
    # Node's own licence (with its bundled third-party code: V8, ICU, OpenSSL, libuv, …):
    # not in the wheel, so it comes from the release tag.
    text = _download(
        f"https://raw.githubusercontent.com/nodejs/node/v{version}/LICENSE",
        cache / "downloads" / f"node-v{version}-LICENSE",
    )
    _copy(text, lic / "node" / "LICENSE")
    return {
        "version": version,
        "license": "MIT (+ bundled third-party licences, LICENSES/node/LICENSE)",
        "from": f"nodejs-wheel-binaries {importlib.metadata.version('nodejs-wheel-binaries')}",
    }


def bundle_basedpyright(tools: Path, lic: Path) -> dict[str, Any]:
    pkg = _package_dir("basedpyright")
    node, script = _rel(tools, "basedpyright-langserver")
    del node
    out = script.parent
    for rel in ("langserver.index.js", "package.json", "dist/pyright-langserver.js"):
        _copy(pkg / rel, out / rel)
    shutil.copytree(
        pkg / "dist" / "typeshed-fallback",
        out / "dist" / "typeshed-fallback",
        ignore=shutil.ignore_patterns("__pycache__"),
        dirs_exist_ok=True,
    )
    for f in _dist_files("basedpyright", "/licenses/"):
        _copy(f, lic / "basedpyright" / f.name)
    _copy(pkg / "dist" / "typeshed-fallback" / "LICENSE", lic / "basedpyright" / "typeshed-LICENSE")
    return {
        "version": importlib.metadata.version("basedpyright"),
        "license": "MIT (typeshed: Apache-2.0 / MIT)",
    }


def _uv() -> str:
    uv = os.environ.get("UV") or shutil.which("uv")
    if not uv:
        raise SystemExit("bundle: uv not found (needed to fetch the standalone Python)")
    return uv


def stdlib_dir(root: Path) -> Path:
    """The standard library folder of a standalone Python on macOS / Linux:
    ``<root>/lib/python3.N`` for whichever version :data:`PYTHON_REQUEST` installed."""
    found = sorted(
        d for d in (root / "lib").glob("python3.*") if d.is_dir() and d.name[8:].isdigit()
    )
    if len(found) != 1:
        raise SystemExit(f"bundle: expected one lib/python3.N folder in {root}, found {found}")
    return found[0]


def _python_ignore(root: Path) -> Callable[[str, list[str]], set[str]]:
    stdlib = (root / "Lib") if IS_WIN else stdlib_dir(root)
    dynload = (root / "DLLs") if IS_WIN else stdlib / "lib-dynload"

    def ignore(d: str, names: list[str]) -> set[str]:
        here = Path(d)
        drop: set[str] = set()
        if here == stdlib:
            drop |= _PY_DROP_STDLIB & set(names)
        if here == stdlib / "lib2to3":
            drop |= {"tests"} & set(names)
        if here == dynload:
            drop |= {n for n in names if n.startswith(_PY_DROP_NAMES_PREFIX)}
        if IS_WIN and here == root:
            drop |= _PY_DROP_DIRS_WIN & set(names)
        if IS_WIN and here == root / "DLLs":
            drop |= {n for n in names if n.lower() in ("tcl86t.dll", "tk86t.dll")}
        if not IS_WIN and here == root / "lib":
            drop |= {n for n in names if n.startswith(_PY_DROP_LIB_PREFIX_POSIX)}
        if not IS_WIN and here == root / "bin":
            drop |= {n for n in names if n.startswith("idle")}
        if not IS_WIN and here.name.startswith("config-3"):
            drop |= {n for n in names if n.endswith(".a")}  # static libpython (~50 MB)
        if not IS_WIN and here == root / "share":
            drop |= {"man"} & set(names)
        return drop

    return ignore


def precompile_stdlib(exe: Path, out: Path) -> None:
    """Byte-compile the bundled standard library (and pip) in place, macOS / Linux only.

    macOS: the app bundle is signed; a ``__pycache__`` the interpreter writes into it later
    (when it runs a user's project without a venv) would no longer match the signature.
    Linux: the AppImage is read-only, so nothing is ever cached and every start would
    compile again. ``unchecked-hash`` .pyc files are used without comparing the sources'
    timestamps, which the copies into the dmg / Applications may change — so Python never
    tries to rewrite them. (~18 MB unpacked for 3.12.)"""
    lib = stdlib_dir(out)
    argv = [str(exe), "-I", "-m", "compileall", "-q", "-j", "0"]
    _run([*argv, "--invalidation-mode", "unchecked-hash", str(lib)], cwd=out)


def bundle_python(tools: Path, lic: Path, cache: Path) -> dict[str, Any]:
    uv = _uv()
    inst = cache / f"python-{OS}-{MACHINE}"
    inst.mkdir(parents=True, exist_ok=True)
    # only the interpreters in the cache: not the build venv (uv run sets VIRTUAL_ENV); and
    # no UV_PYTHON_PREFERENCE (the CI sets it) — uv refuses it together with --managed-python
    skip = ("VIRTUAL_ENV", "UV_PYTHON", "UV_PYTHON_PREFERENCE")
    env = {k: v for k, v in os.environ.items() if k not in skip}
    env["UV_PYTHON_INSTALL_DIR"] = str(inst)
    args = [uv, "python", "install", PYTHON_REQUEST, "--install-dir", str(inst), "--no-bin"]
    if IS_WIN:
        args.append("--no-registry")  # never registered in the user's PEP 514 keys
    _run(args, env=env, cwd=inst)
    find = [uv, "python", "find", "--managed-python", "--no-project", PYTHON_REQUEST]
    exe = Path(_run(find, env=env, cwd=inst)).resolve()
    root = exe.parent if IS_WIN else exe.parent.parent
    if inst.resolve() not in root.parents:
        raise SystemExit(f"bundle: uv found {exe}, not a Python inside {inst}")
    (dst_exe,) = _rel(tools, "python")
    out = dst_exe.parent if IS_WIN else dst_exe.parent.parent
    if out.exists():
        shutil.rmtree(out)
    # Never `strip` these binaries: uv already installs the "stripped" builds, and binutils
    # 2.38 (Ubuntu 22.04) breaks their symbol versions even with --strip-debug.
    shutil.copytree(root, out, symlinks=True, ignore=_python_ignore(root))
    if not IS_WIN:
        precompile_stdlib(dst_exe, out)
    version = _run([str(dst_exe), "-c", "import sys; print(sys.version.split()[0])"])
    if version != PYTHON_REQUEST:
        raise SystemExit(f"bundle: uv installed Python {version}, not {PYTHON_REQUEST}")
    for name in ("LICENSE.txt", "LICENSE"):
        for f in [root / name, *(root / "lib").glob(f"python3.*/{name}")]:
            if f.is_file():
                _copy(f, lic / "python" / "LICENSE.txt")
    (lic / "python" / "README.txt").write_text(
        f"Python {version} from python-build-standalone ({root.name}), installed by uv.\n"
        "CPython: Python Software Foundation License Version 2 (LICENSE.txt, which also\n"
        "lists the licences of software incorporated into CPython).\n"
        "The build links further third-party libraries (OpenSSL: Apache-2.0, SQLite: public\n"
        "domain, libffi / expat / xz: MIT / 0BSD, zlib, bzip2, mpdecimal: BSD, ncurses /\n"
        "libedit: MIT / BSD on Linux and macOS); their texts are listed at\n"
        "https://github.com/astral-sh/python-build-standalone (docs: licenses).\n"
        "pip (MIT) and its vendored packages carry their own licence files in\n"
        "python/Lib/site-packages/pip*/ (Windows) or python/lib/python3.*/site-packages/.\n",
        encoding="utf-8",
    )
    return {"version": version, "license": "PSF-2.0 (+ third-party, LICENSES/python)"}


def bundle_rg(tools: Path, lic: Path, cache: Path) -> dict[str, Any]:
    asset = RIPGREP_ASSETS.get((OS, MACHINE))
    if asset is None:
        raise SystemExit(f"bundle: no ripgrep release pinned for {OS}-{MACHINE}")
    suffix, sha = asset
    name = f"ripgrep-{RIPGREP_VERSION}-{suffix}"
    archive = _download(
        f"{GITHUB}/BurntSushi/ripgrep/releases/download/{RIPGREP_VERSION}/{name}",
        cache / "downloads" / name,
        sha,
    )
    (dst,) = _rel(tools, "rg")
    dst.parent.mkdir(parents=True, exist_ok=True)
    wanted = {f"rg{EXE}", "COPYING", "LICENSE-MIT", "UNLICENSE"}
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                base = info.filename.rsplit("/", 1)[-1]
                if base in wanted and not info.is_dir():
                    target = dst if base == dst.name else lic / "ripgrep" / base
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(z.read(info))
    else:
        with tarfile.open(archive) as t:
            for m in t.getmembers():
                base = m.name.rsplit("/", 1)[-1]
                if base in wanted and m.isfile():
                    f = t.extractfile(m)
                    assert f is not None
                    target = dst if base == dst.name else lic / "ripgrep" / base
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(f.read())
        dst.chmod(0o755)
    return {"version": RIPGREP_VERSION, "license": "MIT OR Unlicense"}


def fetch_rg(dest: Path) -> Path:
    """Only the pinned ripgrep (verified like the bundle's) in ``dest``; the folder of ``rg``."""
    dest.mkdir(parents=True, exist_ok=True)
    bundle_rg(dest, dest / "LICENSES", dest / "cache")
    (rg,) = _rel(dest, "rg")
    return rg.parent


def extract_uv(archive: Path, dst: Path) -> None:
    """Copy the ``uv`` executable out of a uv release archive to ``dst`` (``uvx`` / ``uvw``
    are not needed: the editor only runs ``uv venv`` / ``uv pip`` / ``uv sync``)."""
    wanted = f"uv{EXE}"
    dst.parent.mkdir(parents=True, exist_ok=True)
    found = False
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                if info.filename.rsplit("/", 1)[-1] == wanted and not info.is_dir():
                    dst.write_bytes(z.read(info))
                    found = True
    else:
        with tarfile.open(archive) as t:
            for m in t.getmembers():
                if m.name.rsplit("/", 1)[-1] == wanted and m.isfile():
                    f = t.extractfile(m)
                    assert f is not None
                    dst.write_bytes(f.read())
                    found = True
        dst.chmod(0o755)
    if not found:
        raise SystemExit(f"bundle: no {wanted} in {archive.name}")


def bundle_uv(tools: Path, lic: Path, cache: Path) -> dict[str, Any]:
    """uv for plugin environments (``services/plugin_env.py``): the release binary, pinned
    version + SHA-256; its licence texts (MIT and Apache-2.0) from the release tag."""
    asset = UV_ASSETS.get((OS, MACHINE))
    if asset is None:
        raise SystemExit(f"bundle: no uv release pinned for {OS}-{MACHINE}")
    name, sha = asset
    archive = _download(
        f"{GITHUB}/astral-sh/uv/releases/download/{UV_VERSION}/{name}",
        cache / "downloads" / f"{UV_VERSION}-{name}",
        sha,
    )
    (dst,) = _rel(tools, "uv")
    extract_uv(archive, dst)
    for text in ("LICENSE-MIT", "LICENSE-APACHE"):
        f = _download(
            f"https://raw.githubusercontent.com/astral-sh/uv/{UV_VERSION}/{text}",
            cache / "downloads" / f"uv-{UV_VERSION}-{text}",
        )
        _copy(f, lic / "uv" / text)
    return {"version": UV_VERSION, "license": "MIT OR Apache-2.0"}


def bundle_git(tools: Path, lic: Path, cache: Path) -> dict[str, Any]:
    archive = _download(
        f"{GITHUB}/git-for-windows/git/releases/download/{MINGIT_TAG}/{MINGIT_ASSET}",
        cache / "downloads" / MINGIT_ASSET,
        MINGIT_SHA256,
    )
    (exe,) = _rel(tools, "git")
    out = exe.parent.parent  # git/cmd/git.exe → git/
    if out.exists():
        shutil.rmtree(out)
    with zipfile.ZipFile(archive) as z:
        z.extractall(out)
    for f in out.glob("*"):
        if f.is_file() and f.name.upper().startswith(("LICENSE", "COPYING")):
            _copy(f, lic / "git" / f.name)
    source = (
        f"MinGit {MINGIT_VERSION} ({MINGIT_ASSET}, SHA-256 {MINGIT_SHA256}) from Git for\n"
        "Windows, unmodified. Git is licensed under the GNU General Public License version 2\n"
        "(GPL-2.0, LICENSE.txt); the other components' licences are listed in LICENSE.txt\n"
        "and their texts are under ucrt64/share/licenses and usr/share/licenses.\n\n"
        "Complete corresponding source code:\n"
        f"  {GITHUB}/git-for-windows/git/releases/tag/{MINGIT_TAG}\n"
        f"  {GITHUB}/git-for-windows/git/tree/{MINGIT_TAG}\n"
        "  (the MSYS2 / MINGW package sources: https://github.com/git-for-windows/build-extra,\n"
        "  https://github.com/git-for-windows/MINGW-packages, https://github.com/git-for-windows/MSYS2-packages)\n"
    )
    (out / "SOURCE.txt").write_text(source, encoding="utf-8")
    _copy(out / "SOURCE.txt", lic / "git" / "SOURCE.txt")
    version = _run([str(exe), "--version"]).split()[-1]
    return {"version": version, "license": "GPL-2.0 (source: LICENSES/git/SOURCE.txt)"}


# == checks ======================================================================================
def _lsp_handshake(argv: list[str]) -> str:
    """Start a language server, send ``initialize``, return its ``serverInfo``; then shut it
    down. Raises on any problem (no answer within 60 s)."""
    p = subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    assert p.stdin is not None and p.stdout is not None

    def send(obj: dict[str, Any]) -> None:
        body = json.dumps(obj).encode()
        assert p.stdin is not None
        p.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        p.stdin.flush()

    def receive() -> dict[str, Any]:
        assert p.stdout is not None
        length = 0
        while True:
            line = p.stdout.readline()
            if not line:
                raise RuntimeError(f"server exited: {p.stderr.read().decode() if p.stderr else ''}")
            line = line.strip()
            if not line:
                break
            if line.lower().startswith(b"content-length:"):
                length = int(line.split(b":", 1)[1])
        return json.loads(p.stdout.read(length))

    try:
        send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"processId": os.getpid(), "rootUri": None, "capabilities": {}},
            }
        )
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            msg = receive()
            if msg.get("id") == 1:
                info = msg.get("result", {}).get("serverInfo", {})
                send({"jsonrpc": "2.0", "id": 2, "method": "shutdown"})
                send({"jsonrpc": "2.0", "method": "exit"})
                return f"{info.get('name', '?')} {info.get('version', '')}".strip()
        raise RuntimeError("no initialize answer")
    finally:
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()


def check(tools: Path) -> None:
    """Run every bundled program once (exits non-zero on the first failure)."""
    lay = bundled.layout()
    checks: list[tuple[str, list[str]]] = [
        ("ruff", [*map(str, _rel(tools, "ruff")), "--version"]),
        ("node", [*map(str, _rel(tools, "node")), "--version"]),
        (
            "python",
            [
                *map(str, _rel(tools, "python")),
                "-c",
                "import sys, ssl, sqlite3, ctypes, venv, ensurepip, zlib, lzma, bz2, pip;"
                " print(sys.version.split()[0], ssl.OPENSSL_VERSION, 'pip', pip.__version__)",
            ],
        ),
        ("rg", [*map(str, _rel(tools, "rg")), "--version"]),
        ("uv", [*map(str, _rel(tools, "uv")), "--version"]),
    ]
    if "git" in lay:
        checks.append(("git", [*map(str, _rel(tools, "git")), "--version"]))
    for name, argv in checks:
        out = _run(argv).splitlines()
        log(f"check {name}: {out[0] if out else '(no output)'}")
    for name in ("ruff", "basedpyright-langserver"):
        argv = [*map(str, _rel(tools, name)), "server" if name == "ruff" else "--stdio"]
        log(f"check {name} (LSP initialize): {_lsp_handshake(argv)}")


# == main ========================================================================================
def assemble(tools: Path, cache: Path) -> dict[str, Any]:
    if tools.exists():
        shutil.rmtree(tools)
    lic = tools / "LICENSES"
    lic.mkdir(parents=True)
    entries: dict[str, Any] = {}
    sizes: dict[str, int] = {}
    steps: list[tuple[str, Callable[[], dict[str, Any]], list[str]]] = [
        ("ruff", lambda: bundle_ruff(tools, lic), ["ruff"]),
        ("node", lambda: bundle_node(tools, lic, cache), ["node"]),
        ("basedpyright", lambda: bundle_basedpyright(tools, lic), ["basedpyright"]),
        ("python", lambda: bundle_python(tools, lic, cache), ["python"]),
        ("ripgrep", lambda: bundle_rg(tools, lic, cache), ["rg"]),
        ("uv", lambda: bundle_uv(tools, lic, cache), ["uv"]),
    ]
    if "git" in bundled.layout():
        steps.append(("git", lambda: bundle_git(tools, lic, cache), ["git"]))
    for name, fn, dirs in steps:
        t0 = time.monotonic()
        entries[name] = fn()
        sizes[name] = sum(_size(tools / d) for d in dirs)
        took = time.monotonic() - t0
        log(f"{name} {entries[name]['version']}: {sizes[name] / 1e6:.1f} MB ({took:.1f} s)")
    data = {
        "format": 1,
        "platform": f"{OS}-{MACHINE}",
        "built": time.strftime("%Y-%m-%d"),
        "tools": entries,
    }
    (tools / bundled.MANIFEST).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    (lic / "README.txt").write_text(
        "Programs bundled with Untitled 3000 and their licences (see manifest.json for the\n"
        "versions). Each folder holds the licence texts of one program.\n\n"
        + "".join(f"  {k:<13} {v['version']:<10} {v['license']}\n" for k, v in entries.items()),
        encoding="utf-8",
    )
    total = _size(tools)
    log(f"total {total / 1e6:.1f} MB in {tools}")
    return data


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("tools", type=Path, help="the tools folder to create (replaced)")
    ap.add_argument("--cache", type=Path, default=ROOT / "build" / "tools-cache")
    ap.add_argument("--check-only", action="store_true", help="only run the checks")
    ap.add_argument("--no-check", action="store_true", help="assemble without running them")
    ap.add_argument("--fetch-rg", action="store_true", help="only ripgrep, into the folder")
    args = ap.parse_args(argv)
    tools: Path = args.tools.resolve()
    if args.fetch_rg:
        print(fetch_rg(tools))
        return 0
    if not args.check_only:
        assemble(tools, args.cache.resolve())
    if not args.no_check:
        check(tools)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
