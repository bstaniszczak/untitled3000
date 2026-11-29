"""Container Python packages in a real window, with the fake docker (tests/fake_docker.py)
and a temp copy of the Django sample: the refresh command, the status field, the LSP
overlay and details, asking for the service, image changes (auto refresh / stale), the
one-time hint, clearing, and the ``docker_sitepackages`` lookup for the debugger."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.docker_helpers import IMAGE, NEW_IMAGE, SITE, site_tar
from tests.docker_helpers import DockerSampleEnv as Env
from tests.ui.conftest import pump, wait_project
from untitled3000.core import docker_packages as dp
from untitled3000.core.settings import parse_settings_object


@pytest.fixture
def env(tmp_path: Path) -> Env:
    e = Env(tmp_path)
    e.cache.base = Path(tmp_path / "home" / "cache" / dp.CACHE_DIR_NAME)
    return e


def open_project(frame: Any, env: Env, *, service: str | None = "web") -> Any:
    if service:
        cfg = env.root / ".untitled"
        cfg.mkdir(exist_ok=True)
        (cfg / "project.json").write_text(json.dumps({"docker": {"service": service}}), "utf-8")
    ctl = frame.ext.get("docker_sitepackages").get()  # the app-wide controller
    ctl.docker_argv = env.docker_argv()
    frame.open_folder(env.root)
    wait_project(frame)
    assert pump(lambda: (i := ctl.known(env.root)) is not None and i.loaded, timeout=10)
    return ctl


def refreshed(ctl: Any, env: Env, image: str = IMAGE) -> bool:
    info = ctl.known(env.root)
    return (
        info is not None
        and info.job is None
        and info.active is not None
        and (info.active.image_id == image)
    )


def test_refresh_points_basedpyright_at_the_copy(u3k: Any, env: Env) -> None:
    frame = u3k
    ctl = open_project(frame, env)
    assert ctl.cache.base == env.cache.base  # U3K_HOME/cache, never the user's cache
    assert frame.app.lsp.overlay(env.root, dp.OVERLAY_NAME) is None  # nothing before consent
    texts: list[str] = []
    orig = frame.ext.status.set

    def spy(name: str, text: str) -> None:
        if name == "docker_packages":
            texts.append(text)
        orig(name, text)

    frame.ext.status.set = spy
    frame.run_command("docker.refresh_python_packages")
    assert pump(lambda: refreshed(ctl, env), timeout=20)
    assert any(t.startswith("⇣ web") and t.endswith("click to cancel") for t in texts)
    assert frame.ext.status.text("docker_packages") == ""  # collapsed again
    info = ctl.known(env.root)
    copy = info.copy_dir
    assert copy == env.cache.project_dir(env.root) / "36b42da15077"
    assert frame.app.lsp.overlay(env.root, dp.OVERLAY_NAME) == {
        "basedpyright": {"analysis": {"extraPaths": [str(copy / "0")]}}
    }
    assert info.state.enabled and info.state.service == "web"
    assert pump(lambda: env.cache.read_state(env.root).enabled, timeout=5)  # persisted
    lines = ctl.detail_lines(env.root)
    assert lines[0].startswith("container packages: web @ image 36b42da15077, copied ")
    assert any(ln.startswith("  extraPaths: ") for ln in lines)
    assert any("cache folder:" in ln for ln in lines)
    # the debugger's lookup
    target = ctl.local_path(f"{SITE}/django/http/response.py")
    assert target == copy / "0" / "django" / "http" / "response.py" and target.is_file()
    assert ctl.local_path(f"{SITE}/django/http/__pycache__/x.pyc") is None
    assert ctl.local_path("/app/catalog/views.py") is None
    assert ctl.path_mappings(env.root) == [(SITE, copy / "0")]
    # the debugger's contract: frame.ext.get("docker_sitepackages").local_source(root, path)
    svc = frame.ext.get("docker_sitepackages")
    assert svc.local_source(env.root, f"{SITE}/django/http/response.py") == target
    assert svc.local_source(None, f"{SITE}/django/http/response.py") == target
    assert svc.local_source(env.root, "/usr/lib/python3.12/os.py") is None
    # the LSP status menu offers the refresh
    assert ("Refresh Container Python Packages", "docker.refresh_python_packages") in (
        frame.lsp.status_menu()
    )


def test_project_json_service_is_picked_up_at_once(u3k: Any, env: Env) -> None:
    frame = u3k
    ctl = open_project(frame, env, service="web")
    info = ctl.known(env.root)
    assert info.configured_service == "web"
    cfg = env.root / ".untitled" / "project.json"
    cfg.write_text(json.dumps({"docker": {"service": "worker"}}), "utf-8")
    frame.app.on_file_saved(cfg)
    assert pump(lambda: info.configured_service == "worker", timeout=10)
    assert info.config.service == "worker" and info.has_compose


def test_asks_for_the_service_and_remembers_it(u3k: Any, env: Env) -> None:
    frame = u3k
    ctl = open_project(frame, env, service=None)  # web and worker both build an image
    picked: list[list[str]] = []

    def fake_show(items: Any, on_select: Any, **_kw: Any) -> None:
        picked.append([it.text for it in items])
        on_select(items[0])

    frame.quick_panel().show = fake_show
    frame.run_command("docker.refresh_python_packages")
    assert pump(lambda: refreshed(ctl, env), timeout=20)
    assert picked == [["web", "worker"]]
    assert pump(lambda: env.cache.read_state(env.root).service == "web", timeout=5)


def test_a_new_image_is_copied_by_itself(u3k: Any, env: Env) -> None:
    frame = u3k
    ctl = open_project(frame, env)
    frame.run_command("docker.refresh_python_packages")
    assert pump(lambda: refreshed(ctl, env), timeout=20)
    env.set_image(NEW_IMAGE)  # rebuilt
    ctl.docker_argv = env.docker_argv()
    ctl.image_changed(env.root)
    assert pump(lambda: refreshed(ctl, env, NEW_IMAGE), timeout=20)
    assert ctl.known(env.root).copy_dir.name == "9f00ba11aa22"
    # back to the old image: its copy is still cached (keep = 2) and used without copying
    env.set_image(IMAGE)
    ctl.docker_argv = env.docker_argv()
    calls = len(env.calls())
    ctl.image_changed(env.root)
    assert pump(lambda: refreshed(ctl, env, IMAGE), timeout=20)
    assert not any(c[0] == "cp" for c in env.calls()[calls:])


def test_stale_without_auto_refresh(u3k: Any, env: Env) -> None:
    frame = u3k
    ctl = open_project(frame, env)
    frame.run_command("docker.refresh_python_packages")
    assert pump(lambda: refreshed(ctl, env), timeout=20)
    frame.app.settings.set_layer(
        "user", parse_settings_object({"docker": {"python_packages_auto_refresh": False}})
    )
    env.set_image(NEW_IMAGE)
    ctl.docker_argv = env.docker_argv()
    ctl.image_changed(env.root)
    info = ctl.known(env.root)
    assert pump(lambda: info.current_image == NEW_IMAGE, timeout=20)
    pump(lambda: False, timeout=0.3)
    assert info.active.image_id == IMAGE  # still the old copy
    lines = ctl.detail_lines(env.root)
    assert any("stale — the image changed (now 9f00ba11aa22)" in ln for ln in lines)
    assert "stale" in frame._status_action[0]  # pyright: ignore[reportPrivateUsage]


def test_hint_once_for_unresolved_imports(u3k: Any, env: Env) -> None:
    frame = u3k
    ctl = open_project(frame, env)
    hub = frame.app.lsp
    proj = hub.project(env.root)  # language servers are off in GUI tests: a bare project
    uri = (env.root / "catalog" / "views.py").as_uri()
    proj.docs["x"] = object()
    hub._notify(proj)  # pyright: ignore[reportPrivateUsage]
    diag = {
        "range": {"start": {"line": 0, "character": 5}, "end": {"line": 0, "character": 11}},
        "message": 'Import "django.http" could not be resolved',
        "severity": 1,
        "code": "reportMissingImports",
        "source": "basedpyright",
    }
    proj.store.set(uri, "basedpyright", [diag], 1)
    action = frame._status_action  # pyright: ignore[reportPrivateUsage]
    assert action is not None and "click to copy them" in action[0]
    assert pump(lambda: env.cache.read_state(env.root).hinted, timeout=5)
    frame.set_status_message("")
    proj.store.set(uri, "basedpyright", [dict(diag, message="again")], 2)
    assert frame._status_action is None  # pyright: ignore[reportPrivateUsage]  # once only
    action[1]()  # the click starts the copy
    assert pump(lambda: refreshed(ctl, env), timeout=20)
    proj.docs.clear()
    hub.release(proj)


def test_no_hint_with_a_local_venv(u3k: Any, env: Env) -> None:
    (env.root / ".venv").mkdir()
    (env.root / ".venv" / "pyvenv.cfg").write_text("home = x\n", "utf-8")
    frame = u3k
    ctl = open_project(frame, env)
    assert ctl.known(env.root).has_venv
    hub = frame.app.lsp
    proj = hub.project(env.root)
    proj.docs["x"] = object()
    hub._notify(proj)  # pyright: ignore[reportPrivateUsage]
    diag = {
        "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 1}},
        "message": "x",
        "code": "reportMissingImports",
    }
    proj.store.set((env.root / "a.py").as_uri(), "basedpyright", [diag], 1)
    assert frame._status_action is None  # pyright: ignore[reportPrivateUsage]
    proj.docs.clear()
    hub.release(proj)


def test_clear_and_cancel(u3k: Any, env: Env) -> None:
    frame = u3k
    ctl = open_project(frame, env)
    frame.run_command("docker.refresh_python_packages")
    assert pump(lambda: refreshed(ctl, env), timeout=20)
    frame.run_command("docker.clear_python_packages")
    info = ctl.known(env.root)
    assert pump(lambda: info.active is None, timeout=10)
    assert not env.cache.project_dir(env.root).exists()
    assert frame.app.lsp.overlay(env.root, dp.OVERLAY_NAME) is None
    # a slow copy, cancelled from the status field
    big = {f"pkg/m{i}.py": b"x" * 2000 for i in range(400)}
    site_tar(env.tar, extra=big)
    env.responses[f"cp tmp123:{SITE} -"] = {
        "stdout_file": str(env.tar),
        "chunk": 4096,
        "delay": 0.01,
    }
    ctl.docker_argv = env.docker_argv()
    frame.run_command("docker.refresh_python_packages")
    assert pump(lambda: "packages" in frame.ext.status.text("docker_packages"), timeout=20)
    frame.run_command("docker.cancel_python_packages")
    assert info.job is None and frame.ext.status.text("docker_packages") == ""
    assert pump(lambda: not list(env.cache.project_dir(env.root).glob("*.partial")), timeout=20)
    assert info.active is None
