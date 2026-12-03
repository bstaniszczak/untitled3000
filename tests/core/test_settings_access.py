"""Permission gating of plugin settings writes (Plugin API 1.6.0, ``core.settings_access``
and ``core.plugin_permissions``): with / without ``settings.write_any``, unknown keys, type
checks, untrusted project folders. The GUI side only calls these."""

from __future__ import annotations

from typing import Any

import pytest

from untitled3000.core.paths import package_data_dir
from untitled3000.core.plugin_host import SettingKeyError
from untitled3000.core.plugin_permissions import (
    PERMISSIONS,
    WRITE_ANY_SETTING,
    granted,
    not_accepted,
)
from untitled3000.core.settings_access import (
    SettingTarget,
    check_project_trust,
    check_value,
    held_back,
    setting_target,
)
from untitled3000.core.settings_schema import (
    SettingSpec,
    default_file_settings,
    editor_sections,
    plugin_settings,
)


def _known() -> dict[str, SettingSpec]:
    from untitled3000.core.plugin_manifest import SettingContribution

    specs = list(default_file_settings(package_data_dir() / "default_settings.jsonc"))
    specs += plugin_settings(
        "vim",
        [
            SettingContribution("mode", "normal", "the mode"),
            SettingContribution("prog", "vi", "a program", "machine"),
        ],
    )
    return {s.key: s for s in specs}


KNOWN = _known()


# == permissions ================================================================================
def test_granted_needs_the_manifest_and_the_users_acceptance() -> None:
    w = WRITE_ANY_SETTING
    assert w in PERMISSIONS
    assert granted([w], [w], builtin=False) == {w}
    assert granted([w], [], builtin=False) == frozenset()  # asked, not accepted
    assert granted([], [w], builtin=False) == frozenset()  # accepted once, no longer asked
    assert granted([w], [], builtin=True) == {w}  # ships with the editor
    assert granted(["nope"], ["nope"], builtin=True) == frozenset()  # unknown never counts
    assert not_accepted([w], []) == (w,) and not_accepted([w], [w]) == ()


def test_the_consent_question_names_the_permission_and_what_it_allows() -> None:
    from untitled3000.core.plugin_permissions import consent_text, describe

    w = WRITE_ANY_SETTING
    install = consent_text("Settings Editor", "1.0.0", [w])
    assert install.startswith("The plugin Settings Editor 1.0.0 asks for this permission:")
    assert f"  • {w} — {PERMISSIONS[w]}" in install
    assert "terminal profiles" in install and install.endswith("Install it with this permission?")
    update = consent_text("Settings Editor", "1.1.0", [w], update_from="1.0.0")
    assert update.startswith("The update of Settings Editor (1.0.0 → 1.1.0) adds a permission:")
    assert update.endswith("Update it and give it this permission?")
    assert describe([w]) == "may change any setting"


# == keys =======================================================================================
def test_own_keys_keep_the_old_rules_with_or_without_the_permission() -> None:
    for write_any in (False, True):
        t = setting_target("sql", "connections", write_any=write_any, known=KNOWN)
        assert t == SettingTarget(["sql", "connections"]) and t.spec is None
        assert setting_target("sql", "sql.a.b", write_any=write_any, known=KNOWN).key == "sql.a.b"
        with pytest.raises(SettingKeyError) as e:
            setting_target("sql", "sql.a b", write_any=write_any, known=KNOWN)
        assert e.value.code == "bad_key"
        with pytest.raises(TypeError):
            setting_target("sql", 3, write_any=write_any, known=KNOWN)


def test_a_foreign_key_without_the_permission_names_it() -> None:
    with pytest.raises(SettingKeyError) as e:
        setting_target("sql", "editor.font_size", write_any=False, known=KNOWN)
    assert e.value.code == "foreign_key"
    assert "own settings" in str(e.value) and '"settings.write_any"' in str(e.value)


def test_with_the_permission_any_schema_key() -> None:
    t = setting_target("sql", "editor.font_size", write_any=True, known=KNOWN)
    assert t.path == ["editor", "font_size"] and t.spec is KNOWN["editor.font_size"]
    assert setting_target("sql", "lsp.servers", write_any=True, known=KNOWN).spec is not None
    assert setting_target("sql", "vim.mode", write_any=True, known=KNOWN).spec is not None
    # a top-level setting: the editor's, unless the plugin declares that short name itself
    assert setting_target("sql", "theme", write_any=True, known=KNOWN).key == "theme"
    assert setting_target("sql", "theme", write_any=False, known=KNOWN).key == "sql.theme"
    own = {**KNOWN, "sql.theme": KNOWN["theme"]}
    assert setting_target("sql", "theme", write_any=True, known=own).key == "sql.theme"


@pytest.mark.parametrize(
    ("key", "words"),
    [
        ("editor.nope", "is not a setting"),
        ("files.watch", "group of settings"),
        ("lsp.servers.ruff", "inside the setting 'lsp.servers'"),
        ("syntax.python.editor.tab_size", "per-syntax"),
        ("vim.unknown", "is not a setting"),
    ],
)
def test_with_the_permission_unknown_keys_are_refused(key: str, words: str) -> None:
    with pytest.raises(SettingKeyError) as e:
        setting_target("sql", key, write_any=True, known=KNOWN)
    assert e.value.code == "unknown_key" and words in str(e.value)


# == values =====================================================================================
def _t(key: str) -> SettingTarget:
    return setting_target("sql", key, write_any=True, known=KNOWN)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("editor.font_size", 14),
        ("editor.font_size", 10.5),  # any number for a number
        ("terminal.line_height", 2),
        ("editor.rulers", [80]),
        ("editor.font_face", "Fira Code"),
        ("claude.enabled", True),  # extra types of the settings check
        ("files.watch.force_polling", ["X:\\*"]),
        ("lsp.servers", {"ruff": {"enabled": False}}),
        ("files.associations", {"*.x": "python"}),
        ("vim.mode", "insert"),
    ],
)
def test_values_of_the_defaults_type_pass(key: str, value: Any) -> None:
    check_value(_t(key), value)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("editor.font_size", "14"),
        ("editor.font_size", True),  # a boolean is not a number
        ("editor.line_numbers", 1),
        ("editor.rulers", {}),
        ("lsp.servers", []),
        ("editor.font_face", None),  # null only for a null default
    ],
)
def test_values_of_another_type_are_refused(key: str, value: Any) -> None:
    with pytest.raises(TypeError, match=key.replace(".", r"\.")):
        check_value(_t(key), value)


def test_a_null_default_takes_anything_and_own_settings_are_not_checked() -> None:
    null = SettingSpec("x.y", None, "null", "", "", "any", "core")
    check_value(SettingTarget(["x", "y"], null), {"a": 1})
    check_value(SettingTarget(["sql", "n"]), {"anything": [1]})
    with pytest.raises(TypeError, match="unset it"):
        check_value(_t("editor.font_size"), None)


# == untrusted folders ==========================================================================
def test_machine_settings_are_refused_for_an_untrusted_project() -> None:
    with pytest.raises(SettingKeyError) as e:
        check_project_trust(_t("git.path"), "C:/git.exe", trusted=False)
    assert e.value.code == "untrusted" and "git.path" in str(e.value)
    assert "Trust This Folder" in str(e.value)
    check_project_trust(_t("git.path"), "C:/git.exe", trusted=True)
    check_project_trust(_t("editor.font_size"), 3, trusted=False)
    with pytest.raises(SettingKeyError, match=r"vim\.prog"):  # a plugin's machine setting
        check_project_trust(_t("vim.prog"), "x", trusted=False)
    # the plugin's own settings keep the API 1.3.0 rules
    check_project_trust(SettingTarget(["sql", "prog"]), "x", trusted=False)


def test_objects_are_refused_only_for_their_machine_parts() -> None:
    servers = _t("lsp.servers")
    check_project_trust(servers, {"ruff": {"enabled": False}}, trusted=False)
    with pytest.raises(SettingKeyError, match=r"lsp\.servers\.ruff\.command"):
        check_project_trust(servers, {"ruff": {"command": ["evil"]}}, trusted=False)
    assert held_back(["terminal", "profiles"], {}) == ["terminal.profiles"]


# == a plugin named like an editor section ======================================================
RESERVED = editor_sections(package_data_dir() / "default_settings.jsonc")


def _git(key: object, *, write_any: bool) -> SettingTarget:
    return setting_target("git", key, write_any=write_any, known=KNOWN, reserved=RESERVED)


def test_the_editor_sections_are_the_top_level_keys_of_the_default_file() -> None:
    assert {"git", "lsp", "terminal", "forge", "search", "docker", "debug", "plugins"} <= RESERVED
    assert {"claude", "editor", "theme"} <= RESERVED and "vim" not in RESERVED


@pytest.mark.parametrize("key", ["path", "git.path"])
def test_a_plugin_named_git_cannot_write_the_editors_git_settings(key: str) -> None:
    # before the fix: a SettingTarget(["git", "path"]) with spec=None, "its own"
    with pytest.raises(SettingKeyError) as e:
        _git(key, write_any=False)
    assert e.value.code == "foreign_key" and f'"{WRITE_ANY_SETTING}"' in str(e.value)
    for name, k in (("lsp", "servers"), ("terminal", "profiles")):
        with pytest.raises(SettingKeyError):
            setting_target(name, k, write_any=False, known=KNOWN, reserved=RESERVED)


@pytest.mark.parametrize("key", ["path", "git.path"])
def test_with_the_permission_it_is_the_editors_setting_with_type_and_trust_checks(
    key: str,
) -> None:
    t = _git(key, write_any=True)
    assert t.path == ["git", "path"] and t.spec is KNOWN["git.path"]
    with pytest.raises(TypeError):
        check_value(t, 5)
    check_value(t, "C:/x/git.exe")
    with pytest.raises(SettingKeyError) as e:
        check_project_trust(t, "C:/x/git.exe", trusted=False)
    assert e.value.code == "untrusted"
    check_project_trust(t, "C:/x/git.exe", trusted=True)


def test_a_reserved_plugin_name_has_no_own_keys_at_all() -> None:
    with pytest.raises(SettingKeyError) as e:
        _git("git.nope", write_any=True)
    assert e.value.code == "unknown_key"
    with pytest.raises(SettingKeyError) as e:
        _git("", write_any=True)
    assert e.value.code == "bad_key"
    with pytest.raises(TypeError):
        _git(3, write_any=False)


def test_an_ordinary_or_built_in_plugin_keeps_its_own_namespace() -> None:
    # not reserved (a built-in is passed no reserved names): its own key, no permission
    t = setting_target("sql", "connections", write_any=False, known=KNOWN, reserved=RESERVED)
    assert t == SettingTarget(["sql", "connections"])
    t = setting_target("git", "git.path", write_any=False, known=KNOWN)
    assert t.spec is None
