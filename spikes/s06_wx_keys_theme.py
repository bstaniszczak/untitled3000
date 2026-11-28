"""Spike s06: keyboard routing (CHAR_HOOK vs menu accelerators vs STC), AltGr,
dark mode, AUI tab art theming, STC CmdKeyClear.

Run:  uv run python spikes/s06_wx_keys_theme.py
(spawns itself with --dark / --baseline subprocesses for the dark-mode check).
Exits on its own in ~10-15 s.
"""
import ctypes
import subprocess
import sys

import wx
import wx.aui
import wx.stc as stc


sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")


def p(*a):
    print(*a, flush=True)


# --------------------------------------------------------------------------- #
# Dark mode subprocess
# --------------------------------------------------------------------------- #
def appearance_report(tag):
    out = {}
    try:
        ap = wx.SystemSettings.GetAppearance()
        for m in ("GetName", "IsDark", "IsUsingDarkBackground", "IsSystemDark"):
            out[m] = getattr(ap, m)() if hasattr(ap, m) else "N/A"
    except Exception as e:  # noqa: BLE001
        out["error"] = repr(e)
    win_bg = wx.SystemSettings.GetColour(wx.SYS_COLOUR_WINDOW).GetAsString(wx.C2S_HTML_SYNTAX)
    out["SYS_COLOUR_WINDOW"] = win_bg
    p(f"  [{tag}] {out}")


def dark_main(mode):
    class A(wx.App):
        def OnInit(self):
            p(f"  hasattr(wx.App,'MSWEnableDarkMode') = {hasattr(wx.App, 'MSWEnableDarkMode')}")
            p(f"  hasattr(wx.App,'SetAppearance') = {hasattr(wx.App, 'SetAppearance')}")
            if hasattr(wx.App, "Appearance"):
                p(f"  wx.App.Appearance members: {[n for n in dir(wx.App.Appearance) if not n.startswith('_')]}")
            appearance_report("before")
            try:
                if mode == "auto":
                    p(f"  MSWEnableDarkMode() -> {self.MSWEnableDarkMode()!r}")
                elif mode == "always":
                    p(f"  MSWEnableDarkMode(DarkMode_Always) -> "
                      f"{self.MSWEnableDarkMode(wx.App.DarkMode_Always)!r}")
                elif mode == "appearance":
                    p(f"  SetAppearance(Appearance.Dark) -> {self.SetAppearance(wx.App.Appearance.Dark)!r}")
            except Exception as e:  # noqa: BLE001
                p(f"  {mode} raised {e!r}")
            if mode:
                appearance_report(f"after {mode}")
            f = wx.Frame(None, title="dark?")
            f.Show()
            appearance_report("after frame shown")
            wx.CallLater(300, f.Close)
            return True

    A(False).MainLoop()


# --------------------------------------------------------------------------- #
# Keyboard test
# --------------------------------------------------------------------------- #
MODNAMES = [(wx.MOD_CONTROL, "Ctrl"), (wx.MOD_SHIFT, "Shift"), (wx.MOD_ALT, "Alt"),
            (wx.MOD_META, "Meta")]
MODKEYS = {wx.WXK_CONTROL, wx.WXK_SHIFT, wx.WXK_ALT, wx.WXK_WINDOWS_LEFT, wx.WXK_WINDOWS_RIGHT,
           wx.WXK_RAW_CONTROL}


def modstr(m):
    s = "+".join(n for bit, n in MODNAMES if m & bit)
    return f"{m}({s})" if s else "0"


_WXK = {}
for _n in sorted(dir(wx)):
    if _n.startswith("WXK_") and isinstance(getattr(wx, _n), int):
        _WXK.setdefault(getattr(wx, _n), _n)


def keyname(kc):
    if (kc >= 127 or kc in (8, 9, 13, 27)) and kc in _WXK:
        return _WXK[kc]
    if 32 < kc < 127:
        return repr(chr(kc))
    return str(kc)


def ukstr(u):
    if u == wx.WXK_NONE:
        return "WXK_NONE"
    return f"{u}({chr(u)!r})" if u >= 32 else str(u)


C, S, A = wx.MOD_CONTROL, wx.MOD_SHIFT, wx.MOD_ALT
INIT_TEXT = "line one\nline two\n"

# (label, keycode, modifiers, hook_policy, via)   via: 'sim' = UIActionSimulator,
# 'altgr' = ctypes keybd_event RAlt(extended)+key
STEPS = [
    ("Ctrl+S", ord("S"), C, "block", "sim"),
    ("Ctrl+D", ord("D"), C, "block", "sim"),
    ("Ctrl+Shift+P", ord("P"), C | S, "block", "sim"),
    ("Ctrl+K", ord("K"), C, "block", "sim"),
    ("Ctrl+/", ord("/"), C, "block", "sim"),
    ("Ctrl+Shift+/", ord("/"), C | S, "block", "sim"),
    ("F5", wx.WXK_F5, 0, "block", "sim"),
    ("Escape", wx.WXK_ESCAPE, 0, "block", "sim"),
    ("Ctrl+PageDown", wx.WXK_PAGEDOWN, C, "block", "sim"),
    ("Ctrl+=", ord("="), C, "block", "sim"),
    ("Ctrl+Minus", ord("-"), C, "block", "sim"),
    ("Ctrl+Alt+A", ord("A"), C | A, "block", "sim"),
    ("RAlt(AltGr)+A", ord("A"), 0, "block", "altgr"),
    ("Ctrl+Alt+A [skip]", ord("A"), C | A, "skip", "sim"),
    ("RAlt(AltGr)+A [skip]", ord("A"), 0, "skip", "altgr"),
    ("Alt+F3", wx.WXK_F3, A, "block", "sim"),
    ("Escape#2", wx.WXK_ESCAPE, 0, "block", "sim"),
    # skip policy
    ("Ctrl+S [skip]", ord("S"), C, "skip", "sim"),
    ("Ctrl+D [skip]", ord("D"), C, "skip", "sim"),
    ("Ctrl+Shift+P [skip]", ord("P"), C | S, "skip", "sim"),
    ("Ctrl+K [skip]", ord("K"), C, "skip", "sim"),
    # CmdKeyClear(Ctrl+D) then Ctrl+D with skip
    ("CLEAR", 0, 0, "skip", "clear"),
    ("Ctrl+D [skip, after CmdKeyClear]", ord("D"), C, "skip", "sim"),
]


class KeyFrame(wx.Frame):
    def __init__(self):
        super().__init__(None, title="s06 keys", size=(700, 450))
        mb = wx.MenuBar()
        fm = wx.Menu()
        self.mi_save = fm.Append(wx.ID_SAVE, "Save\tCtrl+S")
        mb.Append(fm, "&File")
        self.SetMenuBar(mb)
        self.Bind(wx.EVT_MENU, self.on_save, id=wx.ID_SAVE)

        split = wx.SplitterWindow(self)
        self.ed = stc.StyledTextCtrl(split)
        self.ed.SetText(INIT_TEXT)
        self.ed.GotoPos(0)
        self.nb = wx.aui.AuiNotebook(split)
        split.SplitHorizontally(self.ed, self.nb, 250)

        self.Bind(wx.EVT_CHAR_HOOK, self.on_hook)
        self.ed.Bind(wx.EVT_KEY_DOWN, self.on_stc_key)
        self.ed.Bind(wx.EVT_CHAR, self.on_stc_char)

        self.policy = "block"
        self.cur = None
        self.events = {}  # label -> list of (src, info)
        self.results = []
        self.sim = wx.UIActionSimulator()
        self.idx = 0
        self.focus_ok = None

    # ---- handlers
    def log(self, src, info):
        if self.cur is not None:
            self.events.setdefault(self.cur, []).append((src, info))

    def on_save(self, evt):
        self.log("MENU", "Save")

    def on_hook(self, evt):
        kc = evt.GetKeyCode()
        info = dict(kc=kc, uk=evt.GetUnicodeKey(), mods=evt.GetModifiers(),
                    raw=evt.GetRawKeyCode(), flags=evt.GetRawKeyFlags(),
                    ctrl=evt.ControlDown(), alt=evt.AltDown(), shift=evt.ShiftDown(),
                    ks=self.keystate())
        self.log("HOOK", info)
        if self.policy == "skip":
            evt.Skip()

    @staticmethod
    def keystate():
        gks = ctypes.windll.user32.GetKeyState
        names = {0xA2: "LCtrl", 0xA3: "RCtrl", 0xA4: "LAlt", 0xA5: "RAlt"}
        return "+".join(n for vk, n in names.items() if gks(vk) & 0x8000) or "-"

    def on_stc_key(self, evt):
        if evt.GetKeyCode() not in MODKEYS:
            self.log("STC_KEYDOWN", evt.GetKeyCode())
        evt.Skip()

    def on_stc_char(self, evt):
        self.log("STC_CHAR", evt.GetUnicodeKey())
        evt.Skip()

    # ---- focus
    def force_focus(self):
        u32 = ctypes.windll.user32
        hwnd = self.GetHandle()
        fg = u32.GetForegroundWindow()
        if fg != hwnd:
            fg_tid = u32.GetWindowThreadProcessId(fg, None)
            my_tid = ctypes.windll.kernel32.GetCurrentThreadId()
            u32.AttachThreadInput(my_tid, fg_tid, True)
            u32.SetForegroundWindow(hwnd)
            u32.BringWindowToTop(hwnd)
            u32.AttachThreadInput(my_tid, fg_tid, False)
        self.Raise()
        self.ed.SetFocus()
        return u32.GetForegroundWindow() == hwnd and wx.Window.FindFocus() is self.ed

    # ---- sequencing
    def start(self):
        self.focus_ok = self.force_focus()
        p(f"  foreground+focus on STC before sim: {self.focus_ok}")
        p(f"  keyboard layout HKL: {ctypes.windll.user32.GetKeyboardLayout(0) & 0xFFFFFFFF:#010x}")
        wx.CallLater(300, self.step)

    def step(self):
        if self.idx >= len(STEPS):
            self.cur = None
            wx.CallLater(100, self.finish)
            return
        label, kc, mods, policy, via = STEPS[self.idx]
        self.idx += 1
        self.policy = policy
        if not self.force_focus():
            p(f"  WARNING: focus lost before {label}")
        before = self.ed.GetText()
        self.cur = label
        if via == "clear":
            has = hasattr(self.ed, "CmdKeyClear")
            p(f"  hasattr(STC,'CmdKeyClear')={has}")
            self.ed.CmdKeyClear(ord("D"), stc.STC_SCMOD_CTRL)
            self.results.append((label, before, before))
            wx.CallLater(100, self.step)
            return
        if via == "sim":
            self.sim.Char(kc, mods)
        else:  # AltGr emulation: RMenu with extended flag (layouts with AltGr inject LCtrl)
            u32 = ctypes.windll.user32
            KEYUP, EXT = 0x2, 0x1
            u32.keybd_event(0xA5, 0x38, EXT, 0)
            u32.keybd_event(kc, 0, 0, 0)
            u32.keybd_event(kc, 0, KEYUP, 0)
            u32.keybd_event(0xA5, 0x38, EXT | KEYUP, 0)

        def after():
            self.results.append((label, before, self.ed.GetText()))
            self.cur = None
            self.ed.SetText(INIT_TEXT)
            self.ed.GotoPos(0)
            self.step()

        wx.CallLater(250, after)

    def finish(self):
        p("\n=== Q1/Q2 keyboard table (CHAR_HOOK non-modifier events; order of sources) ===")
        p(f"{'combo':34} {'keycode':16} {'unicode':14} {'mods':16} raw  menu  stc  text_changed  order")
        for label, before, after in self.results:
            evs = self.events.get(label, [])
            hooks = [i for s, i in evs if s == "HOOK" and i["kc"] not in MODKEYS]
            menu = any(s == "MENU" for s, _ in evs)
            stc_got = any(s.startswith("STC") for s, _ in evs)
            order = ">".join(dict.fromkeys(s for s, i in evs if not (s == "HOOK" and i["kc"] in MODKEYS)))
            if hooks:
                h = hooks[0]
                p(f"{label:34} {keyname(h['kc']):16} {ukstr(h['uk']):14} {modstr(h['mods']):16} "
                  f"{h['raw']:<4} {str(menu):5} {str(stc_got):5} {str(before != after):13} {order}")
            else:
                p(f"{label:34} {'(no hook event)':16} {'':14} {'':16} {'':4} {str(menu):5} "
                  f"{str(stc_got):5} {str(before != after):13} {order}")
            if before != after:
                p(f"    text after: {after!r}")
            if hooks and hooks[0]["mods"] & wx.MOD_ALT:
                p(f"    GetKeyState in hook: {hooks[0]['ks']}  rawflags={hooks[0]['flags']:#x}")
            chars = [i for s, i in evs if s == "STC_CHAR"]
            if chars:
                p(f"    STC_CHAR unicode: {[ukstr(c) for c in chars]}")
            mods_seen = [keyname(i["kc"]) for s, i in evs if s == "HOOK" and i["kc"] in MODKEYS]
            if mods_seen and label.startswith(("Ctrl+Alt", "RAlt")):
                p(f"    modifier-key hook events: {mods_seen}")
        self.aui_test()
        wx.CallLater(200, self.Close)

    # ---- Q4
    def aui_test(self):
        p("\n=== Q4 AUI tab art ===")
        arts = [n for n in dir(wx.aui) if "TabArt" in n]
        p(f"  wx.aui *TabArt*: {arts}")
        for n in arts:
            cls = getattr(wx.aui, n)
            meths = [m for m in dir(cls) if "Colour" in m or "Font" in m]
            p(f"  {n}: {meths}")
        for i in range(3):
            self.nb.AddPage(wx.Panel(self.nb), f"tab{i}.py")
        for n in ("AuiDefaultTabArt", "AuiGenericTabArt", "AuiSimpleTabArt", "AuiFlatTabArt"):
            cls = getattr(wx.aui, n, None)
            if cls is None:
                p(f"  {n}: does not exist")
                continue
            try:
                art = cls()
                done = []
                for m, c in (("SetColour", "#2d2d2d"), ("SetActiveColour", "#1e1e1e")):
                    if hasattr(art, m):
                        getattr(art, m)(wx.Colour(c))
                        done.append(m)
                self.nb.SetArtProvider(art)
                self.nb.Refresh()
                self.nb.Update()
                p(f"  {n}: instantiated, called {done}, SetArtProvider OK")
            except Exception as e:  # noqa: BLE001
                p(f"  {n}: EXCEPTION {e!r}")


def keys_main():
    app = wx.App(False)
    p("=== Q2 wx.KeyEvent AltGr-ish API ===")
    p(f"  dir(wx.KeyEvent) matching alt/gr: {[m for m in dir(wx.KeyEvent) if 'alt' in m.lower() or 'gr' in m.lower()]}")
    p(f"  wx MOD_* constants: {[n for n in dir(wx) if n.startswith('MOD_')]}")
    p(f"  MOD_CONTROL={wx.MOD_CONTROL} MOD_CMD={wx.MOD_CMD} MOD_RAW_CONTROL={wx.MOD_RAW_CONTROL} "
      f"MOD_ALTGR={getattr(wx, 'MOD_ALTGR', 'N/A')}")
    p(f"  STC: CmdKeyClear={hasattr(stc.StyledTextCtrl, 'CmdKeyClear')} "
      f"CmdKeyClearAll={hasattr(stc.StyledTextCtrl, 'CmdKeyClearAll')} "
      f"CmdKeyAssign={hasattr(stc.StyledTextCtrl, 'CmdKeyAssign')}")
    f = KeyFrame()
    f.Show()
    wx.CallLater(500, f.start)
    wx.CallLater(14000, lambda: (p("TIMEOUT"), app.ExitMainLoop()))
    app.MainLoop()


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--dark":
        dark_main("" if sys.argv[2] == "none" else sys.argv[2])
    else:
        for mode in ("none", "auto", "always", "appearance"):
            p(f"=== Q3 dark mode subprocess: {mode} ===")
            subprocess.run([sys.executable, __file__, "--dark", mode], timeout=20)
        keys_main()
