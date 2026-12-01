"""The GitHub workflows: the house rules, and facts kept in several places that must agree.

Read as text (no YAML parser in the environment): the workflows are written by hand in one
style, which these checks rely on. See docs/dev/testing.md (CI) and docs/dev/packaging.md
(Releases).
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
TESTS = WORKFLOWS / "tests.yml"
RELEASE = WORKFLOWS / "release.yml"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _env(path: Path, name: str) -> str:
    m = re.search(rf'^\s+{name}: "([^"]+)"', _text(path), re.MULTILINE)
    assert m is not None, f"{path.name}: no {name}"
    return m.group(1)


def _apt_packages(path: Path) -> set[str]:
    m = re.search(r"apt-get install -y ((?:[^\n]*\\\n)*[^\n]*)", _text(path))
    assert m is not None, f"{path.name}: no apt-get install"
    return set(m.group(1).replace("\\\n", " ").split())


def test_only_the_three_allowed_workflows() -> None:
    # the project's rule for the public repository: release, history guard, tests
    names = {p.name for p in WORKFLOWS.iterdir()}
    assert names == {"history-guard.yml", "release.yml", "tests.yml"}


def test_least_privilege_and_no_pull_request_target() -> None:
    for wf in WORKFLOWS.glob("*.yml"):
        text = _text(wf)
        assert "pull_request_target" not in text, wf.name
        assert re.search(r"^permissions:\n  contents: read\n", text, re.MULTILINE), wf.name
        assert "secrets." not in text, f"{wf.name}: no secrets on the public repository"


def test_every_action_is_pinned_to_one_commit() -> None:
    pins: dict[str, set[str]] = {}
    for wf in WORKFLOWS.glob("*.yml"):
        for line in _text(wf).splitlines():
            m = re.match(r"\s*(?:- )?uses: (\S+)", line)
            if m is None:
                continue
            action, _, ref = m.group(1).partition("@")
            assert re.fullmatch(r"[0-9a-f]{40}", ref), f"{wf.name}: {line.strip()}"
            assert re.search(r" # v\d", line), f"{wf.name}: no version comment: {line.strip()}"
            pins.setdefault(action, set()).add(ref)
    assert pins
    assert {a: refs for a, refs in pins.items() if len(refs) > 1} == {}


def test_uv_and_python_versions_agree() -> None:
    assert _env(TESTS, "UV_VERSION") == _env(RELEASE, "UV_VERSION")
    python = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    assert _env(TESTS, "UV_PYTHON") == _env(RELEASE, "UV_PYTHON") == python


def test_linux_build_packages_agree() -> None:
    # tests.yml adds ripgrep (Find in Files tests) and the Secret Service (the libsecret
    # tests), release.yml libfuse2 (appimagetool)
    extra = {"ripgrep", "gnome-keyring", "libsecret-1-0"}
    assert _apt_packages(TESTS) - extra == _apt_packages(RELEASE) - {"libfuse2"}


def test_the_wxpython_cache_key_is_the_same() -> None:
    # release.yml restores what the Linux tests job saved on main: one key in both
    def keys(path: Path) -> set[str]:
        return set(re.findall(r"key: (wxpython-\S+)", _text(path)))

    assert len(keys(TESTS)) == 1
    assert keys(TESTS) == keys(RELEASE)


def test_release_keeps_the_same_webview2_check_as_the_script() -> None:
    # release.yml keeps it inline (dry runs of old refs have no script): the same lines
    script = _text(ROOT / ".github" / "scripts" / "ensure-webview2.ps1")
    body = script[script.index("$client = ") :].split("\n")
    release = _text(RELEASE)
    start = release.index("$client = ")
    end = release.index('Write-Host "Edge WebView2 runtime $pv"', start)
    inline = [*release[start:end].split("\n"), 'Write-Host "Edge WebView2 runtime $pv"']

    def norm(lines: list[str]) -> list[str]:
        return [ln.strip() for ln in lines if ln.strip()]

    assert norm(inline) == norm(body)
