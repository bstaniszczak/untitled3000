"""gh / glab for repositories inside WSL: mode selection (pure) and a fake ``glab`` inside a
real distribution (``wsl_integration``, skipped without one)."""

from __future__ import annotations

import asyncio
import json
import textwrap
from collections.abc import Iterator

import pytest
from tests.wsl_helpers import WslDir, need_distro, sh, temp_dir

from untitled3000.services.forge import ForgeService, ForgeSettings, settings_from
from untitled3000.services.forge.errors import ForgeToolNotFound
from untitled3000.services.forge.runner import ForgeCli
from untitled3000.services.wsl import ProbeResult, WslPrograms

UNC = "\\\\wsl.localhost\\Ubuntu\\home\\me\\proj"


def run[T](coro: asyncio.Future[T] | object) -> T:
    return asyncio.run(coro)  # type: ignore[arg-type]


def programs(ok: bool, tool: str = "glab") -> WslPrograms:
    p = WslPrograms(wsl="C:\\nowhere\\wsl.exe")
    p.remember(ProbeResult("Ubuntu", tool, ok, "glab 1.0" if ok else "glab is not installed"))
    return p


def test_modes_and_binding() -> None:
    cli = ForgeCli("glab", wsl_mode="inside", wsl=programs(True))
    assert run(cli.wsl_target(UNC)) == ("Ubuntu", "/home/me/proj")
    bound = cli.at(UNC)
    assert bound.root == UNC and cli.root is None
    assert bound.log is cli.log
    # settings changes reach the bound copies
    cli.set_wsl_mode("windows")
    assert bound.wsl_mode == "windows"
    assert run(bound.wsl_target(UNC)) is None
    assert run(cli.wsl_target("C:\\work\\proj")) is None


def test_explicit_argv_never_goes_inside() -> None:
    cli = ForgeCli("glab", argv=["python", "fake.py"], wsl_mode="inside", wsl=programs(True))
    assert run(cli.at(UNC).wsl_target(UNC)) is None


def test_missing_cli_inside_falls_back_once() -> None:
    notices: list[str] = []
    cli = ForgeCli("glab", wsl_mode="inside", wsl=programs(False), on_notice=notices.append)
    bound = cli.at(UNC)
    assert run(bound.wsl_target(UNC)) is None
    assert run(bound.wsl_target(UNC)) is None
    assert len(notices) == 1
    assert "glab is not installed" in notices[0] and "forge.glab_wsl_mode" in notices[0]


def test_settings_defaults() -> None:
    s = ForgeSettings()
    assert (s.gh_wsl_mode, s.glab_wsl_mode) == ("windows", "inside")
    bad = settings_from(lambda k, d: "nope" if k.endswith("_wsl_mode") else d)
    assert (bad.gh_wsl_mode, bad.glab_wsl_mode) == ("windows", "inside")
    svc = ForgeService(ForgeSettings(gh_wsl_mode="inside", glab_wsl_mode="windows"))
    assert (svc.gh.wsl_mode, svc.glab.wsl_mode) == ("inside", "windows")
    svc.update_settings(ForgeSettings())
    assert (svc.gh.wsl_mode, svc.glab.wsl_mode) == ("windows", "inside")


# --------------------------------------------------------------------- real WSL, fake glab

FAKE_GLAB = textwrap.dedent(
    """\
    #!/usr/bin/env python3
    import json, os, sys
    args = sys.argv[1:]
    if args == ["--version"]:
        print("glab 9.9.9 (fake)")
    elif args[:2] == ["auth", "status"]:
        print("gitlab.com")
        print("  \\u2713 Logged in to gitlab.com as alice (/fake/config.yml)", file=sys.stderr)
    else:
        data = sys.stdin.buffer.read() if "-" in args else b""
        env = {k: os.environ.get(k) for k in ("NO_COLOR", "GLAB_NO_PROMPT", "PAGER", "GH_REPO")}
        json.dump({"args": args, "cwd": os.getcwd(), "env": env,
                   "stdin": data.decode("utf-8"), "tty": os.isatty(0)}, sys.stdout)
    """
)


@pytest.fixture
def fake_dir() -> Iterator[WslDir]:
    with temp_dir(need_distro()) as d:
        if d.sh("command -v python3", check=False).returncode != 0:
            pytest.skip("python3 not in the distribution")
        sh(
            d.distro,
            'cd "$1" && mkdir -p bin "repo dir" && cat > bin/glab && chmod +x bin/glab',
            d.linux,
            input=FAKE_GLAB.encode(),
        )
        yield d


@pytest.mark.wsl_integration
def test_glab_runs_inside_the_distribution(fake_dir: WslDir) -> None:
    env = {"PATH": f"{fake_dir.linux}/bin:/usr/bin:/bin"}
    cli = ForgeCli("glab", wsl_mode="inside", wsl_env=env, wsl=WslPrograms())
    root = fake_dir.path("repo dir")
    bound = cli.at(root)
    run(bound.check_available())
    body = {"title": 'zażółć "quoted"', "n": 1}
    out = run(bound.api("projects/1/merge_requests", method="POST", body=body))
    assert out["args"][:3] == ["api", "--method", "POST"]
    assert out["args"][-2:] == ["--input", "-"]
    assert json.loads(out["stdin"]) == body
    assert out["cwd"] == f"{fake_dir.linux}/repo dir"
    assert out["env"] == {"NO_COLOR": "1", "GLAB_NO_PROMPT": "1", "PAGER": "cat", "GH_REPO": None}
    assert out["tty"] is False
    rec = cli.log.entries()[-1]
    assert rec.wsl == (fake_dir.distro, f"{fake_dir.linux}/repo dir")
    assert rec.command_line.startswith(
        f"wsl.exe -d {fake_dir.distro} --cd '{fake_dir.linux}/repo dir' glab api --method POST"
    )
    auth = run(bound.auth_status("gitlab.com"))
    assert auth.logged_in and auth.user == "alice"


@pytest.mark.wsl_integration
def test_glab_missing_inside_falls_back_to_windows(fake_dir: WslDir) -> None:
    notices: list[str] = []
    cli = ForgeCli(
        "glab",
        str(fake_dir.unc / "no-such-glab.exe"),  # and no Windows glab either
        wsl_mode="inside",
        wsl_env={"PATH": "/nonexistent"},
        wsl=WslPrograms(),
        on_notice=notices.append,
    )
    with pytest.raises(ForgeToolNotFound):
        run(cli.at(fake_dir.path("repo dir")).check_available())
    assert len(notices) == 1 and "not installed" in notices[0]
