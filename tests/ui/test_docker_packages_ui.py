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


DIAG = {
    "range": {"start": {"line": 0, "character": 5}, "end": {"line": 0, "character": 11}},
    "message": 'Import "django.http" could not be resolved',
    "severity": 1,
    "code": "reportMissingImports",
    "source": "basedpyright",
}


def test_offer_for_unresolved_imports_stays_in_the_status_field(u3k: Any, env: Env) -> None:
    frame = u3k
    ctl = open_project(frame, env)
    hub = frame.app.lsp
    proj = hub.project(env.root)  # language servers are off in GUI tests: a bare project
    uri = (env.root / "catalog" / "views.py").as_uri()
    proj.docs["x"] = object()
    hub._notify(proj)  # pyright: ignore[reportPrivateUsage]
    proj.store.set(uri, "basedpyright", [DIAG], 1)
    action = frame._status_action  # pyright: ignore[reportPrivateUsage]
    assert action is not None and "click to copy them" in action[0]
    # another message replaces the transient one: the status field keeps offering it
    frame.set_status_message("something else")
    assert frame.ext.status.text("docker_packages") == "⇣ Copy container packages — click"
    assert not env.cache.read_state(env.root).dismissed  # nothing persisted by the offer
    ctl.field_clicked(frame)  # the click on the field starts the copy
    assert pump(lambda: refreshed(ctl, env), timeout=20)
    assert frame.ext.status.text("docker_packages") == ""  # collapsed: copied
    proj.docs.clear()
    hub.release(proj)


def test_offer_for_diagnostics_published_before_the_controller(u3k: Any, env: Env) -> None:
    """A restored session starts basedpyright before the packages controller exists; its
    diagnostics are already in the store and no new event comes: they count anyway."""
    import untitled3000.ui.docker_packages.controller as mod

    frame = u3k
    hub = frame.app.lsp
    old = mod._controllers.pop(frame.app, None)  # pyright: ignore[reportPrivateUsage]
    if old is not None:
        hub.listeners.remove(old._on_lsp_project)  # pyright: ignore[reportPrivateUsage]
    cfg = env.root / ".untitled"
    cfg.mkdir(exist_ok=True)
    (cfg / "project.json").write_text(json.dumps({"docker": {"service": "web"}}), "utf-8")
    proj = hub.project(env.root)
    proj.docs["x"] = object()
    proj.store.set((env.root / "catalog" / "views.py").as_uri(), "basedpyright", [DIAG], 1)
    ctl = mod.controller(frame.app)  # created now, after the diagnostics
    ctl.docker_argv = env.docker_argv()
    frame.open_folder(env.root)
    wait_project(frame)
    assert pump(lambda: (i := ctl.known(env.root)) is not None and i.offer, timeout=10)
    assert pump(lambda: "Copy container packages" in frame.ext.status.text("docker_packages"))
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
    assert pump(lambda: env.cache.read_state(env.root).dismissed, timeout=5)  # no offer again
    assert env.cache.manifests(env.root) == []  # the copies are gone
    assert frame.app.lsp.overlay(env.root, dp.OVERLAY_NAME) is None
    msg = frame.status.GetStatusText(0)
    assert msg.startswith("Removed the copied Python packages of web ("), msg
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
    ctl.field_clicked(frame)  # "click to cancel"
    assert info.job is None and frame.ext.status.text("docker_packages") == ""
    assert pump(lambda: not list(env.cache.project_dir(env.root).glob("*.partial")), timeout=20)
    assert info.active is None


VERSION = json.dumps({"Client": {"Version": "28.4.0"}, "Server": {"Version": "28.4.0"}})


def test_docker_pane_shows_and_copies_the_packages(u3k: Any, env: Env) -> None:
    frame = u3k
    env.responses["version --format json"] = {"stdout": VERSION}
    env.responses["compose version --short"] = {"stdout": "2.39.4\n"}
    env.responses["compose events --json"] = {"lines": ["x"], "delay": 0.2, "forever": True}
    ctl = open_project(frame, env)
    pane_ctl = frame.ext.get("docker")
    pane_ctl.docker_command = env.docker_argv()
    frame.SetSize((1400, 900))
    frame.run_command("docker.toggle_pane")
    st = pane_ctl.current()
    assert pump(lambda: st.ready, timeout=15), st.problem
    pane = pane_ctl.pane
    assert pump(lambda: pane.packages_row.IsShown(), timeout=10)
    assert pane.packages_button.GetLabel() == dp.COPY_LABEL
    assert "not copied" in pane.packages_text.GetLabel()
    pane_ctl.packages_action()  # the button
    assert pump(lambda: refreshed(ctl, env), timeout=20)
    assert pump(lambda: "Python packages of web copied" in pane.packages_text.GetLabel())
    assert pane.packages_button.GetLabel() == "Refresh Python Packages"
    pane_ctl.close()


def test_debugger_opens_the_copy_through_the_real_provider(u3k: Any, env: Env) -> None:
    """``_reveal_frame`` of a library frame debugpy reports for a Windows client
    (``\\usr\\local\\…``, a ``sourceReference``) opens the cached file — the real
    ``docker_sitepackages`` provider, not a stand-in."""
    from untitled3000.services.dap.models import Source, StackFrame

    frame = u3k
    ctl = open_project(frame, env)
    dbg = frame.debug
    lib = "\\" + f"{SITE}/django/http/response.py".lstrip("/").replace("/", "\\")
    seen: list[str] = []

    class Stub:  # the adapter: asked only when no local copy exists
        def source(self, ref: int, path: str | None = None) -> Any:
            import concurrent.futures

            seen.append(path or "")
            f: concurrent.futures.Future[str] = concurrent.futures.Future()
            f.set_result("def x():\n    pass\n")
            return f

    dbg._manager = Stub()  # pyright: ignore[reportPrivateUsage]
    try:
        # no copy yet: read-only from the container, with advice in the Debug Console
        dbg._reveal_frame(StackFrame(1, "f", Source("response.py", lib, 3), 1, 0))
        title = "response.py (container, read-only)"
        assert pump(lambda: any(v.buffer.title == title for v in frame.views()), timeout=5)
        assert seen == [lib]
        assert any("Refresh Container Python Packages" in n for n in dbg._library_notes)
        frame.run_command("docker.refresh_python_packages")
        assert pump(lambda: refreshed(ctl, env), timeout=20)
        copy = ctl.known(env.root).copy_dir / "0" / "django" / "http" / "response.py"
        dbg._reveal_frame(StackFrame(2, "f", Source("response.py", lib, 3), 1, 0))
        assert pump(lambda: frame.find_view(copy) is not None, timeout=5)
        assert seen == [lib]  # the adapter was not asked again
    finally:
        dbg._manager = None  # pyright: ignore[reportPrivateUsage]
