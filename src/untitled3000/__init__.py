"""Untitled 3000 - a fast, keyboard-driven code editor."""

from __future__ import annotations

import os
import sys


def _installed_version() -> str:
    """``[project] version`` from pyproject.toml, read from the installed package metadata
    (also present in the installers — the PyInstaller spec copies it).

    The first ``untitled3000-*.dist-info`` on ``sys.path`` is read directly, in path order like
    ``importlib.metadata`` does: importing that module pulls in zipfile, email & co. and it
    scans every distribution, ~40 ms before the window is shown (review W-30). It is still
    the fallback for anything unusual (zip entries, no ``Version`` line).
    """
    for entry in sys.path:
        try:
            names = os.listdir(entry or ".")
        except OSError:
            continue
        for name in sorted(names):
            if name.startswith("untitled3000-") and name.endswith(".dist-info"):
                try:
                    with open(os.path.join(entry, name, "METADATA"), encoding="utf-8") as f:
                        for line in f:
                            if not line.strip():
                                break  # end of the headers
                            if line.startswith("Version:"):
                                return line.partition(":")[2].strip()
                except OSError:
                    pass
                return _metadata_version()
    return _metadata_version()


def _metadata_version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("untitled3000")
    except PackageNotFoundError:  # a source tree that was never installed
        return "0.0.0+unknown"


__version__ = _installed_version()
