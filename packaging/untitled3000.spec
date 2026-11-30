# PyInstaller spec for Untitled 3000 — one spec for Windows, Linux and macOS.
#
#   uv run pyinstaller --noconfirm --clean --distpath build/pyinstaller/dist \
#       --workpath build/pyinstaller/work packaging/untitled3000.spec
#
# Normally run by packaging/build_windows.ps1 / build_linux.sh / build_macos.sh (see
# docs/dev/packaging.md). Output: an "onedir" app (fast start, no unpacking at every launch):
#   Windows  dist/untitled3000/untitled3000.exe (+ _internal/)
#   Linux    dist/untitled3000/untitled3000     (+ _internal/), wrapped into an AppImage later
#   macOS    dist/Untitled 3000.app
# ruff: noqa
# pyright: basic

import os
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules, copy_metadata

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 (SPECPATH is defined by PyInstaller)
SRC = ROOT / "src"
PACKAGING = ROOT / "packaging"
sys.path.insert(0, str(PACKAGING))
import versions  # noqa: E402

VERSION = versions.parse(versions.project_version())
IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

#: Never change: macOS identifies the app (and replaces it on update) by this id.
BUNDLE_ID = "com.mstaniszczak.untitled3000"
APP_NAME = "Untitled 3000"

datas = [
    (str(SRC / "untitled3000" / "data"), "untitled3000/data"),
    (str(ROOT / "docs"), "docs"),
    # plugin backends: the runner folder is run as a script by another Python
    # (services/plugin_backend.runner_dir), so it must exist as plain .py files
    (str(SRC / "untitled3000" / "api" / "backend_runtime"), "untitled3000/api/backend_runtime"),
]
# Help: What's New reads it next to docs/ (offline): <bundle>/CHANGELOG.md
if (ROOT / "CHANGELOG.md").is_file():
    datas.append((str(ROOT / "CHANGELOG.md"), "."))
else:
    print("spec: WARNING: CHANGELOG.md is missing — Help: What's New will say so")
# the licence and the notices of everything bundled travel with the program
for _legal in ("LICENSE", "THIRD-PARTY-NOTICES.md"):
    if not (ROOT / _legal).is_file():
        raise SystemExit(f"spec: {_legal} is missing — refusing to build without it")
    datas.append((str(ROOT / _legal), "."))
datas += copy_metadata("untitled3000")

hiddenimports = []
for pkg in (
    "untitled3000", "watchdog", "send2trash", "serial", "mpremote", "platformdirs", "websockets"
):
    hiddenimports += collect_submodules(pkg)

# debugpy: the adapter runs inside this app ("<exe> -m debugpy.adapter"), so its modules are
# analysed like ours (their stdlib dependencies get bundled). The whole package tree also goes
# in as plain files: the adapter starts the debuggee's *own* Python with debugpy's launcher
# and vendored pydevd from that directory.
import debugpy

DEBUGPY_DIR = Path(debugpy.__file__).parent
hiddenimports += collect_submodules(
    "debugpy", filter=lambda name: not name.startswith(("debugpy._vendored", "debugpy.server"))
)
# pydevd ships native "attach to a running process" helpers for every OS: keep this OS's only
# (macOS: none — unsigned foreign Mach-O files inside the bundle would break codesign).
NATIVE = {".dll", ".exe", ".pdb", ".so", ".dylib"}
KEEP_NATIVE = {".dll", ".exe"} if IS_WIN else {".so"} if IS_LINUX else set()
for f in sorted(DEBUGPY_DIR.rglob("*")):
    if f.is_dir() or "__pycache__" in f.parts:
        continue
    if f.suffix in NATIVE and f.suffix not in KEEP_NATIVE:
        continue
    datas.append((str(f), str(Path("debugpy") / f.parent.relative_to(DEBUGPY_DIR))))

binaries = []
if IS_WIN:
    import wx

    # wx.html2 loads the WebView2 loader at run time (LoadLibrary): not found by PyInstaller's
    # import analysis, so it is added by hand next to the wx DLLs.
    binaries.append((str(Path(wx.__file__).parent / "WebView2Loader.dll"), "wx"))
    # pywinpty (the integrated terminal) loads conpty.dll and starts OpenConsole.exe /
    # winpty-agent.exe from its package folder at run time: ship them next to it
    import winpty

    hiddenimports += collect_submodules("winpty")
    for _f in sorted(Path(winpty.__file__).parent.iterdir()):
        if _f.suffix.lower() in (".dll", ".exe"):
            binaries.append((str(_f), "winpty"))

excludes = [
    "tkinter",
    "_tkinter",
    "pytest",
    "_pytest",
    "lsprotocol",
    "PyInstaller",
    "pydoc_data",
]

a = Analysis(  # noqa: F821
    [str(PACKAGING / "entry.py")],
    pathex=[str(SRC)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=excludes,
    # Plain .py files on disk as well as in the archive:
    # * debugpy injects its own sources into the *debuggee's* Python (another interpreter),
    #   so they must exist as files;
    # * our package: tracebacks show source lines, and anything that scans the package
    #   directory (built-in plugins) sees real files.
    module_collection_mode={"debugpy": "py", "untitled3000": "pyz+py"},
    noarchive=False,
    optimize=0,  # asserts and docstrings stay (commands use docstrings as help text)
)

if IS_LINUX:
    # The desktop stack comes from the user's system, never from the build machine: GTK,
    # WebKitGTK (its helper processes live at a fixed system path) and everything they pull
    # in (GLib, Pango, ICU, GStreamer, Kerberos, …), X11/Wayland, GL, fonts, D-Bus — and
    # libstdc++/libgcc_s, which must be at least as new as what the system's GL drivers need.
    # PyInstaller would copy all of that from the build machine, so the shared libraries it
    # puts at the top level are an allow-list: Python, wx (links to wx/), and the direct
    # dependencies of wx that are not on every desktop (measured with readelf on 22.04):
    # libtiff5 + its codecs, libjpeg8, PCRE2-32, the Ayatana tray-icon libraries, SM/ICE/Xtst.
    KEEP_TOP_LEVEL = re.compile(
        r"^lib("
        r"python3|wx_|"
        r"tiff\.so\.5|jpeg\.so\.8|jbig\.|deflate\.|lzma\.|zstd\.|webp\.|webpmux\.|webpdemux\.|"
        r"pcre2-32\.|ayatana-|dbusmenu-|"
        r"SM\.|ICE\.|Xtst\."
        r")"
    )

    def _keep(entry) -> bool:
        dest = entry[0]
        if "/" in dest or not dest.startswith("lib") or ".so" not in dest:
            return True  # Python extension modules and files inside packages (wx/, …)
        return bool(KEEP_TOP_LEVEL.match(dest))

    dropped = sorted(b[0] for b in a.binaries if not _keep(b))
    print(f"spec: leaving {len(dropped)} system libraries to the target system")
    a.binaries = [b for b in a.binaries if _keep(b)]

pyz = PYZ(a.pure)  # noqa: F821

version_file = None
if IS_WIN:
    from PyInstaller.utils.win32 import versioninfo as vi

    quad = tuple(int(x) for x in VERSION.windows.split("."))
    version_file = vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=quad, prodvers=quad),
        kids=[
            vi.StringFileInfo(
                [
                    vi.StringTable(
                        "040904B0",
                        [
                            vi.StringStruct("CompanyName", "Marcin Staniszczak"),
                            vi.StringStruct("FileDescription", APP_NAME),
                            vi.StringStruct("FileVersion", VERSION.semver),
                            vi.StringStruct("InternalName", "untitled3000"),
                            vi.StringStruct("OriginalFilename", "untitled3000.exe"),
                            vi.StringStruct("ProductName", APP_NAME),
                            vi.StringStruct("ProductVersion", VERSION.semver),
                        ],
                    )
                ]
            ),
            vi.VarFileInfo([vi.VarStruct("Translation", [0x0409, 1200])]),
        ],
    )

icon = None
if IS_WIN:
    icon = str(PACKAGING / "icons" / "untitled3000.ico")
elif IS_MAC:
    icon = str(PACKAGING / "icons" / "untitled3000.icns")

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="untitled3000",
    debug=False,
    strip=IS_LINUX,  # wx built from source carries debug info (~200 MB)
    upx=False,
    console=False,  # a GUI app: no console window on Windows, no terminal needed on macOS
    argv_emulation=False,  # macOS: files from Finder arrive through wx's MacOpenFiles
    target_arch=None,
    icon=icon,
    version=version_file,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=IS_LINUX,  # wx built from source carries debug info (~200 MB)
    upx=False,
    name="untitled3000",
)

if IS_MAC:
    app = BUNDLE(  # noqa: F821
        coll,
        name=f"{APP_NAME}.app",  # never change: the new .app replaces the old one by name
        icon=icon,
        bundle_identifier=BUNDLE_ID,
        version=VERSION.mac_short,
        info_plist={
            "CFBundleName": APP_NAME,
            "CFBundleDisplayName": APP_NAME,
            "CFBundleShortVersionString": VERSION.mac_short,
            "CFBundleVersion": VERSION.mac_build,
            "U3KVersion": VERSION.semver,
            "LSMinimumSystemVersion": "11.0",
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,  # follow the system's dark mode
            "LSApplicationCategoryType": "public.app-category.developer-tools",
            "CFBundleDocumentTypes": [
                {
                    "CFBundleTypeName": "Text",
                    "CFBundleTypeRole": "Editor",
                    "LSHandlerRank": "Alternate",  # offered in "Open With", never the default
                    "LSItemContentTypes": [
                        "public.plain-text",
                        "public.source-code",
                        "public.script",
                        "public.text",
                        "public.json",
                        "public.xml",
                    ],
                }
            ],
        },
    )
