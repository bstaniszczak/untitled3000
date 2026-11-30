"""Help: Tutorial and Help: Create Tutorial Project… (ui/tutorial.py): the sample project is
copied into the picked folder, opened as the project, with the tutorial beside it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.ui.conftest import pump
from untitled3000.core.paths import normalize_path

pytestmark = pytest.mark.webkit_teardown_crash  # the tutorial opens in a web view


def docs_page(frame: Any) -> Any:
    from untitled3000.ui.docs_viewer import DocsPage

    nb = frame.notebook
    pages = [nb.GetPage(i) for i in range(nb.GetPageCount())]
    return next((p for p in pages if isinstance(p, DocsPage)), None)


def test_help_tutorial_shows_the_tutorial(u3k: Any) -> None:
    assert u3k.run_command("help.tutorial")
    page = docs_page(u3k)
    assert page is not None and page.current is not None
    assert page.current[0].name == "tutorial.md"


def test_create_tutorial_project_opens_it(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.ui import tutorial

    monkeypatch.setattr(tutorial, "pick_parent", lambda window: tmp_path)
    assert u3k.run_command("help.create_tutorial_project")
    root = normalize_path(tmp_path / "bookshelf")
    assert pump(lambda: u3k.project_root == root, timeout=30)
    assert (root / "books" / "views.py").is_file()
    page = docs_page(u3k)
    assert page is not None and page.current is not None
    assert page.current[0].name == "tutorial.md"


def test_cancelling_the_folder_dialog_creates_nothing(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.ui import tutorial

    monkeypatch.setattr(tutorial, "pick_parent", lambda window: None)
    before = u3k.project_root
    assert u3k.run_command("help.create_tutorial_project")
    pump(lambda: False, timeout=0.2)
    assert u3k.project_root == before
    assert not (tmp_path / "bookshelf").exists()
