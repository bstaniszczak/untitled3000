"""core/plugin_effects: the decision behind ``editor.plugin_effects`` (no wx)."""

from __future__ import annotations

from untitled3000.core import jsonc
from untitled3000.core.paths import package_data_dir
from untitled3000.core.plugin_effects import OFF, SETTING, EffectPolicy, policy
from untitled3000.core.settings import Settings, parse_settings_object


def test_on_by_default_and_unknown_motion_preference() -> None:
    assert policy(True) == EffectPolicy(effects=True, shake=True, sounds=True)
    assert policy(True, None) == policy(True, False)


def test_the_setting_switches_everything_off() -> None:
    assert policy(False) == OFF
    assert policy(False, False) == OFF
    assert policy(False, True) == OFF


def test_reduce_motion_keeps_the_sounds() -> None:
    assert policy(True, True) == EffectPolicy(effects=False, shake=False, sounds=True)


def test_a_malformed_value_does_not_disable_effects() -> None:
    assert policy("no") == policy(True)
    assert policy(None) == policy(True)


def test_the_setting_exists_and_defaults_to_true() -> None:
    assert SETTING == "editor.plugin_effects"
    s = Settings()
    s.set_layer(
        "default", parse_settings_object(jsonc.load(package_data_dir() / "default_settings.jsonc"))
    )
    assert s.get(SETTING) is True
