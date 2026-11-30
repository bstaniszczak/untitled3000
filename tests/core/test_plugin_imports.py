from __future__ import annotations

from pathlib import Path

from untitled3000.core.plugin_imports import is_allowed, scan_plugin, scan_source

F = Path("x.py")


def mods(source: str) -> list[str]:
    return [f.module for f in scan_source(source, F)]


def test_allowed_imports() -> None:
    src = """
import os, json
import xml.etree.ElementTree as ET
from pathlib import Path
from untitled3000 import api
from untitled3000.api import Region
import untitled3000.api
import untitled3000
from . import helpers
from .sub import thing
"""
    assert mods(src) == []


def test_forbidden_imports() -> None:
    src = """
import wx
from untitled3000.core import commands
from untitled3000 import ui, api
import untitled3000.ui.main_frame
import requests
def f():
    import numpy  # nested imports count too
"""
    assert mods(src) == [
        "wx",
        "untitled3000.core",
        "untitled3000.ui",
        "untitled3000.ui.main_frame",
        "requests",
        "numpy",
    ]


def test_own_and_syntax_errors() -> None:
    assert is_allowed("helpers", own=["helpers"])
    assert not is_allowed("helpers")
    assert mods("def (:") == ["<syntax error>"]


def test_scan_plugin_skips_caches(tmp_path: Path) -> None:
    (tmp_path / "main.py").write_text("import wx\n", encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "x.py").write_text("import wx\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "hook.py").write_text("import wx\n", encoding="utf-8")
    found = scan_plugin(tmp_path)
    assert [(f.file.name, f.line, f.module) for f in found] == [("main.py", 1, "wx")]
    assert str(found[0]) == "main.py:1: imports 'wx'"


def test_scan_plugin_skips_backend_packages(tmp_path: Path) -> None:
    """A backend (plugin.json "backends") runs in its own process: it may import anything."""
    (tmp_path / "main.py").write_text("import json\n", encoding="utf-8")
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "server.py").write_text("import psycopg\n", encoding="utf-8")
    (tmp_path / "solo_backend.py").write_text("import django\n", encoding="utf-8")
    (tmp_path / "helpers.py").write_text("import wx\n", encoding="utf-8")
    found = scan_plugin(tmp_path, skip=["backend", "solo_backend"])
    assert [(f.file.name, f.module) for f in found] == [("helpers.py", "wx")]
    assert len(scan_plugin(tmp_path)) == 3
