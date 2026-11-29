"""Settings problems in the GUI: Problems pane rows, squiggles, the status-bar notice."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.ui.conftest import pump, wait_project
from untitled3000.core.textpos import Pos
from untitled3000.ui.editor import decorations

MARCIN = """{ "theme": "light",
  "lsp": {"enabled": true},
  "editor": { "rulers": [80, 100],
              "markdown": {"preview": {"layout": "side_by_side"}},
              "claude": { "ask_template": "About {target}: ", "focus_terminal": false } } }
"""


def check(u3k: Any, notify: str | None = "all") -> Any:
    sp = u3k.app.settings_problems
    sp.schedule(notify=notify, delay=0.01)
    assert pump(lambda: sp._timer is None and not sp.running, timeout=5)
    return sp


def write_user(u3k: Any, text: str) -> Path:
    path = u3k.app.paths.user_settings
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))  # LF: offsets in the tests match the text
    u3k.app.load_settings()
    return path


def has_indicator(view: Any, offset: int, severity: int) -> bool:
    return bool(view.IndicatorAllOnFor(offset) & (1 << decorations.INDICATORS[severity]))


def test_misplaced_keys_show_in_the_problems_pane_with_a_notice(u3k: Any) -> None:
    path = write_user(u3k, MARCIN)
    assert u3k.app.settings.get("editor.rulers") == [80, 100]  # valid keys still apply
    sp = check(u3k)
    problems = sp.last[path]
    assert [p.key for p in problems] == ["editor.markdown", "editor.claude"]
    assert u3k.status.GetStatusText(0) == "settings: 2 problems — click to see"
    u3k.problems.ensure_built()
    assert pump(lambda: len(u3k.problems.rows) == 2)
    assert {r.source for r in u3k.problems.rows} == {"settings"}
    assert u3k.problems.rows[0].line == 3
    # the notice's click shows the Problems pane
    sp.show(u3k)
    assert u3k.panes.is_shown("problems")


def test_squiggles_in_the_open_settings_file_follow_edits(u3k: Any) -> None:
    path = write_user(u3k, MARCIN)
    check(u3k)
    u3k.open_file(path)
    assert pump(lambda: u3k.find_view(path) is not None)
    view = u3k.find_view(path)
    key = MARCIN.index('"markdown"')
    assert pump(lambda: view.GetLength() > 0)
    assert pump(lambda: has_indicator(view, key + 2, decorations.WARNING))
    assert not has_indicator(view, MARCIN.index('"rulers"') + 2, decorations.WARNING)
    msgs = [d.message for d in u3k.lsp.diagnostics_at(view, Pos(3, 16))]
    assert msgs and msgs[0].startswith("`editor.markdown` is not a setting")
    # typing above moves the squiggle with its key
    view.GotoPos(0)
    view.AddText("// mine\n")
    new_key = key + len("// mine\n")
    assert pump(lambda: has_indicator(view, new_key + 2, decorations.WARNING))
    # fix the file and save: the problems go, the valid keys were applied all along
    view.SetText(
        '{ "theme": "dark", "editor": { "rulers": [80] }, '
        '"markdown": {"preview": {"layout": "side_by_side"}} }\n'
    )
    assert u3k.save_view(view, sync=True)
    sp = u3k.app.settings_problems
    assert pump(lambda: not sp.running and sp.last.get(path) == [], timeout=5)
    assert pump(lambda: not has_indicator(view, 4, decorations.WARNING))
    assert u3k.app.settings.get("markdown.preview.layout") == "side_by_side"
    assert u3k.problems.stores()[-1] is sp.store


def test_a_missing_theme_falls_back_and_is_reported(u3k: Any) -> None:
    path = write_user(u3k, '{"theme": "solarized"}')
    assert u3k.app.theme.name == "Untitled Dark"
    sp = check(u3k)
    (p,) = sp.last[path]
    assert p.code == "theme"
    assert p.message.startswith("theme `solarized` not found. Available: ")
    assert "untitled-dark" in p.message
    write_user(u3k, '{"theme": "dark"}')
    assert u3k.app.theme.name == "Untitled Dark"
    assert check(u3k).last[path] == []


def test_no_notice_without_problems_and_project_files_are_checked(u3k: Any, tmp_path: Path) -> None:
    write_user(u3k, '{"editor": {"rulers": [100]}}')
    u3k.set_status_message("")
    sp = check(u3k)
    assert sp.count == 0
    assert u3k.status.GetStatusText(0) == ""
    root = tmp_path / "proj"
    (root / ".untitled").mkdir(parents=True)
    project = root / ".untitled" / "project.json"
    project.write_text('{"settings": {"editor": {"tab_sise": 2}}}', encoding="utf-8")
    u3k.open_folder(root)
    wait_project(u3k)
    assert pump(lambda: sp.last.get(project) is not None and not sp.running, timeout=5)
    (p,) = sp.last[project]
    assert p.code == "misspelled"
    assert pump(lambda: u3k.status.GetStatusText(0) == "settings: 1 problem — click to see")
    # the same problem is not announced again on the next project switch
    u3k.set_status_message("")
    check(u3k, notify="new")
    assert u3k.status.GetStatusText(0) == ""


def test_the_light_theme_and_its_aliases(u3k: Any) -> None:
    from untitled3000.ui.app import native_appearance
    from untitled3000.ui.editor.styling import colour

    path = write_user(u3k, '{"theme": "light"}')
    theme = u3k.app.theme
    assert theme.name == "Untitled Light" and not theme.dark
    assert native_appearance("auto", theme.dark) == "light"  # native widgets follow it
    want = colour(theme.color("chrome_background"))
    assert pump(lambda: u3k.GetBackgroundColour() == want)  # the window follows at once
    assert check(u3k).last[path] == []
    write_user(u3k, '{"theme": "untitled-light"}')
    assert u3k.app.theme.name == "Untitled Light"
    write_user(u3k, '{"theme": "Dark"}')
    assert u3k.app.theme.name == "Untitled Dark"


def test_a_polite_notice_waits_for_a_fresh_message(u3k: Any) -> None:
    """The settings notice is polite: it doesn't hide a message shown just before (e.g.
    "project.json was not changed — fix its syntax error first"), it comes after it."""
    from untitled3000.ui.main_frame import SB_MESSAGE

    clicked: list[bool] = []
    u3k.set_status_message("fix its syntax error first", timeout=10)
    u3k.set_status_action(
        "settings: 1 problem — click to see", lambda: clicked.append(True), polite=True
    )
    assert u3k.status.GetStatusText(SB_MESSAGE) == "fix its syntax error first"
    assert pump(lambda: u3k.status.GetStatusText(SB_MESSAGE).startswith("settings:"), timeout=8)
    # still clickable once shown
    assert u3k._status_action is not None and u3k._status_action[0].startswith("settings:")
    # without a fresh message it shows at once
    u3k.set_status_message("")
    u3k._status_set_at = 0.0
    u3k.set_status_action("plain", lambda: None, polite=True)
    assert u3k.status.GetStatusText(SB_MESSAGE) == "plain"
