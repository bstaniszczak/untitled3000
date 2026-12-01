from __future__ import annotations

import pytest

from untitled3000.core.keymap import (
    Binding,
    Keymap,
    KeymapError,
    KeyResolver,
    format_keys,
    key_label,
    normalize_key,
    parse_bindings,
    shortcut,
)


@pytest.mark.parametrize(
    ("raw", "norm"),
    [
        ("Ctrl+Shift+P", "ctrl+shift+p"),
        ("shift+ctrl+p", "ctrl+shift+p"),
        ("alt+ctrl+up", "ctrl+alt+up"),
        ("F5", "f5"),
        ("ctrl++", "ctrl++"),
        ("+", "+"),
        ("ctrl+plus", "ctrl++"),
        ("Esc", "escape"),
        ("control+pgdn", "ctrl+pagedown"),
        ("ctrl+/", "ctrl+/"),
        ("cmd+s", "super+s"),
    ],
)
def test_normalize(raw: str, norm: str) -> None:
    assert normalize_key(raw) == norm


@pytest.mark.parametrize("bad", ["", "hyper+x", "ctrl+"])
def test_normalize_errors(bad: str) -> None:
    with pytest.raises(KeymapError):
        normalize_key(bad)


def test_format() -> None:
    # the Windows / Linux labels (``mac=False``: the default follows the platform)
    assert format_keys(("ctrl+k", "ctrl+d"), mac=False) == "Ctrl+K, Ctrl+D"
    assert format_keys(("ctrl+shift+pageup",), mac=False) == "Ctrl+Shift+PageUp"
    assert format_keys(("alt+f3",), mac=False) == "Alt+F3"
    assert format_keys(("ctrl++",), mac=False) == "Ctrl++"


def test_format_keys_mac_style() -> None:
    def mac(*keys: str) -> str:
        return format_keys(keys, mac=True)

    assert mac("ctrl+shift+p") == "⇧⌘P"
    assert mac("ctrl+k", "ctrl+o") == "⌘K ⌘O"
    assert mac("ctrl+alt+shift+super+x") == "⌃⌥⇧⌘X"  # Apple's order
    assert mac("alt+f3") == "⌥F3"
    assert mac("ctrl+enter") == "⌘↩"
    assert mac("shift+tab") == "⇧⇥"
    assert mac("escape") == "⎋"
    assert mac("ctrl+pageup") == "⌘⇞"
    assert mac("ctrl++") == "⌘+"
    assert mac("ctrl+/") == "⌘/"
    assert mac("f5") == "F5"
    assert format_keys(("ctrl+shift+p",), mac=False) == "Ctrl+Shift+P"


def km(*layers: tuple[str, list[dict]]) -> Keymap:
    k = Keymap()
    for name, items in layers:
        k.set_layer(name, parse_bindings(items, source=name))
    return k


def test_simple_and_chord_resolution() -> None:
    k = km(
        (
            "default",
            [
                {"keys": ["ctrl+s"], "command": "file.save"},
                {"keys": ["ctrl+k", "ctrl+d"], "command": "sel.skip"},
                {"keys": ["ctrl+k", "ctrl+u"], "command": "text.upper"},
            ],
        )
    )
    r = KeyResolver(k)
    assert r.feed("ctrl+s", {}).binding.command == "file.save"  # type: ignore[union-attr]
    assert r.feed("ctrl+k", {}).kind == "pending"
    res = r.feed("ctrl+d", {})
    assert res.kind == "command"
    assert res.binding.command == "sel.skip"  # type: ignore[union-attr]
    assert res.sequence == ("ctrl+k", "ctrl+d")
    assert r.feed("x", {}).kind == "none"


def test_chord_cancel_on_unknown_second_key_and_escape() -> None:
    k = km(("default", [{"keys": ["ctrl+k", "ctrl+d"], "command": "sel.skip"}]))
    r = KeyResolver(k)
    r.feed("ctrl+k", {})
    assert r.feed("q", {}).kind == "cancelled"
    assert r.pending == ()
    r.feed("ctrl+k", {})
    assert r.feed("escape", {}).kind == "cancelled"


def test_later_layers_and_entries_win() -> None:
    k = km(
        ("default", [{"keys": ["ctrl+d"], "command": "a"}, {"keys": ["ctrl+d"], "command": "b"}]),
        ("user", [{"keys": ["ctrl+d"], "command": "user"}]),
    )
    r = KeyResolver(k)
    assert r.feed("ctrl+d", {}).binding.command == "user"  # type: ignore[union-attr]
    k.set_layer("user", [])
    assert r.feed("ctrl+d", {}).binding.command == "b"  # type: ignore[union-attr]


def test_when_clauses_select_binding() -> None:
    k = km(
        (
            "default",
            [
                {
                    "keys": ["escape"],
                    "command": "editor.single_selection",
                    "when": "editor_focus && has_multiple_selections",
                },
                {"keys": ["escape"], "command": "palette.close", "when": "palette_visible"},
            ],
        )
    )
    r = KeyResolver(k)
    assert r.feed("escape", {}).kind == "none"
    assert r.feed("escape", {"palette_visible": True}).binding.command == "palette.close"  # type: ignore[union-attr]
    res = r.feed("escape", {"editor_focus": True, "has_multiple_selections": True})
    assert res.binding.command == "editor.single_selection"  # type: ignore[union-attr]


def test_user_single_key_overrides_default_chord_prefix() -> None:
    k = km(
        ("default", [{"keys": ["ctrl+k", "ctrl+d"], "command": "sel.skip"}]),
        ("user", [{"keys": ["ctrl+k"], "command": "user.kill"}]),
    )
    r = KeyResolver(k)
    assert r.feed("ctrl+k", {}).binding.command == "user.kill"  # type: ignore[union-attr]


def test_keys_for_reverse_lookup() -> None:
    k = km(
        (
            "default",
            [
                {"keys": ["ctrl+shift+p"], "command": "palette.show"},
                {"keys": ["ctrl+1"], "command": "view.focus_group", "args": {"group": 0}},
                {"keys": ["ctrl+2"], "command": "view.focus_group", "args": {"group": 1}},
            ],
        ),
        ("user", [{"keys": ["f1"], "command": "palette.show"}]),
    )
    assert k.keys_for("palette.show") == ("f1",)
    assert k.keys_for("view.focus_group", {"group": 1}) == ("ctrl+2",)
    assert k.keys_for("view.focus_group") is None
    assert k.keys_for("nope") is None


@pytest.mark.parametrize(
    "bad",
    [
        {"keys": [], "command": "x"},
        {"keys": "ctrl+s", "command": "x"},
        {"keys": ["ctrl+s"]},
        {"keys": ["ctrl+s"], "command": "x", "args": []},
        {"keys": ["ctrl+s"], "command": "x", "when": "a &&"},
        {"keys": ["hyper+s"], "command": "x"},
    ],
)
def test_parse_errors(bad: dict) -> None:
    with pytest.raises(KeymapError):
        parse_bindings([bad], source="t")


def test_binding_matches_command() -> None:
    b = Binding(("f5",), "x", {"a": 1})
    assert b.matches_command("x", {"a": 1})
    assert not b.matches_command("x", None)


def test_key_label_follows_the_platform() -> None:
    assert key_label("alt+r", mac=False) == "Alt+R"
    assert key_label("alt+r", mac=True) == "⌥R"
    assert key_label("ctrl+k", "ctrl+o", mac=False) == "Ctrl+K, Ctrl+O"
    assert key_label("ctrl+k", "ctrl+o", mac=True) == "⌘K ⌘O"
    assert key_label("Shift+Enter", mac=True) == "⇧↩"  # normalised first


def test_shortcut_uses_the_bound_keys() -> None:
    km = Keymap()
    km.set_layer(
        "default",
        parse_bindings(
            [{"keys": ["ctrl+k", "ctrl+o"], "command": "project.open_folder"}], source="default"
        ),
    )
    assert shortcut(km, "project.open_folder", mac=True) == "⌘K ⌘O"
    km.set_layer(
        "user",
        parse_bindings(
            [{"keys": ["ctrl+shift+o"], "command": "project.open_folder"}], source="user"
        ),
    )
    assert shortcut(km, "project.open_folder", mac=False) == "Ctrl+Shift+O"  # the user's wins
    assert shortcut(km, "project.switch", fallback=("ctrl+alt+p",), mac=True) == "⌥⌘P"
    assert shortcut(km, "project.switch", mac=True) == ""
    assert shortcut(None, "x", fallback=("f5",), mac=False) == "F5"


def test_unreadable_keymap_file_is_a_keymap_error(tmp_path) -> None:
    from untitled3000.core.keymap import load_bindings

    bad = tmp_path / "keymap.jsonc"
    bad.write_bytes(b'[{"keys": ["ctrl+k"], "command": "caf\xe9"}]')  # cp1252, not UTF-8
    with pytest.raises(KeymapError, match="not UTF-8"):
        load_bindings(bad, source="user")
    folder = tmp_path / "dir.jsonc"
    folder.mkdir()  # reading a folder raises an OSError other than FileNotFoundError
    with pytest.raises(KeymapError, match="cannot read"):
        load_bindings(folder, source="user")
    assert load_bindings(tmp_path / "missing.jsonc", source="user") == []
