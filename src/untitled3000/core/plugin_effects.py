"""Whether plugins may draw effects, shake a view and play sounds (no wx).

One user setting, ``editor.plugin_effects`` (default ``True``), switches all of them off. On
top of it the operating system's "reduce motion" preference (Windows: *Animation effects* off
in the accessibility settings) turns off what **moves** — drawn effects and shaking — and
leaves sounds alone. ``None`` for the preference means unknown (macOS and Linux today): the
setting alone decides.

The editor-side streams of Plugin API 1.7.0 (effect layer, shake, sounds) ask
:func:`policy`; nothing else reads the setting.
"""

from __future__ import annotations

from dataclasses import dataclass

SETTING = "editor.plugin_effects"


@dataclass(frozen=True, slots=True)
class EffectPolicy:
    """What plugins may do now."""

    effects: bool  # draw animated effects over a view
    shake: bool  # move a view for a moment
    sounds: bool  # play sounds


OFF = EffectPolicy(effects=False, shake=False, sounds=False)


def policy(enabled: object, reduce_motion: bool | None = None) -> EffectPolicy:
    """The policy for the setting's value ``enabled`` (anything but ``False`` counts as on,
    so a malformed value does not silently disable them) and the OS preference
    ``reduce_motion`` (True: the user asked for less motion, None: unknown)."""
    if enabled is False:
        return OFF
    motion = reduce_motion is not True
    return EffectPolicy(effects=motion, shake=motion, sounds=True)
