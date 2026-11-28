"""Untitled 3000 - a fast, keyboard-driven code editor."""

from importlib.metadata import PackageNotFoundError, version

# One source of truth: `[project] version` in pyproject.toml, read from the installed package
# metadata (also present in the installers — the PyInstaller spec copies it).
try:
    __version__ = version("untitled3000")
except PackageNotFoundError:  # a source tree that was never installed
    __version__ = "0.0.0+unknown"
