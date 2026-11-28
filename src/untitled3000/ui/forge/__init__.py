"""Code review UI: GitHub pull requests / GitLab merge requests on top of
``services/forge`` — the app-level :class:`~.hub.ForgeHub`, the per-window
:class:`~.bridge.ForgeBridge` (status bar, review threads in the editor, operations), the
Code Review pane and its dialogs. See ``docs/dev/forge.md`` ("UI side")."""

from __future__ import annotations

import importlib
from typing import Any


class LazyModule:
    """A module imported on its first attribute access: the forge UI is created with every
    window, but its helpers are only needed once code review is used (startup budget).
    Attribute reads always go to the real module, so tests can monkeypatch it."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __getattr__(self, attr: str) -> Any:
        return getattr(importlib.import_module(self._name), attr)
