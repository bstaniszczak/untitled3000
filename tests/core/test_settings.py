from __future__ import annotations

from pathlib import Path

from untitled3000.core.settings import LayerData, Settings, SettingsLoader, parse_settings_object


def test_resolution_order() -> None:
    s = Settings()
    s.set_layer("default", LayerData({"k": "default"}, {"python": {"k": "default-py"}}))
    s.set_layer("user", LayerData({"k": "user"}, {}))
    assert s.get("k") == "user"
    # syntax-specific defaults beat general user settings
    assert s.get("k", syntax="python") == "default-py"
    s.set_layer("user", LayerData({"k": "user"}, {"python": {"k": "user-py"}}))
    assert s.get("k", syntax="python") == "user-py"
    s.set_layer("project", LayerData({"k": "project"}, {}))
    assert s.get("k", syntax="python") == "project"
    assert s.get("k", syntax="markdown") == "project"
    s.set_layer("project", LayerData({"k": "project"}, {"python": {"k": "project-py"}}))
    assert s.get("k", syntax="python") == "project-py"


def test_nested_namespaces_and_dotted_keys_mix() -> None:
    d = parse_settings_object(
        {"editor": {"font_size": 11, "tab_size": 4}, "files.atomic_save": True}
    )
    u = parse_settings_object({"editor.font_size": 13, "editor": {"rulers": [80]}})
    s = Settings()
    s.set_layer("default", d)
    s.set_layer("user", u)
    assert s.get("editor.font_size") == 13  # user (dotted) beats default (nested)
    assert s.get("editor.tab_size") == 4  # partial user namespace falls through
    assert s.get("editor.rulers") == [80]
    assert s.get("files.atomic_save") is True
    assert s.effective()["editor"] == {"font_size": 13, "tab_size": 4, "rulers": [80]}


def test_object_values_merge_like_effective_and_inner_dots_kept() -> None:
    d = parse_settings_object({"files": {"associations": {"*.py": "python", "*.x": "plain"}}})
    u = parse_settings_object({"files.associations": {"*.mpy.txt": "python", "*.x": "c"}})
    s = Settings()
    s.set_layer("default", d)
    assert s.get("files.associations") == {"*.py": "python", "*.x": "plain"}
    s.set_layer("user", u)
    merged = {"*.py": "python", "*.x": "c", "*.mpy.txt": "python"}
    assert s.get("files.associations") == merged
    assert s.get("files") == {"associations": merged} == s.effective()["files"]
    s.get("files.associations")["*.py"] = "changed"  # a copy: the layers stay as they are
    assert s.get("files.associations") == merged


def test_non_object_values_replace_objects_and_namespaces() -> None:
    s = Settings()
    s.set_layer("default", parse_settings_object({"a": {"b": {"x": 1}, "c": [1, 2]}}))
    s.set_layer("user", parse_settings_object({"a.c": [3], "a.b": None}))
    assert s.get("a.c") == [3]
    assert s.get("a.b") is None and s.has("a.b")
    s.set_layer("user", parse_settings_object({"a": 5}))
    assert s.get("a") == 5
    assert s.get("a.b", "missing") == "missing" and not s.has("a.b")  # as in effective()
    s.set_layer("project", parse_settings_object({"a.b": {"y": 2}}))
    assert s.get("a.b") == {"y": 2} == s.effective()["a"]["b"]


def test_syntax_sections_nested() -> None:
    d = parse_settings_object(
        {"editor": {"tab_size": 4}, "syntax": {"json": {"editor": {"tab_size": 2}}}}
    )
    u = parse_settings_object({"syntax": {"json": {"editor.tab_size": 3}}})
    s = Settings()
    s.set_layer("default", d)
    assert s.get("editor.tab_size", syntax="json") == 2
    s.set_layer("user", u)
    assert s.get("editor.tab_size", syntax="json") == 3
    assert s.get("editor.tab_size", syntax="python") == 4


def test_changed_keys_are_leaf_paths() -> None:
    s = Settings()
    s.set_layer("user", parse_settings_object({"editor": {"font_size": 11, "tab_size": 4}}))
    changed = s.set_layer(
        "user", parse_settings_object({"editor": {"font_size": 12, "tab_size": 4}})
    )
    assert changed == {"editor.font_size"}


def test_default_value_and_has() -> None:
    s = Settings()
    assert s.get("missing", 42) == 42
    assert not s.has("missing")
    s.set_layer("user", LayerData({"x": None}))
    assert s.has("x")
    assert s.get("x", 1) is None  # explicit null is a value


def test_change_notification_reports_changed_keys() -> None:
    s = Settings()
    seen: list[set[str]] = []
    sub = s.subscribe(seen.append)
    s.set_layer("user", LayerData({"a": 1, "b": 2}))
    s.set_layer("user", LayerData({"a": 1, "b": 3}, {"python": {"c": 1}}))
    s.set_layer("user", LayerData({"a": 1, "b": 3}, {"python": {"c": 1}}))  # no change
    assert seen == [{"a", "b"}, {"b", "c"}]
    sub.dispose()
    s.set_layer("user", LayerData())
    assert len(seen) == 2


def test_listener_exception_does_not_break_others() -> None:
    s = Settings()
    seen = []

    def bad(_: set[str]) -> None:
        raise RuntimeError("boom")

    s.subscribe(bad)
    s.subscribe(seen.append)
    s.set_layer("user", LayerData({"a": 1}))
    assert seen == [{"a"}]


def _write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_loader_reads_all_layers(tmp_path: Path) -> None:
    d = _write(tmp_path / "default.jsonc", '{"a": 1, "b": 1, "syntax": {"python": {"t": 4}},}')
    u = _write(tmp_path / "cfg" / "settings.jsonc", '// user\n{"b": 2}')
    _write(tmp_path / "cfg" / "syntax" / "python.jsonc", '{"t": 2}')
    p = _write(
        tmp_path / "proj" / ".untitled" / "project.json",
        '{"name": "x", "exclude": [], "settings": {"a": 3}, "syntax": {"python": {"t": 8}}}',
    )
    s = Settings()
    loader = SettingsLoader(
        s, default_file=d, user_file=u, user_syntax_dir=tmp_path / "cfg" / "syntax", project_file=p
    )
    loader.load_all()
    assert loader.errors == []
    assert s.get("a") == 3
    assert s.get("b") == 2
    assert s.get("t", syntax="python") == 8
    assert s.get("name") is None  # project config keys are not settings
    loader.set_project_file(None)
    assert s.get("a") == 1
    assert s.get("t", syntax="python") == 2


def test_project_layer_read_off_thread_then_applied(tmp_path: Path) -> None:
    from untitled3000.core.settings import read_project_layer

    d = _write(tmp_path / "default.jsonc", '{"a": 1, "syntax": {"python": {"t": 4}}}')
    u = _write(tmp_path / "settings.jsonc", "{}")
    p = _write(
        tmp_path / "proj" / ".untitled" / "project.json",
        '{"exclude": ["node_modules", 3], "settings": {"a": 3}, "syntax": {"python": {"t": 8}}}',
    )
    s = Settings()
    loader = SettingsLoader(s, default_file=d, user_file=u, user_syntax_dir=tmp_path / "syntax")
    loader.load_all()
    layer = read_project_layer(p)  # pure: no loader / settings state touched
    assert layer.errors == [] and layer.excludes == ["node_modules", "3"]
    assert s.get("a") == 1
    changed = loader.set_project_layer(layer)
    assert "a" in changed and s.get("a") == 3 and s.get("t", syntax="python") == 8
    assert loader.project_file == p
    missing = read_project_layer(tmp_path / "nope" / "project.json")
    assert missing.errors == [] and missing.excludes == []
    loader.set_project_layer(missing)
    assert s.get("a") == 1
    bad = _write(tmp_path / "bad" / "project.json", "{oops")
    layer = read_project_layer(bad)
    assert layer.data is None and layer.errors
    loader.set_project_layer(layer)
    assert loader.errors and s.get("a") == 1
    loader.set_project_layer(None)
    assert loader.project_file is None


def test_loader_keeps_old_values_on_parse_error(tmp_path: Path) -> None:
    d = _write(tmp_path / "default.jsonc", '{"a": 1}')
    u = _write(tmp_path / "settings.jsonc", '{"a": 2}')
    s = Settings()
    loader = SettingsLoader(s, default_file=d, user_file=u, user_syntax_dir=tmp_path / "syntax")
    loader.load_all()
    assert s.get("a") == 2
    u.write_text('{"a": 3,, }', encoding="utf-8")
    assert loader.reload_for(u) is not None
    assert s.get("a") == 2
    assert len(loader.errors) == 1
    assert "settings.jsonc" in str(loader.errors[0].path)
    u.write_text('{"a": 3}', encoding="utf-8")
    assert loader.reload_for(u) == {"a"}
    assert loader.errors == []
    assert s.get("a") == 3


def test_loader_ignores_unrelated_files(tmp_path: Path) -> None:
    d = _write(tmp_path / "default.jsonc", "{}")
    s = Settings()
    loader = SettingsLoader(
        s,
        default_file=d,
        user_file=tmp_path / "settings.jsonc",
        user_syntax_dir=tmp_path / "syntax",
    )
    assert loader.reload_for(tmp_path / "other.py") is None


def test_missing_user_file_is_fine(tmp_path: Path) -> None:
    d = _write(tmp_path / "default.jsonc", '{"a": 1}')
    s = Settings()
    loader = SettingsLoader(
        s, default_file=d, user_file=tmp_path / "nope.jsonc", user_syntax_dir=tmp_path / "syntax"
    )
    loader.load_all()
    assert loader.errors == []
    assert s.get("a") == 1


# -- layer_values (Plugin API Settings.inspect) ----------------------------------------------
def _layered() -> Settings:
    s = Settings()
    s.set_layer("default", parse_settings_object({"p.colors": {"bg": "black"}, "p.n": 1}))
    s.set_layer("plugins", parse_settings_object({"p": {"conns": [], "colors": {"fg": "w"}}}))
    s.set_layer(
        "user",
        parse_settings_object(
            {"p.conns": [{"name": "a"}], "p": {"colors": {"bg": "navy"}, "gone": None}},
        ),
    )
    s.set_layer(
        "project",
        parse_settings_object({"p": {"conns": [{"name": "b"}]}, "syntax": {"sql": {"p.n": 9}}}),
    )
    return s


def test_layer_values_gives_each_layer_own_value() -> None:
    s = _layered()
    assert s.layer_values("p.conns") == {
        "default": [],
        "user": [{"name": "a"}],
        "project": [{"name": "b"}],
    }
    # objects: the defaults merged (default + plugins), the user layer's own object only
    assert s.layer_values("p.colors") == {
        "default": {"bg": "black", "fg": "w"},
        "user": {"bg": "navy"},
    }
    assert s.get("p.colors") == {"bg": "navy", "fg": "w"}


def test_layer_values_tells_null_from_missing_and_skips_syntax_sections() -> None:
    s = _layered()
    assert s.layer_values("p.gone") == {"user": None}
    assert s.layer_values("p.nothing") == {}
    assert s.layer_values("p.n") == {"default": 1}  # project's syntax.sql is not a layer here


def test_layer_values_skips_a_layer_whose_prefix_is_not_an_object() -> None:
    s = Settings()
    s.set_layer("plugins", parse_settings_object({"p": {"x": 1}}))
    s.set_layer("user", parse_settings_object({"p": 5}))
    assert s.layer_values("p.x") == {"default": 1}


def test_layer_values_are_copies() -> None:
    s = _layered()
    s.layer_values("p.conns")["user"].append({"name": "z"})
    s.layer_values("p.colors")["default"]["bg"] = "red"
    assert s.layer_values("p.conns")["user"] == [{"name": "a"}]
    assert s.layer_values("p.colors")["default"]["bg"] == "black"


def test_project_settings_of_the_wrong_type_are_a_settings_error(tmp_path: Path) -> None:
    from untitled3000.core.settings import read_project_layer

    for value in ("[]", "null", '"dark"', "3"):
        p = _write(tmp_path / "project.json", '{"settings": ' + value + "}")
        layer = read_project_layer(p)
        assert layer.data is None, value
        assert len(layer.errors) == 1 and '"settings" must be an object' in layer.errors[0].message


def test_deeply_nested_settings_are_a_settings_error(tmp_path: Path) -> None:
    from untitled3000.core.settings import read_project_layer

    for depth in (600, 100_000):
        nested = '{"a":' * depth + "1" + "}" * depth
        p = _write(tmp_path / "project.json", '{"settings": ' + nested + "}")
        layer = read_project_layer(p)
        assert layer.data is None and "nested too deeply" in layer.errors[0].message
        u = _write(tmp_path / "settings.jsonc", nested)
        d = _write(tmp_path / "default.jsonc", '{"a": 1}')
        s = Settings()
        loader = SettingsLoader(s, default_file=d, user_file=u, user_syntax_dir=tmp_path / "syntax")
        loader.load_all()
        assert any("nested too deeply" in e.message for e in loader.errors)
        assert s.get("a") == 1


def test_get_returns_copies_of_lists_and_objects() -> None:
    s = Settings()
    s.set_layer("default", LayerData({"rulers": [80, 100], "o": {"a": [1]}}, {}))
    s.get("rulers").append(120)
    s.get("o")["a"].append(2)
    assert s.get("rulers") == [80, 100]
    assert s.get("o") == {"a": [1]}
