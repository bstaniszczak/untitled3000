"""The macOS build: ``packaging/bundle_manifest.py`` (nothing changes in the bundle after
signing) and the order of the steps in ``packaging/build_macos.sh`` (the final signature
comes after every run from the bundle; the dmg is checked mounted read-only)."""

from __future__ import annotations

import importlib.util
import os
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "packaging" / "build_macos.sh"


@pytest.fixture(scope="module")
def bm() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "u3k_bundle_manifest", ROOT / "packaging" / "bundle_manifest.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _bundle(tmp_path: Path) -> Path:
    app = tmp_path / "Untitled 3000.app"
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "MacOS" / "untitled3000").write_bytes(b"\xcf\xfa\xed\xfe binary")
    lib = app / "Contents" / "Resources" / "tools" / "python" / "lib" / "python3.12"
    lib.mkdir(parents=True)
    (lib / "os.py").write_text("import abc\n", encoding="utf-8")
    (app / "Contents" / "Info.plist").write_text("<plist/>\n", encoding="utf-8")
    return app


def test_unchanged_bundle_matches(bm: ModuleType, tmp_path: Path) -> None:
    app = _bundle(tmp_path)
    out = tmp_path / "m.json"
    assert bm.main(["write", str(app), str(out)]) == 0
    assert bm.main(["compare", str(app), str(out)]) == 0
    manifest, _ = bm.scan(app)
    assert manifest["Contents/Info.plist"]["type"] == "file"
    assert manifest["Contents/MacOS"] == {"type": "dir"}
    assert "Contents/Resources/tools/python/lib/python3.12/os.py" in manifest


def test_every_kind_of_change_is_reported(
    bm: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app = _bundle(tmp_path)
    out = tmp_path / "m.json"
    bm.write(app, out)
    lib = app / "Contents" / "Resources" / "tools" / "python" / "lib" / "python3.12"
    (lib / "__pycache__").mkdir()
    (lib / "__pycache__" / "os.cpython-312.pyc").write_bytes(b"pyc")
    (app / "Contents" / "Info.plist").write_text("<plist>changed</plist>\n", encoding="utf-8")
    (app / "Contents" / "MacOS" / "untitled3000").unlink()
    capsys.readouterr()
    assert bm.main(["compare", str(app), str(out)]) == 1
    text = capsys.readouterr().out
    pyc = "Contents/Resources/tools/python/lib/python3.12/__pycache__/os.cpython-312.pyc"
    assert f"added: {pyc}" in text
    assert "removed: Contents/MacOS/untitled3000" in text
    assert "changed: Contents/Info.plist" in text
    assert "2 added, 1 removed, 1 changed" in text


def test_remove_added_cleans_up_what_the_runs_wrote(
    bm: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app = _bundle(tmp_path)
    out = tmp_path / "m.json"
    bm.write(app, out)
    cache = app / "Contents" / "Resources" / "tools" / "node" / ".cache" / "deep"
    cache.mkdir(parents=True)
    (cache / "x.bin").write_bytes(b"x")
    (cache.parent / "y.bin").write_bytes(b"y")
    assert bm.main(["compare", str(app), str(out), "--remove-added"]) == 0
    text = capsys.readouterr().out
    assert "warning: removed, written into the bundle by a run: Contents/Resources/tools" in text
    assert not (app / "Contents" / "Resources" / "tools" / "node").exists()
    assert bm.main(["compare", str(app), str(out)]) == 0
    # a changed file of the build is never "cleaned up": it still fails
    (app / "Contents" / "Info.plist").write_text("x", encoding="utf-8")
    assert bm.main(["compare", str(app), str(out), "--remove-added"]) == 1


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_symlinks_are_recorded_not_followed(bm: ModuleType, tmp_path: Path) -> None:
    app = _bundle(tmp_path)
    (app / "Contents" / "Frameworks").symlink_to("MacOS")
    manifest, _ = bm.scan(app)
    assert manifest["Contents/Frameworks"] == {"type": "link", "target": "MacOS"}
    assert "Contents/Frameworks/untitled3000" not in manifest


def test_names_are_nfc_normalised(bm: ModuleType, tmp_path: Path) -> None:
    app = _bundle(tmp_path)
    (app / "Contents" / "Resources" / "café.txt").write_text("x", encoding="utf-8")
    manifest, _ = bm.scan(app)
    assert "Contents/Resources/café.txt" in manifest  # as an HFS+ image lists it too


def test_missing_bundle_is_an_error(bm: ModuleType, tmp_path: Path) -> None:
    assert bm.main(["compare", str(tmp_path / "nope.app"), str(tmp_path / "m.json")]) == 1


# -- build_macos.sh -------------------------------------------------------------------------------
LINES = SCRIPT.read_text(encoding="utf-8").splitlines()
#: a line that starts a program from inside the bundle (the app, or the tools' checks)
RUNS = r'"\$APP/Contents/MacOS/untitled3000" --|bundle_tools\.py "\$TOOLS" --check-only'


def _lines(pattern: str) -> list[int]:
    rx = re.compile(pattern)
    return [
        i for i, line in enumerate(LINES) if rx.search(line) and not line.lstrip().startswith("#")
    ]


def test_the_final_signature_comes_after_every_run_from_the_bundle() -> None:
    sign_calls = _lines(r"^sign_app$")
    assert len(sign_calls) == 2, "one signature for the runs, the final one after them"
    runs = _lines(RUNS)
    assert len(runs) == 4  # --check-only, --bench-startup, --self-test twice
    assert sign_calls[0] < min(runs) and max(runs) < sign_calls[1]
    (unchanged,) = _lines(r"bundle_manifest\.py compare \"\$APP\"")
    assert max(runs) < unchanged < sign_calls[1]
    (signed_manifest,) = _lines(r"bundle_manifest\.py write \"\$APP\" \"\$MANIFEST_SIGNED\"")
    (dmg_copy,) = _lines(r"^ditto \"\$APP\"")
    assert sign_calls[1] < signed_manifest < dmg_copy


def test_every_run_from_the_bundle_writes_no_bytecode() -> None:
    script = SCRIPT.read_text(encoding="utf-8")
    assert "PYTHONDONTWRITEBYTECODE=1" in script and "PYTHONPYCACHEPREFIX=" in script
    runs = _lines(RUNS + r'|bundle_tools\.py "\$TOOLS"')
    assert len(runs) == 5  # the tools' assembly too
    for i in runs:  # `env "${NOWRITE[@]}" …` on the line or the one it continues
        assert 'env "${NOWRITE[@]}"' in LINES[i - 1] + LINES[i], LINES[i]


def test_the_dmg_is_checked_mounted_read_only() -> None:
    script = SCRIPT.read_text(encoding="utf-8")
    assert "hdiutil attach -nobrowse -readonly" in script
    assert 'codesign --verify --deep --strict --verbose=2 "$DMG_APP"' in script
    assert 'bundle_manifest.py compare "$DMG_APP" "$MANIFEST_SIGNED"' in script
    spctl = [line for line in script.splitlines() if line.startswith("spctl ")]
    assert spctl and all(line.endswith("|| true") for line in spctl)  # information only
