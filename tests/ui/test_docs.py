"""Documentation guard: every command/setting is documented and generated docs are current."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]


def _gen() -> ModuleType:
    spec = importlib.util.spec_from_file_location("gen_docs", ROOT / "tools" / "gen_docs.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["gen_docs"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_every_palette_command_has_a_description() -> None:
    reg, _ = _gen()._registry_and_keymap()
    missing = sorted(c.id for c in reg.all() if not (c.description or "").strip())
    assert missing == [], f"add a docstring to: {missing}"


def test_every_setting_has_a_description() -> None:
    from untitled3000.core import jsonc
    from untitled3000.core.paths import package_data_dir
    from untitled3000.core.settings import flatten, parse_settings_object

    text = (package_data_dir() / "default_settings.jsonc").read_text(encoding="utf-8")
    values = flatten(parse_settings_object(jsonc.loads(text)).general)
    rows = _gen().settings_rows(text, values)
    documented = {k for k, comment, _ in rows if comment}
    listed = {k for k, _, _ in rows}
    assert set(values) - listed == set(), "settings missing from the reference"
    assert listed - documented == set(), "add a // description to these settings"


def test_context_keys_are_all_documented(u3k) -> None:
    from untitled3000.ui.context_keys import all_context_keys

    u3k.new_file()  # view-dependent keys appear only with a tab
    assert set(u3k.context_keys()) == set(all_context_keys())


def test_generated_reference_is_up_to_date() -> None:
    gen = _gen()
    stale = []
    for name, fn in gen.GENERATORS.items():
        path = gen.REF_DIR / name
        if not path.exists() or path.read_text(encoding="utf-8") != fn():
            stale.append(name)
    assert stale == [], f"run: uv run python tools/gen_docs.py  (stale: {stale})"


def test_every_docs_page_is_linked_from_the_index() -> None:
    """docs/README.md (Help → Documentation) must list every user and developer page."""
    import re

    from untitled3000.ui.commands.app_cmds import _docs_dir

    docs = _docs_dir()
    index = (docs / "README.md").read_text(encoding="utf-8")
    linked = {m.group(1) for m in re.finditer(r"\]\(([^)#]+\.md)", index)}
    pages = {f"{sub}/{f.name}" for sub in ("user", "dev") for f in (docs / sub).glob("*.md")} - {
        "user/README.md"
    }
    assert pages - linked == set(), "add these pages to docs/README.md"
