"""core/docker_packages: what to copy out of a container, the cache layout and mapping."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from untitled3000.core import docker_packages as dp
from untitled3000.core.docker import BindMount, ComposeProject, ComposeService
from untitled3000.core.docker_packages import (
    CacheEntry,
    CopiedRoot,
    Manifest,
    PackagesError,
    PackagesStatus,
    ProjectState,
)
from untitled3000.platform import IS_WINDOWS

SITE = "/usr/local/lib/python3.12/site-packages"

# What DISCOVER_SCRIPT printed in the Django sample's web service (python:3.12-slim, Docker
# Desktop 28.4), plus a venv, Debian's dist-packages, an extra folder and mounted code.
FACTS = {
    "version": [3, 12, 16],
    "version_text": "3.12.16 (main, Nov 24 2026, 05:00:06) [GCC 14.2.0]",
    "platform": "linux",
    "machine": "x86_64",
    "executable": "/usr/local/bin/python3",
    "prefix": "/usr/local",
    "stdlib": ["/usr/local/lib/python3.12"],
    "site": [SITE, "/root/.local/lib/python3.12/site-packages"],
    "entries": [
        {"path": "/app", "real": "/app"},  # PYTHONPATH / working dir, bind-mounted
        {"path": "/usr/local/lib/python3.12", "real": "/usr/local/lib/python3.12"},
        {
            "path": "/usr/local/lib/python3.12/lib-dynload",
            "real": "/usr/local/lib/python3.12/lib-dynload",
        },
        {"path": SITE, "real": SITE, "files": 5001, "bytes": 53_500_000},
        {"path": "/opt/libs", "real": "/srv/libs", "files": 3, "bytes": 300},
        {"path": "/srv/libs", "real": "/srv/libs", "files": 3, "bytes": 300},  # same folder
        {"path": "/app/src", "real": "/app/src"},  # under the mount
    ],
}


def facts(**over: object) -> dp.InterpreterFacts:
    return dp.parse_facts(json.dumps({**FACTS, **over}))


# -- discovery -------------------------------------------------------------------------------
def test_parse_facts_skips_banner_lines() -> None:
    f = dp.parse_facts("Starting entrypoint…\nwaiting for db\n" + json.dumps(FACTS) + "\n")
    assert f.version == (3, 12, 16) and f.version_str == "3.12.16" and f.short_version == "3.12"
    assert f.platform == "linux" and f.site[0] == SITE
    assert f.entries[3] == dp.PathEntry(SITE, SITE, 5001, 53_500_000)
    assert f.entries[0].files is None  # not counted (mounted)


@pytest.mark.parametrize("text", ["", "no json here", "{broken", '{"version": "3.12"}', b"[]"])
def test_parse_facts_errors(text: str | bytes) -> None:
    with pytest.raises(PackagesError):
        dp.parse_facts(text)


def test_package_roots() -> None:
    roots = dp.package_roots(facts(), ["/app"])
    assert [(r.path, r.real) for r in roots] == [(SITE, SITE), ("/opt/libs", "/srv/libs")]
    assert dp.total_size(roots) == (5004, 53_500_300)
    # without the mount, the project's code inside the image counts as a folder to copy
    assert [r.path for r in dp.package_roots(facts())][:1] == ["/app"]
    assert dp.total_size(dp.package_roots(facts())) == (None, None)  # /app was not counted


def test_package_roots_venv_and_debian() -> None:
    f = facts(
        stdlib=["/usr/lib/python3.11"],
        site=["/opt/venv/lib/python3.11/site-packages"],
        entries=[
            {"path": "/usr/lib/python311.zip", "real": "/usr/lib/python311.zip"},
            {"path": "/usr/lib/python3.11", "real": "/usr/lib/python3.11"},
            {
                "path": "/opt/venv/lib/python3.11/site-packages",
                "real": "/opt/venv/lib/python3.11/site-packages",
            },
            {"path": "/usr/lib/python3/dist-packages", "real": "/usr/lib/python3/dist-packages"},
        ],
    )
    assert [r.path for r in dp.package_roots(f, ["/code"])] == [
        "/opt/venv/lib/python3.11/site-packages",
        "/usr/lib/python3/dist-packages",  # outside the standard library: kept
    ]


def test_discover_script_runs_on_this_python(tmp_path: Path) -> None:
    out = subprocess.run(
        [sys.executable, "-c", dp.DISCOVER_SCRIPT, str(tmp_path)],
        capture_output=True,
        check=True,
        cwd=tmp_path,
    )
    f = dp.parse_facts(out.stdout)
    assert f.version == tuple(sys.version_info[:3]) and f.platform == sys.platform
    if not IS_WINDOWS:  # container paths are POSIX; on Windows the entries are skipped
        assert f.site and any(e.files is not None for e in f.entries)


def test_under() -> None:
    assert dp.under("/app/x", "/app") and dp.under("/app", "/app/") and dp.under("/x", "/")
    assert not dp.under("/application", "/app") and not dp.under("/ap", "/app")


def test_platform_label() -> None:
    assert dp.platform_label("linux") == "Linux" and dp.platform_label("darwin") == "Darwin"
    assert dp.platform_label("win32") == "Windows"


# -- services --------------------------------------------------------------------------------
def svc(name: str, *, image: str = "", build: bool = False) -> ComposeService:
    return ComposeService(name, image=image, build=build, binds=(BindMount(".", "/app"),))


def test_pick_service() -> None:
    sample = ComposeProject("shop", (svc("web", build=True), svc("worker", build=True)))
    assert dp.pick_service(sample) == dp.ServicePick(None, ("web", "worker"))  # ask
    assert dp.pick_service(sample, "worker").service == "worker"
    missing = dp.pick_service(sample, "api")
    assert missing.service is None and "api" in missing.problem
    one = ComposeProject("p", (svc("db", image="postgres:17"), svc("app", image="python:3.12")))
    assert dp.pick_service(one).service == "app"
    built = ComposeProject("p", (svc("db", image="postgres:17"), svc("web", build=True)))
    assert dp.pick_service(built).service == "web"
    none = dp.pick_service(ComposeProject("p", (svc("db", image="postgres:17"),)))
    assert none.service is None and none.candidates == ("db",) and none.problem
    assert dp.pick_service(ComposeProject("p")).problem == "the compose file has no services"


@pytest.mark.parametrize(
    ("image", "expected"),
    [
        ("python:3.12-slim", True),
        ("ghcr.io/acme/python-base:1", True),
        ("pypy:3.10", True),
        ("library/python@sha256:abc", True),
        ("postgres:17", False),
        ("redis", False),
        ("acme/pythonless", True),  # a name is only a hint
        ("", False),
    ],
)
def test_looks_like_python(image: str, expected: bool) -> None:
    assert dp.looks_like_python(ComposeService("s", image=image)) is expected


def test_image_ref() -> None:
    p = ComposeProject("shop")
    assert dp.image_ref(p, svc("web", build=True)) == "shop-web"
    assert dp.image_ref(p, svc("web", image="acme/web:dev", build=True)) == "acme/web:dev"


# -- cache layout ----------------------------------------------------------------------------
def test_project_key_is_stable_per_folder() -> None:
    if IS_WINDOWS:
        a = dp.project_key(r"D:\Proj\Shop")
        assert a == dp.project_key("d:/proj/shop") and len(a) == 16
        wsl = dp.project_key(r"\\wsl$\Ubuntu-22.04\home\me\shop")
        assert wsl == dp.project_key(r"\\wsl.localhost\Ubuntu-22.04\home\me\shop")
        assert wsl != a
    else:
        assert dp.project_key("/home/me/shop") == dp.project_key("/home/me/shop/")
        assert dp.project_key("/home/me/Shop") != dp.project_key("/home/me/shop")


def test_image_key_and_copy_names() -> None:
    image = "sha256:36b42da15077b0ec96da6cd59a5ae212355f77d7ffe26a7de5ec1be2120852e9"
    assert dp.image_key(image) == "36b42da15077" and dp.image_key("") == "unknown"
    assert dp.copy_dir_name(image, []) == "36b42da15077"
    assert dp.copy_dir_name(image, ["36b42da15077"]) == "36b42da15077-2"
    taken = ["36b42da15077", "36b42da15077-2.partial", "other"]
    assert dp.copy_dir_name(image, taken) == "36b42da15077-3"


def manifest(
    name: str, image: str, at: float, *, source: str = "", platform: str = "linux", skipped: int = 0
) -> Manifest:
    roots = (CopiedRoot(SITE, SITE, "0", 10, 1000), CopiedRoot("/opt/libs", "/srv/libs", "1", 1, 5))
    return Manifest(
        "web",
        image,
        "shop-web",
        source=source,
        python="3.12.16",
        platform=platform,
        roots=roots,
        copied_at=at,
        skipped=skipped,
        name=name,
    )


def test_manifest_round_trip_and_validation() -> None:
    m = manifest("aaa", "sha256:aaa", 100.0, source="container shop-web-1", skipped=2)
    back = Manifest.from_json(json.loads(json.dumps(m.to_json())), "aaa")
    assert back == m and back.files == 11 and back.bytes == 1005
    with pytest.raises(PackagesError):
        Manifest.from_json({"version": 99})
    bad = m.to_json()
    bad["roots"][0]["dir"] = "../escape"
    with pytest.raises(PackagesError):
        Manifest.from_json(bad)


def test_project_state_round_trip() -> None:
    s = ProjectState(r"D:\shop", enabled=True, dismissed=True, service="web")
    assert ProjectState.from_json(s.to_json()) == s
    # the old "hinted" flag was set even when nobody saw the hint: it no longer counts
    assert not ProjectState.from_json({"hinted": True}).dismissed
    assert ProjectState.from_json(None) == ProjectState() and not ProjectState().enabled


def test_choose_active() -> None:
    old = manifest("a", "sha256:a", 100.0)
    new = manifest("a-2", "sha256:a", 200.0)
    other = manifest("b", "sha256:b", 300.0)
    assert dp.choose_active([old, new, other], "sha256:a") is new
    assert dp.choose_active([old, new, other]) is other
    assert dp.choose_active([old], "sha256:zzz") is None


def test_prune_plan() -> None:
    now = 10_000.0
    entries = [
        CacheEntry("a", manifest("a", "sha256:a", 100.0)),
        CacheEntry("a-2", manifest("a-2", "sha256:a", 200.0)),  # newer copy of image a
        CacheEntry("b", manifest("b", "sha256:b", 300.0)),
        CacheEntry("c", manifest("c", "sha256:c", 400.0)),
        CacheEntry("broken", None),
        CacheEntry("d.partial", None, mtime=now - 10),  # being written
        CacheEntry("e.partial", None, mtime=now - 7200),  # left by a crash
    ]
    assert sorted(dp.prune_plan(entries, 2, now=now)) == ["a", "a-2", "broken", "e.partial"]
    assert sorted(dp.prune_plan(entries, 2, now=now, protect=["a-2"])) == [
        "a",
        "broken",
        "e.partial",
    ]
    assert sorted(dp.prune_plan(entries, 0, now=now)) == ["a", "a-2", "b", "broken", "e.partial"]
    assert dp.prune_plan(entries[:2], 5, now=now) == ["a"]


# -- using a copy ----------------------------------------------------------------------------
def test_lsp_overlay(tmp_path: Path) -> None:
    m = manifest("a", "sha256:a", 1.0)
    assert dp.lsp_overlay(tmp_path / "a", m) == {
        "basedpyright": {
            "analysis": {"extraPaths": [str(tmp_path / "a" / "0"), str(tmp_path / "a" / "1")]}
        }
    }


def test_local_path(tmp_path: Path) -> None:
    copy = tmp_path / "a"
    m = manifest("a", "sha256:a", 1.0)
    got = dp.local_path(copy, m, f"{SITE}/django/http/response.py")
    assert got == copy / "0" / "django" / "http" / "response.py"
    assert dp.local_path(copy, m, "/srv/libs/x.py") == copy / "1" / "x.py"  # resolved spelling
    assert dp.local_path(copy, m, "/opt/libs/sub/../x.py") == copy / "1" / "x.py"
    assert dp.local_path(copy, m, SITE) == copy / "0"
    assert dp.local_path(copy, m, "/app/catalog/views.py") is None  # project code: not ours
    assert dp.local_path(copy, m, "relative/x.py") is None
    nested = Manifest(
        "web",
        "sha256:a",
        roots=(CopiedRoot("/opt", "/opt", "0"), CopiedRoot("/opt/libs", "/opt/libs", "1")),
    )
    assert dp.local_path(copy, nested, "/opt/libs/x.py") == copy / "1" / "x.py"  # most specific


# -- the hint --------------------------------------------------------------------------------
def test_wants_hint() -> None:
    base = {"has_compose": True, "has_venv": False, "state": ProjectState(), "has_copy": False}
    missing = ["reportAttributeAccessIssue", "reportMissingImports"]
    assert dp.wants_hint(**base, codes=missing)  # type: ignore[arg-type]
    assert dp.wants_hint(**base, codes=["reportMissingModuleSource"])  # type: ignore[arg-type]
    assert not dp.wants_hint(**base, codes=["reportAttributeAccessIssue"])  # type: ignore[arg-type]
    for change in (
        {"has_compose": False},
        {"has_venv": True},  # a local venv: its packages are what the user wants
        {"has_copy": True},
        {"state": ProjectState(dismissed=True)},  # Clear / Stop Offering
        {"state": ProjectState(enabled=True)},
        {"enabled": False},  # docker.python_packages_hint
    ):
        assert not dp.wants_hint(**{**base, **change}, codes=missing)  # type: ignore[arg-type]


# -- the archive -----------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("name", "windows", "expected"),
    [
        ("site-packages", True, ()),
        ("site-packages/django/__init__.py", True, ("django", "__init__.py")),
        ("./site-packages/django/http/", True, ("django", "http")),
        ("site-packages/django/__pycache__/x.cpython-312.pyc", False, None),
        ("site-packages/mod.pyc", False, None),
        ("site-packages/mod.pyo", False, None),
        ("site-packages/../../etc/passwd", False, None),
        ("/etc/passwd", False, None),
        ("site-packages/pkg/nul.txt", True, None),
        ("site-packages/pkg/nul.txt", False, ("pkg", "nul.txt")),
        ("site-packages/pkg/a:b.py", True, None),
        ("site-packages/pkg/trailing.", True, None),
        ("site-packages/pkg/COM1", True, None),
        ("site-packages/pkg/console.py", True, ("pkg", "console.py")),
    ],
)
def test_tar_target(name: str, windows: bool, expected: tuple[str, ...] | None) -> None:
    assert dp.tar_target(name, windows=windows) == expected


# -- describing ------------------------------------------------------------------------------
def test_status_lines(tmp_path: Path) -> None:
    cmd = "Docker: Refresh Container Python Packages"
    assert dp.status_lines(PackagesStatus(), refresh_command=cmd) == [
        f"container packages: not copied — run {cmd}"
    ]
    assert dp.status_lines(PackagesStatus(copying="copying 10 of 50 MB"), refresh_command=cmd) == [
        "container packages: copying 10 of 50 MB"
    ]
    assert dp.status_lines(PackagesStatus(problem="engine down"), refresh_command=cmd) == [
        "container packages: not copied — engine down"
    ]
    m = manifest("36b42da15077", "sha256:36b42da15077beef", 1_700_000_000.0, platform="linux")
    st = PackagesStatus(
        "web",
        m,
        tmp_path / "36b42da15077",
        current_image="sha256:36b42da15077beef",
        host_python="3.13",
        host_platform="Windows",
    )
    lines = dp.status_lines(st, refresh_command=cmd)
    assert lines[0].startswith("container packages: web @ image 36b42da15077, copied ")
    assert "(11 files, 1 kB)" in lines[0] and not st.stale
    assert any('pythonVersion = "3.12"; pythonPlatform = "Linux"' in ln for ln in lines)
    assert lines[-2:] == [
        f"  extraPaths: {tmp_path / '36b42da15077' / '0'}",
        f"  extraPaths: {tmp_path / '36b42da15077' / '1'}",
    ]
    stale = PackagesStatus("web", m, None, current_image="sha256:999999999999aa")
    assert stale.stale
    assert (
        f"stale — the image changed (now 999999999999): run {cmd}"
        in dp.status_lines(stale, refresh_command=cmd)[1]
    )


def test_pane_line() -> None:
    m = manifest("a", "sha256:36b42da15077aa", 1.0)
    assert dp.pane_line(PackagesStatus()).button == dp.COPY_LABEL
    assert "not copied" in dp.pane_line(PackagesStatus()).text
    assert dp.pane_line(PackagesStatus(), unresolved=True).text.startswith("Imports unresolved")
    busy = dp.pane_line(PackagesStatus(copying="web packages 42% (10 files)"))
    assert busy.copying and busy.button == "Cancel Copying" and "42%" in busy.text
    ok = dp.pane_line(PackagesStatus("web", m))
    assert ok.text.startswith("Python packages of web copied ") and "stale" not in ok.text
    assert ok.button == "Refresh Python Packages"
    stale = dp.pane_line(PackagesStatus("web", m, current_image="sha256:999"))
    assert "stale: the image changed" in stale.text
    assert "engine down" in dp.pane_line(PackagesStatus(problem="engine down")).text


def test_removed_message() -> None:
    assert dp.removed_message("web", 53_500_000) == (
        "Removed the copied Python packages of web (53.5 MB); the language server no longer "
        "uses them"
    )
    assert dp.removed_message("", 0).startswith("Removed the copied Python packages (0 kB)")


def test_config_snippet() -> None:
    m = manifest("a", "sha256:a", 1.0)
    assert dp.config_snippet(m, host_python="3.12", host_platform="Linux") == ""
    assert (
        dp.config_snippet(m, host_python="3.13", host_platform="Linux") == 'pythonVersion = "3.12"'
    )
    assert dp.config_snippet(m, host_python="3.12", host_platform="Darwin") == (
        'pythonPlatform = "Linux"'
    )
    assert dp.config_snippet(m, host_platform="Windows") == (  # version unknown: say it
        'pythonVersion = "3.12"; pythonPlatform = "Linux"'
    )


def test_human_size() -> None:
    assert dp.human_size(1500) == "2 kB" and dp.human_size(53_500_000) == "53.5 MB"
    assert dp.human_size(2_500_000_000) == "2.50 GB"
