"""Built-in plugins follow the plugin rules: valid manifest, only stdlib + untitled3000.api."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from untitled3000 import __version__
from untitled3000.core.plugin_imports import scan_plugin
from untitled3000.core.plugin_manifest import validate_plugin_dir

BUILTIN = Path(__file__).resolve().parents[2] / "src" / "untitled3000" / "plugins"
PLUGINS = sorted(p for p in BUILTIN.iterdir() if (p / "plugin.json").is_file())


def test_there_is_a_builtin_plugin() -> None:
    assert [p.name for p in PLUGINS], "no built-in plugins found"


@pytest.mark.parametrize("plugin", PLUGINS, ids=lambda p: p.name)
def test_builtin_imports_only_stdlib_and_api(plugin: Path) -> None:
    found = scan_plugin(plugin)
    assert found == [], "built-in plugins may import only the stdlib + untitled3000.api: " + (
        ", ".join(str(f) for f in found)
    )


@pytest.mark.parametrize("plugin", PLUGINS, ids=lambda p: p.name)
def test_builtin_manifest_is_valid(plugin: Path) -> None:
    m = validate_plugin_dir(plugin, editor_version=__version__, expected_name=plugin.name)
    assert m.warnings == ()
    for c in m.commands:
        assert c.id.startswith(f"{m.name}."), f"{c.id}: built-in ids use the plugin's name"
        assert c.title and c.description, f"{c.id}: title + description (docs)"
    for s in m.settings:
        assert s.description, f"{m.name}.{s.key}: add a description"


def test_api_and_builtins_import_without_wx() -> None:
    script = r"""
import importlib, pkgutil, sys

class BlockWx:
    def find_spec(self, name, path=None, target=None):
        if name == "wx" or name.startswith("wx."):
            raise ImportError("wx is forbidden here: " + name)
        return None

sys.meta_path.insert(0, BlockWx())
import untitled3000.api, untitled3000.plugins
for m in pkgutil.walk_packages(untitled3000.plugins.__path__, "untitled3000.plugins."):
    importlib.import_module(m.name)
print("ok")
"""
    r = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "ok"
