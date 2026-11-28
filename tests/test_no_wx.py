"""Architecture guard: core/ and services/ must import without wx."""

from __future__ import annotations

import subprocess
import sys

SCRIPT = r"""
import importlib, pkgutil, sys

class BlockWx:
    def find_spec(self, name, path=None, target=None):
        if name == "wx" or name.startswith("wx."):
            raise ImportError("wx is forbidden in core/services: " + name)
        return None

sys.meta_path.insert(0, BlockWx())
import untitled3000.core, untitled3000.services
for pkg in (untitled3000.core, untitled3000.services):
    for m in pkgutil.walk_packages(pkg.__path__, pkg.__name__ + "."):
        importlib.import_module(m.name)
print("ok")
"""


def test_core_and_services_do_not_import_wx() -> None:
    r = subprocess.run([sys.executable, "-c", SCRIPT], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "ok"
