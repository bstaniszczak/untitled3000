"""Regenerate the documentation screenshots (``docs/user/images/*.png``).

Run **by hand** on Windows — it needs a desktop session (windows pop up for a minute or two;
leave the mouse and keyboard alone meanwhile)::

    uv run python tools/gen_screenshots.py              # every shot
    uv run python tools/gen_screenshots.py palette git-diff   # only these
    uv run python tools/gen_screenshots.py --list       # the shots and what they need
    uv run python tools/gen_screenshots.py --theme light --out shots/ editor-overview

What it does (docs/dev/screenshots.md):

* copies the sample project ``docs/sample/`` to a work folder (:func:`work_folder`) and gives
  it a git history with a fixed author and fixed dates, then changes a few files (modified, staged,
  untracked) so the git gutter and the Changes pane always show the same thing;
* starts the editor in this process like the GUI tests do: a temporary ``U3K_HOME`` (your
  own settings are never read or touched), the dark theme (``--theme light``: the light
  one; ``--out DIR``: save the images there instead of the docs), Consolas 11, no caret
  blinking, no inline blame, a fixed client size (:data:`CLIENT_DIP` logical pixels) on the
  primary monitor;
* drives the UI into each state with named commands, waits for the asynchronous parts (git
  status, the file tree, the Markdown preview and its Mermaid diagram, the language
  servers) and saves a PNG of a widget or a region of the window.

Capturing: the window draws itself into a bitmap (``platform.print_window`` → Windows
``PrintWindow`` with ``PW_RENDERFULLCONTENT``), so it does not matter what covers it; the
Markdown preview (WebView2) is pasted in from WebView2's own ``CapturePreview``
(``platform.capture_web_view``); popup panels are captured as their own windows and native
context menus — modal — from a timer while they are open. Elsewhere than Windows the window
is copied from a ``wx.ClientDC`` (it must then be visible and on top) and menu shots are
skipped. Images are in physical pixels: the scale of the display is printed; the committed
images are made at 100 %.

Shots that need something missing (git, a WebView2 runtime, the Python language servers)
are skipped with a message; their old image stays.

The tutorial's shots (``tutorial-*``) are made in its Django project, created like
*Help: Create Tutorial Project…* does, in a run of their own (one editor per sample project
and theme — a full run starts further runs of this tool for the other groups).
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import wx

if TYPE_CHECKING:
    from untitled3000.ui.app import Application
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "docs" / "sample"
IMAGES = ROOT / "docs" / "user" / "images"

CLIENT_DIP = (1280, 800)  # client area of the main window, logical pixels
PROJECT_NAME = "shapes"  # the sample project's folder name (the root of the file tree)
PNG_COMPRESSION = 9

#: user settings for the run (written into the temporary U3K_HOME)
SETTINGS: dict[str, Any] = {
    "theme": "untitled-dark",
    "ui": {"dark_mode": "on"},
    "editor": {"font_face": "Consolas", "font_size": 11, "caret_blink_ms": 0},
    "lsp": {"hover_delay_ms": 0},
    "git": {"blame_inline": False, "status_poll_seconds": 0, "status_debounce_ms": 50},
    "forge": {"enabled": False},
    "plugins": {"check_updates": False},
    "updates": {"check": False},
    "help": {"show_whats_new": False},
    "projects": {"wsl": {"enabled": False}},
    # PowerShell with a short prompt: the temporary folder's path (and the user name in it)
    # stays out of the terminal shot
    "terminal": {
        "profiles": {
            "powershell": {
                "args": [
                    "-NoLogo",
                    "-NoProfile",
                    "-NoExit",
                    "-Command",
                    "function prompt {'PS bookshelf> '}",
                ]
            }
        }
    },
}

# -- the sample repository -------------------------------------------------------------------
GIT_AUTHOR = ("Sample Author", "author@example.com")

#: (date, message, files) — the history of the sample project
COMMITS: list[tuple[str, str, list[str]]] = [
    (
        "2026-01-05T10:00:00+01:00",
        "Add rectangles and circles",
        ["README.md", "pyproject.toml", "shapes/__init__.py", "shapes/geometry.py"],
    ),
    (
        "2026-01-12T15:30:00+01:00",
        "Print a table of shapes",
        ["shapes/report.py", "tests/test_geometry.py"],
    ),
]

#: changes in the working tree after the commits (old text → new text, each must occur once)
UNSTAGED_EDITS: dict[str, list[tuple[str, str]]] = {
    "shapes/geometry.py": [
        (
            "        return 2 * (self.width + self.height)\n",
            "        return 2 * (self.width + self.height)\n\n"
            "    def scaled(self, factor: float) -> Rectangle:\n"
            "        return Rectangle(self.width * factor, self.height * factor)\n",
        ),
        ("return math.pi * self.radius**2", "return math.pi * self.radius * self.radius"),
        ('    """Sum of the areas of ``shapes``."""\n', ""),
    ],
}
STAGED_EDITS: dict[str, list[tuple[str, str]]] = {
    "shapes/report.py": [
        ("Circle(1.5), Rectangle(2, 2)]", "Circle(1.5), Rectangle(2, 2), Circle(0.5)]"),
    ],
}
UNTRACKED: dict[str, str] = {
    "shapes/triangle.py": (
        '"""Triangles (work in progress)."""\n\n'
        "from dataclasses import dataclass\n\n"
        "from shapes.geometry import Shape\n\n\n"
        "@dataclass\n"
        "class Triangle(Shape):\n"
        "    base: float\n"
        "    height: float\n"
        '    name = "triangle"\n\n'
        "    def area(self) -> float:\n"
        "        return self.base * self.height / 2\n"
    ),
}

#: typed into report.py for the Problems shot (a misspelt name: an error from both servers)
PROBLEM_LINE = "    print(totl_area(shapes))\n"


#: panes of subsystems, without a view.toggle_<name> command
PANES_WITHOUT_TOGGLE = ("terminal", "docker")


class Skip(Exception):
    """This shot cannot be made here (missing tool / runtime); its old image stays."""


# -- waiting ----------------------------------------------------------------------------------
def pump(until: Callable[[], bool], timeout: float = 3.0) -> bool:
    """Run the wx event loop until ``until()`` is true or ``timeout`` (timers fire too)."""
    deadline = time.monotonic() + timeout
    app = wx.GetApp()
    loop = wx.GUIEventLoop()
    previous = wx.EventLoopBase.GetActive()
    wx.EventLoopBase.SetActive(loop)
    try:
        while time.monotonic() < deadline:
            for _ in range(200):  # bounded: a WebView2 child keeps the queue busy
                if not loop.Pending():
                    break
                loop.Dispatch()
            app.ProcessPendingEvents()
            loop.ProcessIdle()
            if until():
                return True
            time.sleep(0.005)
        return until()
    finally:
        wx.EventLoopBase.SetActive(previous)


def settle(seconds: float = 0.3) -> None:
    pump(lambda: False, seconds)


def wait(until: Callable[[], bool], what: str, timeout: float = 10.0) -> None:
    if not pump(until, timeout):
        raise TimeoutError(f"timed out after {timeout:g} s waiting for {what}")


# -- images -----------------------------------------------------------------------------------
def is_blank(img: wx.Image) -> bool:
    """All (nearly) one colour — a capture that did not work (black / grey / white)."""
    data = bytes(img.GetDataBuffer()) if img.IsOk() else b""
    if not data:
        return True
    step = max(3, (len(data) // 3 // 5000) * 3)  # ~5000 sampled pixels
    pixels = {data[i : i + 3] for i in range(0, len(data) - 2, step)}
    return len(pixels) <= 2


def _rgb(img: wx.Image) -> wx.Image:
    if img.HasAlpha():
        img.ClearAlpha()  # PrintWindow leaves the alpha byte 0: keep the colours only
    return img


def grab_hwnd(
    hwnd: int, size: wx.Size, *, client_only: bool, fallback: wx.Window | None
) -> wx.Image:
    """``hwnd`` drawn into a bitmap of ``size``; ``fallback`` (the same window) is copied
    from a DC when the platform cannot draw it off screen."""
    from untitled3000 import platform

    bmp = wx.Bitmap(max(1, size.width), max(1, size.height), 32)
    dc = wx.MemoryDC(bmp)
    dc.SetBackground(wx.BLACK_BRUSH)
    dc.Clear()
    ok = platform.print_window(hwnd, int(dc.GetHandle()), client_only=client_only)
    if not ok and fallback is not None:
        src: wx.DC = wx.ClientDC(fallback) if client_only else wx.WindowDC(fallback)
        dc.Blit(0, 0, size.width, size.height, src, 0, 0)
    dc.SelectObject(wx.NullBitmap)
    return _rgb(bmp.ConvertToImage())


def grab_screen(rect: wx.Rect) -> wx.Image:
    """A rectangle of the screen (physical pixels) — what is on top there."""
    bmp = wx.Bitmap(max(1, rect.width), max(1, rect.height), 32)
    dc = wx.MemoryDC(bmp)
    dc.Blit(0, 0, rect.width, rect.height, wx.ScreenDC(), rect.x, rect.y)
    dc.SelectObject(wx.NullBitmap)
    return _rgb(bmp.ConvertToImage())


def save_png(img: wx.Image, path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.SetOption(wx.IMAGE_OPTION_PNG_COMPRESSION_LEVEL, PNG_COMPRESSION)
    if not img.SaveFile(str(path), wx.BITMAP_TYPE_PNG):
        raise OSError(f"could not write {path}")
    return path.stat().st_size


# -- the sample project -----------------------------------------------------------------------
def git_env(home: Path) -> dict[str, str]:
    """Isolated git: no user / system config (hooks, signing, credential helpers), a fixed
    author. Set for the whole process — the editor's own git calls see it too."""
    empty = home / "empty-gitconfig"
    empty.write_text("", encoding="utf-8")
    name, email = GIT_AUTHOR
    return {
        "GIT_CONFIG_GLOBAL": str(empty),
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": name,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_NAME": name,
        "GIT_COMMITTER_EMAIL": email,
    }


def _git(git: str, cwd: Path, *args: str, date: str | None = None) -> None:
    env = dict(os.environ)
    if date is not None:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = date
    r = subprocess.run(
        [git, *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.decode(errors='replace')}")


def apply_edits(root: Path, edits: dict[str, list[tuple[str, str]]]) -> None:
    for rel, changes in edits.items():
        path = root / rel
        text = path.read_text(encoding="utf-8")
        for old, new in changes:
            if text.count(old) != 1:
                raise ValueError(f"{rel}: expected one {old!r}")
            text = text.replace(old, new)
        path.write_bytes(text.encode("utf-8"))


def make_project(dest: Path, git: str | None) -> Path:
    """The sample project in ``dest/<PROJECT_NAME>``: with ``git``, its history and the
    working-tree changes; without, just the files."""
    root = dest / PROJECT_NAME
    shutil.copytree(SAMPLE, root)
    if git is None:
        return root
    _git(git, root, "init", "-q", "-b", "main")
    for key, value in (("core.autocrlf", "false"), ("commit.gpgsign", "false")):
        _git(git, root, "config", key, value)
    for date, message, files in COMMITS:
        _git(git, root, "add", "--", *files)
        _git(git, root, "commit", "-q", "-m", message, date=date)
    apply_edits(root, STAGED_EDITS)
    _git(git, root, "add", "--", *STAGED_EDITS)
    apply_edits(root, UNSTAGED_EDITS)
    for rel, text in UNTRACKED.items():
        (root / rel).write_bytes(text.encode("utf-8"))
    return root


def write_settings(config_dir: Path) -> None:
    import json

    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "settings.jsonc").write_text(json.dumps(SETTINGS, indent=2), encoding="utf-8")


# -- the studio: the running editor and capture helpers ---------------------------------------
class Studio:
    def __init__(self, app: Application, frame: MainFrame, project: Path, has_git: bool) -> None:
        self.app = app
        self.frame = frame
        self.project = project
        self.has_git = has_git
        self.lsp_ready = False
        self.current = PROJECT_NAME  # which sample project is open
        self.django = False  # the tutorial project has a .venv with Django

    # -- editor helpers -------------------------------------------------------------------
    def path(self, rel: str) -> Path:
        from untitled3000.core.paths import normalize_path

        return normalize_path(self.project / rel)

    def open(self, rel: str) -> EditorView:
        """Open ``rel`` (or switch to its tab) and make it the active tab."""
        frame = self.frame
        p = self.path(rel)
        if frame.find_view(p) is None:
            frame.open_file(p)
            wait(lambda: frame.find_view(p) is not None, f"{rel} to open")
        view = frame.find_view(p)
        assert view is not None
        frame.focus_view(view)
        wait(lambda: frame.active_view() is view, f"{rel} to become the active tab")
        return view

    def caret(self, view: EditorView, line: int, col: int = 0) -> None:
        """Caret at ``line`` (0-based), ``col`` and the view scrolled to the top."""
        pos = view.PositionFromLine(line) + col
        view.SetSelection(pos, pos)
        view.SetFirstVisibleLine(0)
        self.frame._on_caret_moved(view)  # pyright: ignore[reportPrivateUsage]

    def show_pane(self, name: str, show: bool = True) -> None:
        panes = self.frame.panes
        if panes.is_shown(name) != show:
            if name in PANES_WITHOUT_TOGGLE:
                panes.show(name, show)
            else:
                self.frame.run_command(f"view.toggle_{name}")
        wait(lambda: self.frame.panes.is_shown(name) == show, f"pane {name}")

    def run(self, command: str, args: dict[str, Any] | None = None) -> None:
        if not self.frame.run_command(command, args):
            raise RuntimeError(f"command {command} did not run")

    def ready(self, seconds: float = 0.4) -> None:
        """Let layouts, debounces and repaints finish; show the caret of the active view as
        if it had the focus (the window may not be the foreground one) — no blinking."""
        settle(seconds)
        view = self.frame.active_view()
        for v in self.frame.views():
            v.SetSTCFocus(v is view)
        self.frame.Update()
        settle(0.15)

    # -- geometry (physical pixels, relative to the main window's client area) ------------
    def origin(self) -> wx.Point:
        return self.frame.ClientToScreen(wx.Point(0, 0))

    def client_size(self) -> wx.Size:
        """The whole client area incl. the status bar (wx leaves the status bar out)."""
        client = self.frame.GetClientSize()
        size = wx.Size(client.width, client.height)
        bar = self.frame.GetStatusBar()
        if bar is not None and bar.IsShown():
            size.height += bar.GetSize().height
        return size

    def rect_of(self, win: wx.Window) -> wx.Rect:
        r = _copy(win.GetScreenRect())
        o = self.origin()
        r.Offset(-o.x, -o.y)
        return r

    def pane_rect(self, name: str) -> wx.Rect:
        """A side pane incl. its caption."""
        import wx.aui as aui

        panes = self.frame.panes
        info = panes.pane(name)
        if not info.IsOk() or not info.IsShown():
            raise RuntimeError(f"pane {name} is not shown")
        r = self.rect_of(info.window)
        if info.HasCaption():
            caption = panes.mgr.GetArtProvider().GetMetric(aui.AUI_DOCKART_CAPTION_SIZE)
            r.y -= caption
            r.height += caption
        return r

    # -- capturing --------------------------------------------------------------------------
    def grab(self) -> wx.Image:
        """The main window's client area, web views pasted in from their own capture."""
        frame = self.frame
        img = grab_hwnd(
            int(frame.GetHandle()), self.client_size(), client_only=True, fallback=frame
        )
        for web in self._web_views(frame):
            self._paste_web_view(img, web)
        return img

    def _web_views(self, win: wx.Window) -> Iterator[Any]:
        import wx.html2 as html2

        for child in win.GetChildren():
            if isinstance(child, html2.WebView):
                if child.IsShownOnScreen():
                    yield child
            else:
                yield from self._web_views(child)

    def _paste_web_view(self, img: wx.Image, web: Any) -> None:
        from untitled3000 import platform

        box: list[bytes | None] = []
        started = platform.capture_web_view(web.GetNativeBackend(), box.append)
        where = web.ClientToScreen(wx.Point(0, 0)) - self.origin()
        size = web.GetClientSize()
        if started and pump(lambda: bool(box), 10.0) and box[0]:
            shot = wx.Bitmap.FromPNGData(box[0]).ConvertToImage()
            if shot.IsOk():
                img.Paste(_rgb(shot), where.x, where.y)
                return
        # no CapturePreview: PrintWindow drew the page itself — unless it came out black
        part = img.GetSubImage(wx.Rect(where, size).Intersect(wx.Rect(img.GetSize())))
        if is_blank(part):
            print("  warning: the web view came out blank (no CapturePreview here)")

    def grab_window(self, win: wx.Window) -> wx.Image:
        """A top-level window of its own (dialog, popup panel) incl. its frame."""
        return grab_hwnd(int(win.GetHandle()), win.GetSize(), client_only=False, fallback=win)

    def paste_window(self, img: wx.Image, win: wx.Window) -> wx.Rect:
        """Paste a popup window into a client-area capture where it is on screen."""
        rect = self.rect_of(win)
        img.Paste(self.grab_window(win), rect.x, rect.y)
        return rect

    def grab_with_menu(
        self, open_menu: Callable[[], None], keys: tuple[str, ...] = ()
    ) -> tuple[wx.Image, wx.Rect]:
        """Open a native popup menu (``open_menu`` returns when it closes) and capture the
        window with the menu on top. A timer does the work while the menu's modal loop
        runs, then closes the menu. ``keys`` are pressed in the open menu first (``up``,
        ``right``: the last item's submenu opens and is captured too)."""
        from untitled3000 import platform

        if not platform.IS_WINDOWS:
            raise Skip("menu shots need Windows")
        box: dict[str, Any] = {}
        deadline = time.monotonic() + 5.0

        def capture() -> None:
            try:
                img = self.grab()
                union: wx.Rect | None = None
                o = self.origin()
                for hwnd, (left, top, right, bottom) in reversed(platform.popup_menu_windows()):
                    screen = wx.Rect(left, top, right - left, bottom - top)
                    part = grab_hwnd(hwnd, screen.GetSize(), client_only=False, fallback=None)
                    if is_blank(part):
                        part = grab_screen(screen)  # menus are topmost: the screen has them
                    img.Paste(part, left - o.x, top - o.y)
                    r = wx.Rect(left - o.x, top - o.y, screen.width, screen.height)
                    union = r if union is None else union.Union(r)
                box["result"] = (img, union)
            except Exception as e:
                box["error"] = e
            finally:
                platform.close_popup_menu()

        def look() -> None:
            menus = platform.popup_menu_windows()
            if menus:
                for key in keys:
                    platform.press_popup_menu_key(menus[0][0], key)
                wx.CallLater(400 + 400 * bool(keys), capture)  # let the fade-ins finish
            elif time.monotonic() < deadline:
                wx.CallLater(100, look)

        wx.CallLater(100, look)
        open_menu()  # modal: returns once capture() closed the menu
        settle(0.2)
        if "error" in box:
            raise box["error"]
        if "result" not in box or box["result"][1] is None:
            raise RuntimeError("the popup menu did not open")
        return box["result"]

    # -- language servers -----------------------------------------------------------------
    def wait_lsp(self, view: EditorView) -> bool:
        """Wait until the Python language servers answered for ``view``; False when none is
        configured / installed (shots that need them are skipped)."""
        hub = self.app.lsp
        names = hub.servers_for("python") if hub.enabled() else []
        if not names or not pump(lambda: view.lsp_doc is not None, 15.0):
            return False
        proj = view.lsp_doc.project

        def settled() -> bool:
            states = [proj.states.get(n) for n in names]
            return all(
                st is not None
                and (
                    st.state in ("running", "missing")
                    or (st.state == "crashed" and not st.will_restart)
                )
                for st in states
            )

        if not pump(settled, 90.0):
            return False
        running = any(proj.states[n].state == "running" for n in names)
        if running:
            settle(1.5)  # first diagnostics / symbols
        return running


@contextmanager
def menu_at(win: wx.Window, pos: wx.Point) -> Iterator[None]:
    """Make ``win.PopupMenu(menu)`` open at ``pos`` (client coordinates of ``win``) instead of
    at the mouse pointer, which the tool never moves."""
    original = type(win).PopupMenu
    win.PopupMenu = lambda menu, *a, **k: original(win, menu, pos)  # pyright: ignore[reportAttributeAccessIssue]
    try:
        yield
    finally:
        del win.PopupMenu


def _copy(r: wx.Rect) -> wx.Rect:
    return wx.Rect(r.x, r.y, r.width, r.height)


def _add(a: wx.Point, b: wx.Point) -> wx.Point:
    return wx.Point(a.x + b.x, a.y + b.y)


def crop(img: wx.Image, rect: wx.Rect, margin: int = 0) -> wx.Image:
    r = _copy(rect)
    r.Inflate(margin, margin)
    r = r.Intersect(wx.Rect(img.GetSize()))
    return img.GetSubImage(r)


# -- the shots ----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Shot:
    name: str  # docs/user/images/<name>.png
    what: str
    make: Callable[[Studio], wx.Image]
    needs: tuple[str, ...] = ()  # "git", "webview", "lsp", "menus", "django"
    project: str = PROJECT_NAME  # the sample it is made in: shapes or the tutorial's bookshelf
    theme: str | None = None  # made in this theme only (a second run of the tool for it)


SHOTS: list[Shot] = []


def shot(
    name: str, what: str, *needs: str, project: str = PROJECT_NAME, theme: str | None = None
) -> Callable[[Callable[[Studio], wx.Image]], Any]:
    def register(fn: Callable[[Studio], wx.Image]) -> Callable[[Studio], wx.Image]:
        SHOTS.append(Shot(name, what, fn, needs, project, theme))
        return fn

    return register


def _geometry(s: Studio) -> EditorView:
    """The base state: geometry.py active, caret in Rectangle.area."""
    view = s.open("shapes/geometry.py")
    s.caret(view, 27, 8)
    return view


@shot("editor-overview", "the window: file tree, outline, editor with git bars, minimap")
def overview(s: Studio) -> wx.Image:
    _geometry(s)
    s.ready()
    return s.grab()


@shot("outline-pane", "the Outline pane of geometry.py, the caret's symbol highlighted")
def outline_pane(s: Studio) -> wx.Image:
    _geometry(s)
    wait(lambda: bool(s.frame.outline.symbols), "the outline")
    s.ready()
    return crop(s.grab(), s.pane_rect("outline"))


@shot("command-palette", "the command palette with a typed query")
def command_palette(s: Studio) -> wx.Image:
    _geometry(s)
    s.run("palette.show_commands")
    panel = s.frame.quick_panel()
    panel.input.SetValue("toggle pane")
    wait(lambda: panel.IsShown() and bool(panel.results), "the palette")
    s.ready()
    try:
        img = s.grab()
        rect = s.paste_window(img, panel)
    finally:
        panel.dismiss()
    return crop(img, rect, s.frame.FromDIP(24))


@shot("goto-anything", "Goto Anything listing files for a typed name")
def goto_anything(s: Studio) -> wx.Image:
    _geometry(s)
    s.run("goto.anything", {"initial": "geo"})
    panel = s.frame.quick_panel()
    wait(lambda: panel.IsShown() and len(panel.results) >= 2, "Goto Anything results")
    s.ready(0.6)  # the highlighted entry is previewed in a tab behind
    try:
        img = s.grab()
        rect = s.paste_window(img, panel)
    finally:
        panel.dismiss()
    settle(0.3)
    return crop(img, rect, s.frame.FromDIP(24))


@shot("git-changes", "the Changes pane and the change bars in the editor gutter", "git")
def git_changes(s: Studio) -> wx.Image:
    frame = s.frame
    _geometry(s)
    s.show_pane("outline", False)
    s.show_pane("git")
    pane = frame.git_pane
    try:
        wait(lambda: pane.built and pane.state is not None, "the Changes pane", 15)
        st = pane.state

        def listed() -> bool:
            status = st.status if st is not None else None
            return status is not None and all(
                status.get(rel) is not None for rel in [*UNSTAGED_EDITS, *STAGED_EDITS, *UNTRACKED]
            )

        wait(listed, "git status", 15)
        view = frame.active_view()
        assert view is not None
        wait(
            lambda: view.git_doc is not None and view.git_doc.computed == view.change_counter,
            "the gutter",
        )
        view.SetFirstVisibleLine(19)  # the changed lines: added, modified, deleted
        s.ready(0.8)
        files, git = s.pane_rect("files"), s.pane_rect("git")
        center = s.rect_of(frame.center)
        right = center.x + min(center.width, frame.FromDIP(620))
        top = min(files.y, git.y)
        return crop(s.grab(), wx.Rect(0, top, right, git.Bottom - top + 1))
    finally:
        s.show_pane("git", False)
        s.show_pane("outline")


@shot("git-diff", "a diff tab (Git: Diff File)", "git")
def git_diff(s: Studio) -> wx.Image:
    frame = s.frame
    view = _geometry(s)
    wait(lambda: view.git_doc is not None and view.git_doc.base is not None, "git")
    before = len(frame.views())
    s.run("git.diff_file")
    wait(lambda: len(frame.views()) == before + 1, "the diff tab")
    diff = frame.active_view()
    assert diff is not None
    try:
        diff.SetSelection(0, 0)
        s.ready()
        region = s.rect_of(frame.center)
        region.height = min(region.height, frame.FromDIP(580))  # the diff is ~30 lines
        return crop(s.grab(), region)
    finally:
        s.run("tab.close")
        settle()


@shot("tab-menu", "the tab context menu", "menus")
def tab_menu(s: Studio) -> wx.Image:
    frame = s.frame
    view = _geometry(s)
    s.open("shapes/report.py")
    s.open("README.md")
    frame.focus_view(view)
    s.ready()
    nb = frame.notebook
    bar = nb.bar_of(view.page)
    assert bar is not None
    group = nb.group_pages(view.page)
    tab = bar.tab_rect(group.index(view.page))
    assert tab is not None
    pos = frame.ScreenToClient(
        bar.ClientToScreen(_add(tab.GetBottomLeft(), wx.Point(tab.width // 2, -4)))
    )
    with menu_at(frame, pos):
        img, menu = s.grab_with_menu(lambda: nb.request_menu(view.page))
    top = s.rect_of(bar).y
    region = wx.Rect(0, top, 1, 1).Union(menu)
    region.x = s.rect_of(frame.center).x
    region.width = menu.Right - region.x + 1
    return crop(img, region, frame.FromDIP(16))


@shot("file-tree-menu", "the file tree's context menu on a file", "menus")
def file_tree_menu(s: Studio) -> wx.Image:
    frame = s.frame
    _geometry(s)
    sb = frame.sidebar
    assert sb is not None
    item = sb.find_item(s.path("shapes/report.py"))
    assert item is not None
    sb.tree.SelectItem(item)
    s.ready()
    r = sb.tree.GetBoundingRect(item, textOnly=True)
    assert r is not None
    pos = sb.ScreenToClient(
        sb.tree.ClientToScreen(_add(r.GetTopRight(), wx.Point(6, r.height // 2)))
    )

    def open_menu() -> None:
        evt = wx.TreeEvent(wx.wxEVT_TREE_ITEM_MENU, sb.tree, item)
        sb.tree.GetEventHandler().ProcessEvent(evt)

    with menu_at(sb, pos):
        img, menu = s.grab_with_menu(open_menu)
    files = s.pane_rect("files")
    region = _copy(files).Union(menu)
    region.height = min(region.height, menu.Bottom - region.y + frame.FromDIP(16))
    return crop(img, region)


def _readme(s: Studio) -> Any:  # EditorPage
    view = s.open("README.md")
    s.caret(view, 0)
    return view.page


def _wait_preview(s: Studio, page: Any) -> None:
    wait(
        lambda: page.preview is not None and page.preview.ready and page.preview.rendered_chars > 0,
        "the Markdown preview",
        20,
    )
    _wait_mermaid(page.preview)


def _wait_mermaid(preview: Any) -> None:
    """Until no Mermaid block is left to draw (the diagram renders after the text)."""
    script = "document.querySelectorAll('pre.mermaid:not([data-u3k-mermaid])').length"
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if _js(preview.web, script) == "0":
            settle(0.5)  # the SVG fades / lays out
            return
        settle(0.2)
    print("  warning: the Mermaid diagram did not finish")


def _js(web: Any, script: str) -> str | None:
    """Evaluate ``script`` in the page (asynchronously — a synchronous ``RunScript`` inside
    a nested event loop never returns); None when no answer came."""
    import wx.html2 as html2

    box: list[str] = []

    def got(evt: Any) -> None:
        box.append(evt.GetString())

    web.Bind(html2.EVT_WEBVIEW_SCRIPT_RESULT, got)
    try:
        web.RunScriptAsync(script)
        pump(lambda: bool(box), 3.0)
    finally:
        web.Unbind(html2.EVT_WEBVIEW_SCRIPT_RESULT, handler=got)
    return box[0].strip() if box else None


@shot("markdown-preview", "a Markdown tab showing its Preview (Edit / Preview tabs)", "webview")
def markdown_preview(s: Studio) -> wx.Image:
    page = _readme(s)
    if page.md_shown != "preview":
        s.run("markdown.toggle_preview")
    try:
        _wait_preview(s, page)
        s.ready()
        return crop(s.grab(), s.rect_of(s.frame.center))
    finally:
        s.run("markdown.toggle_preview")
        settle()


@shot(
    "markdown-side-by-side",
    "a Markdown tab with the editor and the preview side by side",
    "webview",
)
def markdown_side_by_side(s: Studio) -> wx.Image:
    page = _readme(s)
    s.run("markdown.toggle_side_by_side")
    try:
        _wait_preview(s, page)
        s.ready()
        return crop(s.grab(), s.rect_of(s.frame.center))
    finally:
        s.run("markdown.toggle_side_by_side")
        settle()


@shot("find-panel", "the find panel with the matches highlighted")
def find_panel(s: Studio) -> wx.Image:
    frame = s.frame
    view = _geometry(s)
    s.caret(view, 0)
    s.run("find.show")
    panel = frame.find_panel
    try:
        panel.find_text.SetValue("area")
        panel.refresh(incremental=True)
        wait(lambda: bool(panel.matches), "find matches")
        s.ready()
        return crop(s.grab(), s.rect_of(frame.center))
    finally:
        s.run("find.close")
        settle()


@shot("problems-pane", "the Problems pane with an error from the language servers", "lsp")
def problems_pane(s: Studio) -> wx.Image:
    from untitled3000.core.diagnostics import Severity

    frame = s.frame
    view = s.open("shapes/report.py")
    if not s.wait_lsp(view):
        raise Skip("no Python language server running (basedpyright / ruff)")
    line = view.LineFromPosition(view.GetText().index("    print(format_table(shapes))"))
    pos = view.PositionFromLine(line + 1)
    view.InsertText(pos, PROBLEM_LINE)
    doc = view.lsp_doc
    assert doc is not None
    store = doc.project.store
    try:
        wait(
            lambda: any(d.severity == Severity.ERROR for d in store.get(doc.uri)),
            "an error from the language servers",
            30,
        )
        s.run("view.show_problems")
        wait(lambda: bool(frame.problems.rows), "the Problems pane")
        bad = line + 1
        s.caret(view, bad, 10)
        view.SetFirstVisibleLine(max(0, bad - view.LinesOnScreen() + 4))
        s.ready(1.0)
        # the squiggly line a few lines above the pane, and the pane
        y = s.rect_of(view).y + view.PointFromPosition(view.PositionFromLine(bad)).y
        top = max(s.rect_of(frame.center).y, y - 6 * view.TextHeight(bad))
        problems = s.pane_rect("problems")
        return crop(s.grab(), wx.Rect(0, top, problems.Right + 1, problems.Bottom - top + 1))
    finally:
        s.show_pane("problems", False)
        while view.dirty and view.CanUndo():
            view.Undo()


@shot("about", "Help: About")
def about(s: Studio) -> wx.Image:
    from untitled3000.ui.about import AboutDialog

    dlg = AboutDialog(s.frame)
    try:
        dlg.CentreOnParent()
        dlg.Show()
        wait(dlg.IsShownOnScreen, "the About dialog")
        settle(0.6)
        return s.grab_window(dlg)
    finally:
        dlg.Destroy()


# -- the tutorial (docs/user/tutorial.md) on its Bookshelf project ------------------------------
# The shots follow the tutorial's steps in order; the steps that change files (Ctrl+D, the ruff
# fix, the rename, the commit) are replayed on disk by idempotent helpers, so a single shot
# made on its own shows the same state too.
TUTORIAL = "bookshelf"  # services.tutorial.PROJECT_NAME
COMMIT_MESSAGE = "Rename with_vat to gross_price, drop an unused import"

#: what Claude Code proposes in the diff shot (Claude ▸ Document on books/views.py)
CLAUDE_VIEWS = '''from django.shortcuts import get_object_or_404, render

from books.models import Book
from books.pricing import format_price, gross_price


def book_list(request):
    """The books in stock, each with its gross price, for books/book_list.html."""
    books = Book.objects.filter(in_stock=True).select_related("author")
    rows = [(book, format_price(gross_price(book.price_cents))) for book in books]
    return render(request, "books/book_list.html", {"rows": rows})


def book_detail(request, pk: int):
    """One book with its gross price; 404 when there is no book ``pk``."""
    book = get_object_or_404(Book, pk=pk)
    price = format_price(gross_price(book.price_cents))
    return render(request, "books/book_detail.html", {"book": book, "price": price})
'''

#: what `docker compose logs` prints for the web service in the Docker shot (fake docker)
WEB_LOG = [
    "web-1  | Watching for file changes with StatReloader",
    "web-1  | Performing system checks...",
    "web-1  | ",
    "web-1  | System check identified no issues (0 silenced).",
    "web-1  | November 29, 2026 - 10:15:02",
    "web-1  | Django version 6.1.3, using settings 'config.settings'",
    "web-1  | Starting development server at http://0.0.0.0:8000/",
    "web-1  | Quit the server with CONTROL-C.",
    "web-1  | ",
    'web-1  | [29/Nov/2026 10:15:09] "GET / HTTP/1.1" 200 812',
    'web-1  | [29/Nov/2026 10:15:11] "GET /books/1/ HTTP/1.1" 200 431',
]


def make_venv(root: Path) -> bool:
    """``root/.venv`` with the project's requirements (Django, pytest, django-stubs …), made
    with uv — what the tutorial's reader makes with ``python -m venv`` and pip. False (and
    the shots that need Django are skipped) without uv or when the install fails."""
    uv = shutil.which("uv")
    if uv is None:
        print("  no uv on PATH: the tutorial project gets no .venv")
        return False
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    venv = str(root / ".venv")
    for argv in (
        [uv, "venv", "-q", "--python", "3.12", venv],
        [uv, "pip", "install", "-q", "--python", venv, "-r", str(root / "requirements.txt")],
    ):
        r = subprocess.run(
            argv,
            env=env,
            capture_output=True,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if r.returncode != 0:
            print(f"  uv {argv[1]} failed: {r.stderr.decode(errors='replace').strip()}")
            return False
    return True


def work_folder() -> Path:
    """The run's folder: the sample projects and ``U3K_HOME``. Paths inside it show up in the
    images (Find in Files, the diff bar, the Problems pane), so on Windows it is
    ``%PUBLIC%\\Documents\\u3k-screenshots`` — unlike the temporary folder it names no user —
    emptied first (what a previous run could not delete); elsewhere a temporary folder."""
    public = os.environ.get("PUBLIC")
    if public and (Path(public) / "Documents").is_dir():
        folder = Path(public) / "Documents" / "u3k-screenshots"
        remove_tree(folder)
        if not folder.exists():
            folder.mkdir()
            return folder
    return Path(tempfile.mkdtemp(prefix="u3k-shots-"))


def remove_tree(folder: Path) -> None:
    """Delete ``folder`` incl. read-only files (git objects); what is in use stays."""
    import stat

    def force(fn: Callable[..., Any], path: str, _exc: BaseException) -> None:
        try:
            os.chmod(path, stat.S_IWRITE)
            fn(path)
        except OSError:
            pass

    if folder.exists():
        shutil.rmtree(folder, onexc=force)


def make_tutorial_project(home: Path, git: str | None) -> tuple[Path, bool]:
    """The tutorial project, made the way Help: Create Tutorial Project… makes it, with a
    .venv: ``(folder, Django installed)``."""
    import asyncio

    from untitled3000.core.paths import normalize_path
    from untitled3000.services import tutorial
    from untitled3000.services.git import GitRunner

    runner = GitRunner(git) if git else None
    created = asyncio.run(tutorial.create_tutorial_project(home, runner))
    if created.git_error:
        print(f"  the tutorial project has no git history: {created.git_error}")
    root = normalize_path(created.root)
    return root, make_venv(root)


def _find(view: EditorView, needle: str, nth: int = 0) -> tuple[int, int]:
    """(line, byte column) of the ``nth`` occurrence of ``needle`` in the view's text."""
    text = view.GetText()
    i = -1
    for _ in range(nth + 1):
        i = text.index(needle, i + 1)
    start = text.rfind("\n", 0, i) + 1
    return text.count("\n", 0, i), len(text[start:i].encode("utf-8"))


def _at(s: Studio, view: EditorView, needle: str, offset: int = 0, *, top: int = 0) -> int:
    """Caret ``offset`` bytes into the first ``needle``, the view scrolled to ``top``;
    returns the line."""
    line, col = _find(view, needle)
    pos = view.PositionFromLine(line) + col + offset
    view.SetSelection(pos, pos)
    view.SetFirstVisibleLine(top)
    s.frame._on_caret_moved(view)  # pyright: ignore[reportPrivateUsage]
    return line


def _edit_on_disk(s: Studio, rel: str, changes: list[tuple[str, str]]) -> None:
    """Replace text in a project file on disk (every occurrence; skipped when already done)
    and wait until an open tab of it has reloaded."""
    path = s.path(rel)
    text = path.read_text(encoding="utf-8")
    new = text
    for old, repl in changes:
        new = new.replace(old, repl)
    if new == text:
        return
    path.write_bytes(new.encode("utf-8"))
    view = s.frame.find_view(path)
    if view is not None:
        wait(lambda: view.GetText() == new, f"{rel} to reload", 10)


def _step_net(s: Studio) -> None:
    """Multiple cursors: ``cents`` → ``net`` in with_vat (Ctrl+D twice, type, save)."""
    _edit_on_disk(
        s,
        "books/pricing.py",
        [("def with_vat(cents: int", "def with_vat(net: int"), ("round(cents *", "round(net *")],
    )


def _step_ruff_fix(s: Studio) -> None:
    """Code actions: ruff's *Remove unused import* in books/views.py (then save)."""
    _edit_on_disk(s, "books/views.py", [("from django.http import HttpResponse\n", "")])


def _step_rename(s: Studio) -> None:
    """F2 on with_vat → gross_price: the definition and every use (tests included)."""
    _step_net(s)
    _step_ruff_fix(s)
    _edit_on_disk(s, "books/pricing.py", [("def with_vat(", "def gross_price(")])
    _edit_on_disk(s, "books/views.py", [("with_vat", "gross_price")])
    _edit_on_disk(
        s,
        "tests/test_pricing.py",
        [
            ("format_price, with_vat", "format_price, gross_price"),
            ("assert with_vat(", "assert gross_price("),
        ],
    )


def _git_pane(s: Studio, rels: list[str]) -> Any:
    """Show the Changes pane and wait until git reported ``rels``."""
    s.show_pane("outline", False)
    s.show_pane("git")
    pane = s.frame.git_pane
    wait(lambda: pane.built and pane.state is not None, "the Changes pane", 15)

    def listed() -> bool:
        st = pane.state
        status = st.status if st is not None else None
        return status is not None and all(status.get(rel) is not None for rel in rels)

    wait(listed, "git status", 15)
    return pane


def _commit(s: Studio) -> None:
    """The Git chapter ends with a commit (stage every file, Ctrl+Enter in the pane)."""
    pane = s.frame.git_pane
    st = pane.state if pane.built else None
    if st is None or st.status is None or not any(st.status.get(r) for r in _CHANGED):
        return
    for rel in _CHANGED:
        s.open(rel)
        s.run("git.stage_file")
    wait(lambda: all(_staged(pane, r) for r in _CHANGED), "everything staged", 15)
    pane.message.SetValue(COMMIT_MESSAGE)
    pane.commit()

    def committed() -> bool:
        st = pane.state
        return (
            st is not None and st.status is not None and not any(st.status.get(r) for r in _CHANGED)
        )

    wait(committed, "the commit", 15)


_CHANGED = ["books/pricing.py", "books/views.py", "tests/test_pricing.py"]


def _staged(pane: Any, rel: str) -> bool:
    st = pane.state
    entry = st.status.get(rel) if st is not None and st.status is not None else None
    return entry is not None and getattr(entry, "index", " ") not in (" ", ".", "?")


@shot(
    "tutorial-project",
    "the Bookshelf project: Files tree, Outline, books/models.py",
    project=TUTORIAL,
)
def t_project(s: Studio) -> wx.Image:
    view = s.open("books/models.py")
    _at(s, view, "class Book", 6)
    wait(lambda: bool(s.frame.outline.symbols), "the outline")
    s.ready()
    return s.grab()


@shot("tutorial-goto-symbol", "Goto Anything with @: the symbols of models.py", project=TUTORIAL)
def t_goto_symbol(s: Studio) -> wx.Image:
    view = s.open("books/models.py")
    s.caret(view, 0)
    s.run("goto.anything", {"initial": "@"})
    panel = s.frame.quick_panel()
    wait(lambda: panel.IsShown() and len(panel.results) >= 5, "the symbols")
    s.ready(0.6)
    try:
        img = s.grab()
        rect = s.paste_window(img, panel)
    finally:
        panel.dismiss()
    settle(0.3)
    return crop(img, rect, s.frame.FromDIP(24))


@shot("tutorial-multi-cursor", "two selections of cents made with Ctrl+D", project=TUTORIAL)
def t_multi_cursor(s: Studio) -> wx.Image:
    view = s.open("books/pricing.py")
    if "with_vat(cents" not in view.GetText():
        raise Skip("books/pricing.py was changed already (run the tutorial shots in order)")
    _at(s, view, "cents: int, rate", 2)
    s.run("editor.add_next_occurrence")
    s.run("editor.add_next_occurrence")
    wait(lambda: view.GetSelections() == 2, "two selections")
    try:
        s.ready()
        region = s.rect_of(s.frame.center)
        region.height = min(region.height, s.frame.FromDIP(300))
        return crop(s.grab(), region)
    finally:
        s.run("editor.single_selection")
        _step_net(s)


@shot("tutorial-find-in-files", "Find in Files: with_vat in three files", project=TUTORIAL)
def t_find_in_files(s: Studio) -> wx.Image:
    frame = s.frame
    view = s.open("books/views.py")
    s.caret(view, 0)
    s.run("find.in_files")
    panel = frame.find_panel
    try:
        panel.find_text.SetValue("with_vat")
        panel.where_text.SetValue("")
        panel.find_in_files()
        wait(lambda: "matches in" in frame.find_results.GetText(), "the search", 20)
        s.ready()
        results = s.pane_rect("find_results")
        top = s.rect_of(panel).y
        return crop(s.grab(), wx.Rect(0, top, results.Right + 1, results.Bottom - top + 1))
    finally:
        s.run("find.close")
        s.show_pane("find_results", False)
        settle()


@shot(
    "tutorial-completion",
    "completion after book. in a Django view",
    "lsp",
    "django",
    project=TUTORIAL,
)
def t_completion(s: Studio) -> wx.Image:
    frame = s.frame
    view = s.open("books/views.py")
    if not s.wait_lsp(view):
        raise Skip("no Python language server running")
    line, _ = _find(view, "    price = format_price")
    pos = view.GetLineEndPosition(line)
    view.SetSelection(pos, pos)
    view.AddText("\n    book.")
    feats = frame.lsp.features
    try:
        s.run("lsp.complete")
        wait(feats.completion_visible, "the completion list", 30)
        popup = feats.popup()
        settle(1.0)  # the documentation box of the first entry
        s.ready()
        img = s.grab()
        rect = s.paste_window(img, popup)
        center = s.rect_of(frame.center)
        region = wx.Rect(center.x, center.y, 1, 1).Union(rect)
        region.width = max(region.width, frame.FromDIP(640))
        return crop(img, region, frame.FromDIP(12))
    finally:
        feats.dismiss()
        while view.dirty and view.CanUndo():
            view.Undo()


def _popup_child(win: wx.Window) -> wx.Window | None:
    """A shown popup window among ``win``'s children (Scintilla's call tip)."""
    for child in win.GetChildren():
        if child.IsShown() and isinstance(child, wx.PopupWindow | wx.TopLevelWindow):
            return child
    return None


@shot(
    "tutorial-hover",
    "the hover tip of gross_price's predecessor with_vat",
    "lsp",
    "django",
    project=TUTORIAL,
)
def t_hover(s: Studio) -> wx.Image:
    frame = s.frame
    _step_net(s)
    view = s.open("books/views.py")
    if not s.wait_lsp(view):
        raise Skip("no Python language server running")
    _at(s, view, "with_vat(book", 3)
    for _ in range(4):  # the server may still be busy with the files changed on disk
        s.run("lsp.hover")
        if pump(view.CallTipActive, 8.0):
            break
    wait(view.CallTipActive, "the hover tip", 1)
    wait(lambda: _popup_child(view) is not None, "the tip window", 5)
    tip = _popup_child(view)
    assert tip is not None
    s.ready(0.6)
    try:
        img = s.grab()
        rect = s.rect_of(tip)
        img.Paste(
            grab_hwnd(int(tip.GetHandle()), tip.GetSize(), client_only=False, fallback=tip),
            rect.x,
            rect.y,
        )
        center = s.rect_of(frame.center)
        region = wx.Rect(center.x, center.y, 1, 1).Union(rect)
        region.width = max(region.width, frame.FromDIP(640))
        return crop(img, region, frame.FromDIP(12))
    finally:
        view.CallTipCancel()


@shot(
    "tutorial-code-action",
    "ruff's quick fix for an unused import (Ctrl+.)",
    "lsp",
    project=TUTORIAL,
)
def t_code_action(s: Studio) -> wx.Image:
    frame = s.frame
    view = s.open("books/views.py")
    if "import HttpResponse" not in view.GetText():
        raise Skip("books/views.py was fixed already (run the tutorial shots in order)")
    if not s.wait_lsp(view):
        raise Skip("no Python language server running")
    _at(s, view, "HttpResponse", 4)
    doc = view.lsp_doc
    assert doc is not None
    store = doc.project.store
    wait(lambda: any("HttpResponse" in d.message for d in store.get(doc.uri)), "ruff's warning", 30)
    s.run("lsp.code_actions")
    panel = frame.quick_panel()
    try:
        wait(lambda: panel.IsShown() and bool(panel.results), "the code actions", 20)
        s.ready(0.6)
        img = s.grab()
        rect = s.paste_window(img, panel)
        center = s.rect_of(frame.center)
        region = wx.Rect(center.x, center.y, center.width, 1).Union(rect)
        region.height = max(region.height, frame.FromDIP(260))
        return crop(img, region)
    finally:
        panel.dismiss()
        settle(0.3)
        _step_ruff_fix(s)


@shot(
    "tutorial-git",
    "the Changes pane, change bars and inline blame after the rename",
    "git",
    project=TUTORIAL,
)
def t_git(s: Studio) -> wx.Image:
    frame = s.frame
    _step_rename(s)
    s.run("git.blame_toggle")
    try:
        s.open("books/pricing.py")
        pane = _git_pane(s, _CHANGED)
        s.run("git.stage_file")
        wait(lambda: _staged(pane, "books/pricing.py"), "pricing.py staged", 15)
        view = s.open("books/views.py")
        _at(s, view, "    price = ", 4)  # a short changed line: its blame fits beside it
        wait(
            lambda: view.git_doc is not None and view.git_doc.computed == view.change_counter,
            "the gutter",
        )
        settle(2.0)  # the blame of the caret line, the file tree's colours
        s.ready()
        files, git = s.pane_rect("files"), s.pane_rect("git")
        center = s.rect_of(frame.center)
        right = center.x + min(center.width, frame.FromDIP(820))
        top = min(files.y, git.y)
        return crop(s.grab(), wx.Rect(0, top, right, git.Bottom - top + 1))
    finally:
        s.run("git.blame_toggle")
        _commit(s)
        s.show_pane("git", False)
        s.show_pane("outline")


@shot(
    "tutorial-debug",
    "paused at a breakpoint in a view while pytest runs",
    "django",
    project=TUTORIAL,
)
def t_debug(s: Studio) -> wx.Image:
    frame = s.frame
    _step_rename(s)
    view = s.open("books/views.py")
    _at(s, view, "    rows = ", 4)
    s.run("debug.toggle_breakpoint")
    dbg = frame.debug
    try:
        s.open("tests/test_views.py")
        s.run("debug.start", {"name": "pytest: Current File"})
        wait(lambda: dbg.stopped, "the breakpoint", 120)
        wait(lambda: frame.active_view() is view, "views.py at the breakpoint", 10)
        tree = dbg.panes.variables.vt.tree

        def has_locals() -> bool:
            root = tree.GetRootItem()
            return root.IsOk() and tree.GetCount() > 3

        wait(has_locals, "the variables", 20)
        settle(1.5)
        s.ready()
        return s.grab()
    finally:
        if dbg.alive:
            s.run("debug.stop")
            wait(lambda: not dbg.alive, "the debug session to end", 20)
        v = s.open("books/views.py")
        _at(s, v, "    rows = ", 4)
        s.run("debug.toggle_breakpoint")
        settle(0.5)


def _plain(text: str) -> str:
    import re

    return re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07", "", text)


@shot(
    "tutorial-terminal",
    "PowerShell in the Terminal pane running the tests",
    "django",
    project=TUTORIAL,
)
def t_terminal(s: Studio) -> wx.Image:
    from untitled3000 import platform

    if not platform.IS_WINDOWS:
        raise Skip("the shot uses PowerShell")
    mgr = s.frame.ext.get("terminal")
    out: list[str] = []
    original = mgr._output  # pyright: ignore[reportPrivateUsage]

    def tap(t: Any, text: str) -> None:
        out.append(text)
        original(t, text)

    mgr._output = tap  # pyright: ignore[reportPrivateUsage]
    term = None
    try:
        term = mgr.new_terminal("powershell", focus=False)
        assert term is not None
        wait(lambda: _plain("".join(out)).count("PS bookshelf>") >= 1, "the prompt", 40)
        mgr.page_input(term.id, ".venv\\Scripts\\python -m pytest\r")
        wait(lambda: " passed" in _plain("".join(out)), "the tests", 90)
        wait(lambda: _plain("".join(out)).count("PS bookshelf>") >= 2, "the prompt again", 20)
        settle(1.0)
        s.ready()
        return crop(s.grab(), s.pane_rect("terminal"))
    finally:
        del mgr._output  # pyright: ignore[reportPrivateUsage]
        if term is not None:
            s.run("terminal.kill")
            settle(0.5)
        s.show_pane("terminal", False)


def _docker_state(s: Studio) -> list[str]:
    """A fake docker (tests/fake_docker.py) answering for the Bookshelf services."""
    import json

    root = str(s.project)
    bind = [{"type": "bind", "source": root, "target": "/app", "bind": {}}]
    config = {
        "name": "bookshelf",
        "services": {
            "web": {
                "build": {"context": root},
                "image": "bookshelf-web",
                "working_dir": "/app",
                "command": ["python", "manage.py", "runserver", "0.0.0.0:8000"],
                "volumes": bind,
                "ports": [
                    {
                        "mode": "ingress",
                        "host_ip": "127.0.0.1",
                        "target": 8000,
                        "published": "8000",
                        "protocol": "tcp",
                    }
                ],
            },
            "db": {"image": "postgres:18-alpine"},
        },
    }
    rows = [
        {
            "Name": "bookshelf-web-1",
            "Service": "web",
            "State": "running",
            "Health": "",
            "ExitCode": 0,
            "Status": "Up 2 minutes",
            "Publishers": [
                {"URL": "127.0.0.1", "TargetPort": 8000, "PublishedPort": 8000, "Protocol": "tcp"}
            ],
        },
        {
            "Name": "bookshelf-db-1",
            "Service": "db",
            "State": "running",
            "Health": "healthy",
            "ExitCode": 0,
            "Status": "Up 2 minutes (healthy)",
            "Publishers": [],
        },
    ]
    version = {"Client": {"Version": "28.4.0"}, "Server": {"Version": "28.4.0"}}
    responses = {
        "version --format json": {"stdout": json.dumps(version)},
        "compose version --short": {"stdout": "2.39.4\n"},
        "compose config --format json": {"stdout": json.dumps(config)},
        "compose ps --all --format json": {"stdout": "".join(json.dumps(r) + "\n" for r in rows)},
        "compose events --json": {"lines": ["noise"], "delay": 0.2, "forever": True},
        "compose logs -f --tail 500 --no-color web": {
            "lines": WEB_LOG,
            "delay": 0.01,
            "hold": 600,
        },
    }
    state = s.project.parent / "docker-state.json"
    state.write_text(json.dumps({"responses": responses}), encoding="utf-8")
    return [sys.executable, str(ROOT / "tests" / "fake_docker.py"), str(state)]


@shot("tutorial-docker", "the Docker pane: services, and the web service's logs", project=TUTORIAL)
def t_docker(s: Studio) -> wx.Image:
    d = s.frame.ext.get("docker")
    d.docker_command = _docker_state(s)
    try:
        if not d.pane_shown():
            s.run("docker.toggle_pane")
        st = d.current()
        wait(lambda: st is not None and st.state == "ready", "the Docker pane", 20)
        info = s.frame.panes.pane("docker")  # taller: room for the log
        info.MinSize(s.frame.FromDIP(wx.Size(700, 400)))
        s.frame.panes.mgr.Update()
        info.MinSize(wx.Size(-1, -1))
        s.run("docker.show_logs", {"service": "web"})
        wait(lambda: "web" in d.pane.logs, "the log tab", 10)
        settle(1.5)
        s.ready()
        return crop(s.grab(), s.pane_rect("docker"))
    finally:
        if d.pane_shown():
            s.run("docker.toggle_pane")
        settle(0.5)


@contextmanager
def _claude(s: Studio) -> Iterator[Any]:
    """A Claude Code target of the project with a connected fake client (tests/fake_claude.py,
    no real Claude Code, no model): the editor's side of the bridge is real."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from tests.fake_claude import FakeClaude

    from untitled3000.core.claude_target import make_target

    registry = s.frame.ext.get("claude_targets")
    registry.add(make_target(s.project, "t1"))
    current = registry.get("t1")
    assert current is not None and current.bridge is not None
    client = FakeClaude()
    client.connect(current.bridge.port, current.bridge.auth_token)
    client.initialize()
    service = s.frame.ext.get("claude_bridge")
    wait(service.connected_here, "the fake Claude Code to connect", 10)
    try:
        yield client
    finally:
        client.close()
        registry.remove("t1")
        settle(0.5)


@shot("tutorial-claude-menu", "right-click ▸ Claude: the prompt presets", "menus", project=TUTORIAL)
def t_claude_menu(s: Studio) -> wx.Image:
    from untitled3000.ui import editor_menu

    frame = s.frame
    _step_rename(s)
    view = s.open("books/views.py")
    line = _at(s, view, "    books = ", 8)
    s.ready()
    with _claude(s):
        p = view.PointFromPosition(view.PositionFromLine(line) + 12)
        pos = wx.Point(p.x, p.y + view.TextHeight(line) // 2)
        with menu_at(view, pos):
            img, menu = s.grab_with_menu(
                lambda: editor_menu.show(frame, view, pos), keys=("up", "right")
            )
        center = s.rect_of(frame.center)
        region = wx.Rect(center.x, center.y, 1, 1).Union(menu)
        return crop(img, region, frame.FromDIP(12))


@shot("tutorial-claude-diff", "a change proposed by Claude Code in a diff tab", project=TUTORIAL)
def t_claude_diff(s: Studio) -> wx.Image:
    _step_rename(s)
    path = s.path("books/views.py")
    s.open("books/views.py")
    service = s.frame.ext.get("claude_bridge")
    with _claude(s) as client:
        fut = client.call_async(
            "openDiff",
            {
                "old_file_path": str(path),
                "new_file_path": str(path),
                "new_file_contents": CLAUDE_VIEWS,
                "tab_name": "✻ [Claude Code] views.py (4f2a1c) ⧉",
            },
        )
        try:
            wait(lambda: service.active_diff() is not None, "the diff tab", 10)
            s.ready(0.8)
            return s.grab()
        finally:
            if service.active_diff() is not None:
                service.reject_active_diff()
            pump(fut.done, 5)


@shot(
    "tutorial-markdown",
    "README.md side by side with its Mermaid diagram",
    "webview",
    project=TUTORIAL,
)
def t_markdown(s: Studio) -> wx.Image:
    page = _readme(s)
    if page.md_shown != "preview":
        s.run("markdown.toggle_preview")
    try:
        _wait_preview(s, page)
        page.preview.scroll_to_fragment("how-a-request-flows")
        settle(0.8)
        s.ready()
        return crop(s.grab(), s.rect_of(s.frame.center))
    finally:
        s.run("markdown.toggle_preview")
        settle()


@shot("tutorial-light-theme", "the light theme", project=TUTORIAL, theme="light")
def t_light(s: Studio) -> wx.Image:
    view = s.open("books/models.py")
    _at(s, view, "class Book", 6)
    wait(lambda: bool(s.frame.outline.symbols), "the outline", 20)
    s.ready(1.0)
    return s.grab()


def _settings_tab(frame: Any) -> Callable[[], bool]:
    def shown() -> bool:
        v = frame.active_view()
        return (
            v is not None and v.buffer.path is not None and v.buffer.path.name == "settings.jsonc"
        )

    return shown


@shot("tutorial-settings", "a misspelt setting reported in the Problems pane", project=TUTORIAL)
def t_settings(s: Studio) -> wx.Image:
    frame = s.frame
    s.run("preferences.open_user_settings")
    wait(_settings_tab(frame), "the settings file")
    view = frame.active_view()
    assert view is not None
    line, _ = _find(view, '"editor": {')
    pos = view.GetLineEndPosition(line)
    view.SetSelection(pos, pos)
    view.AddText('\n    "font_sise": 13,')
    try:
        s.run("file.save")
        store = s.app.settings_problems.store
        wait(
            lambda: any("font_sise" in d.message for uri in store.uris() for d in store.get(uri)),
            "the settings problem",
            20,
        )
        s.run("view.show_problems")
        wait(lambda: bool(frame.problems.rows), "the Problems pane")
        s.caret(view, line + 1, 6)
        s.ready(1.0)
        center = s.rect_of(frame.center)
        problems = s.pane_rect("problems")
        top = center.y
        y = s.rect_of(view).y + view.PointFromPosition(view.PositionFromLine(line + 8)).y
        img = s.grab()
        top_part = crop(img, wx.Rect(0, top, problems.Right + 1, y - top))
        bottom = crop(img, wx.Rect(0, problems.y, problems.Right + 1, problems.height))
        out = wx.Image(top_part.GetWidth(), top_part.GetHeight() + bottom.GetHeight())
        out.Paste(top_part, 0, 0)
        out.Paste(bottom, 0, top_part.GetHeight())
        return out
    finally:
        while view.dirty and view.CanUndo():
            view.Undo()
        line_text = view.GetLine(line + 1)
        if "font_sise" in line_text:
            view.SetSelection(view.PositionFromLine(line + 1), view.PositionFromLine(line + 2))
            view.ReplaceSelection("")
        s.run("file.save")
        s.show_pane("problems", False)
        s.run("tab.close")
        settle()


# -- running ------------------------------------------------------------------------------------
def start_editor(project: Path) -> tuple[wx.App, Application, MainFrame]:
    from untitled3000.ui.app import Application, apply_native_appearance, configure_wx
    from untitled3000.ui.commands import register_builtin_commands
    from untitled3000.ui.main_frame import MainFrame

    wx_app = wx.App(False)
    wx_app.SetAppName("Untitled 3000")
    configure_wx()
    from untitled3000.core.paths import default_paths

    app = Application(default_paths())
    register_builtin_commands(app.registry)
    app.plugins.start()
    apply_native_appearance(wx_app, "light" if not app.theme.dark else "dark")
    frame = MainFrame(app)
    area = wx.Display(0).GetClientArea()  # the primary monitor
    frame.SetPosition(_add(area.GetTopLeft(), wx.Point(16, 16)))
    frame.SetClientSize(frame.FromDIP(wx.Size(*CLIENT_DIP)))
    frame.Show()
    frame.Raise()
    frame.workspace.load(project)
    wait(lambda: not frame.opener.pending, "the project to open", 15)
    return wx_app, app, frame


def prepare_tree(
    s: Studio,
    folders: tuple[str, ...] = ("shapes", "tests"),
    files: tuple[str, ...] = ("shapes/geometry.py", "tests/test_geometry.py"),
) -> None:
    """Expand ``folders`` of the file tree (in order: a sub-folder after its parent) and wait
    until ``files`` are listed."""

    def tree() -> Any:
        return s.frame.sidebar

    wait(
        lambda: tree() is not None and tree().find_item(s.path(folders[0])) is not None,
        "the file tree",
    )
    for rel in folders:
        wait(lambda rel=rel: tree().find_item(s.path(rel)) is not None, f"{rel} in the tree")
        item = tree().find_item(s.path(rel))
        tree().tree.Expand(item)
    for rel in files:
        wait(lambda rel=rel: tree().find_item(s.path(rel)) is not None, f"{rel} in the tree")


def run(names: list[str], *, theme: str = "dark", out: Path = IMAGES) -> int:
    chosen = [sh for sh in SHOTS if not names or sh.name in names]
    unknown = set(names) - {sh.name for sh in SHOTS}
    if unknown:
        print(f"unknown shots: {', '.join(sorted(unknown))} (see --list)")
        return 2
    # one editor per theme and sample project, each started with that project and theme
    # (the native controls follow the theme only from the start): the first group here,
    # the others in further runs of this tool
    groups: dict[tuple[str, str], list[Shot]] = {}
    for sh in chosen:
        groups.setdefault((sh.theme or theme, sh.project), []).append(sh)
    failed = 0
    for i, ((group_theme, project), shots) in enumerate(groups.items()):
        if i == 0 and group_theme == theme:
            failed |= run_shots(shots, theme=theme, out=out) != 0
            continue
        names = [sh.name for sh in shots]
        print(f"-- {project}, theme {group_theme}: a further run")
        argv = [sys.executable, __file__, "--theme", group_theme, "--out", str(out), *names]
        failed |= subprocess.run(argv, check=False).returncode != 0
    return 1 if failed else 0


def run_shots(chosen: list[Shot], *, theme: str, out: Path) -> int:
    from untitled3000 import platform

    home = work_folder()
    os.environ["U3K_HOME"] = str(home / "home")
    os.environ.update(git_env(home))
    git = shutil.which("git")
    tutorial = chosen[0].project == TUTORIAL
    django = False
    if tutorial:
        project, django = make_tutorial_project(home, git)
    else:
        project = make_project(home, git)
    SETTINGS["theme"] = f"untitled-{theme}"
    SETTINGS["ui"] = {"dark_mode": "on" if theme == "dark" else "off"}
    write_settings(home / "home" / "config")
    from untitled3000.ui.preview import webview_available

    wx_app, app, frame = start_editor(project)
    s = Studio(app, frame, project, has_git=git is not None)
    s.current, s.django = chosen[0].project, django
    have = {
        "git": git is not None,
        "webview": webview_available(),
        "menus": platform.IS_WINDOWS,
        "lsp": True,  # decided by the shot (the servers must answer)
        "django": django,  # the tutorial project's .venv
    }
    scale = frame.GetDPIScaleFactor()
    print(f"display scale {scale:.2f} ({round(96 * scale)} dpi); images in physical pixels")
    if abs(scale - 1.0) > 0.01:
        print("  note: the committed images are made at 100 % scaling")
    failed = 0
    try:
        if tutorial:
            prepare_tree(
                s, ("books", "config", "tests"), ("books/models.py", "tests/test_views.py")
            )
            view = s.open("books/models.py")
            s.caret(view, 0)
            print(f"tutorial project: Django {'installed' if django else 'missing'}")
        else:
            prepare_tree(s)
            view = _geometry(s)
        if s.has_git:
            wait(lambda: s.frame.git.started, "git", 15)
        s.lsp_ready = s.wait_lsp(view)
        print(f"language servers: {'running' if s.lsp_ready else 'not available'}")
        for sh in chosen:
            missing = [n for n in sh.needs if not have.get(n, True)]
            if missing:
                print(f"skip {sh.name}: needs {', '.join(missing)}")
                continue
            t0 = time.monotonic()
            try:
                img = sh.make(s)
            except Skip as e:
                print(f"skip {sh.name}: {e}")
                continue
            except Exception as e:
                failed += 1
                print(f"FAIL {sh.name}: {type(e).__name__}: {e}")
                continue
            if is_blank(img):
                failed += 1
                print(f"FAIL {sh.name}: the image is blank")
                continue
            out.mkdir(parents=True, exist_ok=True)
            size = save_png(img, out / f"{sh.name}.png")
            print(
                f"ok   {sh.name}.png  {img.GetWidth()}x{img.GetHeight()}  "
                f"{size // 1024} KB  ({time.monotonic() - t0:.1f} s)"
            )
    finally:
        for w in list(app.windows):
            if w:
                w.Close(force=True)
        settle(0.3)
        app.shutdown()
        wx_app.ExitMainLoop()
        remove_tree(home)  # WebView2 may still hold its profile: the next run removes it
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    p.add_argument("shots", nargs="*", help="shot names (default: all)")
    p.add_argument("--list", action="store_true", help="list the shots and exit")
    p.add_argument(
        "--theme", choices=("dark", "light"), default="dark", help="built-in theme (default dark)"
    )
    p.add_argument(
        "--out", type=Path, default=IMAGES, help="folder for the images (default: the docs)"
    )
    args = p.parse_args(argv)
    if args.list:
        for sh in SHOTS:
            needs = f"  [needs {', '.join(sh.needs)}]" if sh.needs else ""
            where = f"  ({sh.project}{', ' + sh.theme if sh.theme else ''})"
            print(f"{sh.name:24} {sh.what}{needs}{where}")
        return 0
    return run(args.shots, theme=args.theme, out=args.out)


if __name__ == "__main__":
    sys.exit(main())
