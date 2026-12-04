"""ui/plugins/effects_policy: the setting and the OS preference together (no windows)."""

from __future__ import annotations

import pytest

from untitled3000 import platform
from untitled3000.core.plugin_effects import OFF, EffectPolicy
from untitled3000.ui.plugins import effects_policy


class FakeSettings:
    def __init__(self, value: object) -> None:
        self.value = value

    def get(self, key: str, default: object = None) -> object:
        assert key == "editor.plugin_effects"
        return self.value


def test_current_combines_the_setting_and_the_os_preference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform, "prefers_reduced_motion", lambda: None)
    assert effects_policy.current(FakeSettings(True)) == EffectPolicy(True, True, True)
    assert effects_policy.current(FakeSettings(False)) == OFF
    monkeypatch.setattr(platform, "prefers_reduced_motion", lambda: True)
    assert effects_policy.current(FakeSettings(True)) == EffectPolicy(False, False, True)
