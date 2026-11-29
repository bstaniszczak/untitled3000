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


# -- images ------------------------------------------------------------------------------------
IMAGES = ROOT / "docs" / "user" / "images"


def _image_links() -> list[tuple[Path, str, str]]:
    """``(page, alt text, href)`` of every Markdown image in docs/ and the README (not the
    examples inside code)."""
    import re

    links: list[tuple[Path, str, str]] = []
    for page in [ROOT / "README.md", *sorted((ROOT / "docs").rglob("*.md"))]:
        text = page.read_text(encoding="utf-8")
        text = re.sub(r"^```.*?^```", "", text, flags=re.MULTILINE | re.DOTALL)
        text = re.sub(r"`[^`\n]*`", "", text)
        links += [
            (page, m.group(1), m.group(2)) for m in re.finditer(r"!\[([^\]]*)\]\(([^)\s]+)\)", text)
        ]
    return links


def test_every_referenced_image_exists_and_has_alt_text() -> None:
    links = _image_links()
    assert links, "no images found — the pattern is broken"
    missing = [
        f"{page.relative_to(ROOT)}: {href}"
        for page, _alt, href in links
        # remote images (e.g. the README's badges) are not files of the repository
        if not href.startswith(("http://", "https://"))
        and not (page.parent / href.split("#")[0]).is_file()
    ]
    assert missing == [], "images not found (regenerate: uv run python tools/gen_screenshots.py)"
    no_alt = [f"{page.relative_to(ROOT)}: {href}" for page, alt, href in links if not alt.strip()]
    assert no_alt == [], "describe these images in their alt text"


def test_screenshots_are_regenerable_and_used() -> None:
    """Every image in docs/user/images comes from tools/gen_screenshots.py (so it can be made
    again), every shot of the tool was made, and every image is shown by a page."""
    spec = importlib.util.spec_from_file_location(
        "gen_screenshots", ROOT / "tools" / "gen_screenshots.py"
    )
    assert spec and spec.loader
    tool = importlib.util.module_from_spec(spec)
    sys.modules["gen_screenshots"] = tool
    spec.loader.exec_module(tool)
    shots = {f"{s.name}.png" for s in tool.SHOTS}
    images = {p.name for p in IMAGES.glob("*.png")}
    assert images - shots == set(), "images no shot makes (add a shot or delete them)"
    assert shots - images == set(), "run: uv run python tools/gen_screenshots.py"
    used = {
        (page.parent / href).resolve().name
        for page, _alt, href in _image_links()
        if (page.parent / href).resolve().parent == IMAGES.resolve()
    }
    assert images - used == set(), "images no page shows"
