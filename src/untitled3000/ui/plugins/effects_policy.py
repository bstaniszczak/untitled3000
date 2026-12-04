"""What plugins may do to the editor's look and sound right now (Plugin API 1.7.0): the setting
``editor.plugin_effects`` plus the OS's "reduce motion" preference, decided by
``core/plugin_effects.py``. The effect layer, view shake and sounds ask :func:`current`
(cheap: one setting read; the OS query is a single system call on Windows, nothing elsewhere).
"""

from __future__ import annotations

from typing import Any

from untitled3000 import platform
from untitled3000.core.plugin_effects import SETTING, EffectPolicy, policy


def current(settings: Any) -> EffectPolicy:
    """The policy for the app's ``settings`` now."""
    return policy(settings.get(SETTING, True), platform.prefers_reduced_motion())
