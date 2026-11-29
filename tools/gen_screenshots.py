"""Regenerate the documentation screenshots (``docs/user/images/*.png``).

Run **by hand** on Windows — it needs a desktop session (windows pop up for a minute or two;
leave the mouse and keyboard alone meanwhile)::

    uv run python tools/gen_screenshots.py              # every shot
    uv run python tools/gen_screenshots.py palette git-diff   # only these
    uv run python tools/gen_screenshots.py --list       # the shots and what they need
    uv run python tools/gen_screenshots.py --theme light --out shots/ editor-overview

What it does (docs/dev/screenshots.md):

* copies the sample project ``docs/sample/`` to a temporary folder and gives it a git
  history with a fixed author and fixed dates, then changes a few files (modified, staged,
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

TODO: a terminal shot once the editor has a terminal pane (xterm.js in a WebView2 — the
``CapturePreview`` path above covers it).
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
        if self.frame.panes.is_shown(name) != show:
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

    def grab_window(self, win: wx.TopLevelWindow) -> wx.Image:
        """A top-level window of its own (dialog, popup panel) incl. its frame."""
        return grab_hwnd(int(win.GetHandle()), win.GetSize(), client_only=False, fallback=win)

    def paste_window(self, img: wx.Image, win: wx.TopLevelWindow) -> wx.Rect:
        """Paste a popup window into a client-area capture where it is on screen."""
        rect = self.rect_of(win)
        img.Paste(self.grab_window(win), rect.x, rect.y)
        return rect

    def grab_with_menu(self, open_menu: Callable[[], None]) -> tuple[wx.Image, wx.Rect]:
        """Open a native popup menu (``open_menu`` returns when it closes) and capture the
        window with the menu on top. A timer does the work while the menu's modal loop
        runs, then closes the menu."""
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
            if platform.popup_menu_windows():
                wx.CallLater(400, capture)  # let the menu's fade-in finish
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
    needs: tuple[str, ...] = ()  # "git", "webview", "lsp", "menus"


SHOTS: list[Shot] = []


def shot(name: str, what: str, *needs: str) -> Callable[[Callable[[Studio], wx.Image]], Any]:
    def register(fn: Callable[[Studio], wx.Image]) -> Callable[[Studio], wx.Image]:
        SHOTS.append(Shot(name, what, fn, needs))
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


def prepare_tree(s: Studio) -> None:
    sb = s.frame.sidebar
    wait(lambda: sb is not None and sb.find_item(s.path("shapes")) is not None, "the file tree")
    assert sb is not None
    for rel in ("shapes", "tests"):
        item = sb.find_item(s.path(rel))
        assert item is not None
        sb.tree.Expand(item)
    wait(lambda: sb.find_item(s.path("shapes/geometry.py")) is not None, "shapes/ expanded")
    wait(lambda: sb.find_item(s.path("tests/test_geometry.py")) is not None, "tests/ expanded")


def run(names: list[str], *, theme: str = "dark", out: Path = IMAGES) -> int:
    chosen = [sh for sh in SHOTS if not names or sh.name in names]
    unknown = set(names) - {sh.name for sh in SHOTS}
    if unknown:
        print(f"unknown shots: {', '.join(sorted(unknown))} (see --list)")
        return 2
    from untitled3000 import platform

    home = Path(tempfile.mkdtemp(prefix="u3k-shots-"))
    os.environ["U3K_HOME"] = str(home / "home")
    os.environ.update(git_env(home))
    git = shutil.which("git")
    project = make_project(home, git)
    SETTINGS["theme"] = f"untitled-{theme}"
    SETTINGS["ui"] = {"dark_mode": "on" if theme == "dark" else "off"}
    write_settings(home / "home" / "config")
    from untitled3000.ui.preview import webview_available

    wx_app, app, frame = start_editor(project)
    s = Studio(app, frame, project, has_git=git is not None)
    have = {
        "git": git is not None,
        "webview": webview_available(),
        "menus": platform.IS_WINDOWS,
        "lsp": True,  # decided by the shot (the servers must answer)
    }
    scale = frame.GetDPIScaleFactor()
    print(f"display scale {scale:.2f} ({round(96 * scale)} dpi); images in physical pixels")
    if abs(scale - 1.0) > 0.01:
        print("  note: the committed images are made at 100 % scaling")
    failed = 0
    try:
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
        shutil.rmtree(home, ignore_errors=True)  # WebView2 may still hold its profile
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
            print(f"{sh.name:24} {sh.what}{needs}")
        return 0
    return run(args.shots, theme=args.theme, out=args.out)


if __name__ == "__main__":
    sys.exit(main())
