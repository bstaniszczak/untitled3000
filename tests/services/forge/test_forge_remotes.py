"""Provider detection from remote URLs, hosts settings, settings parsing, suggestions."""

from __future__ import annotations

import pytest

from untitled3000.services.forge import parse_suggestions, settings_from
from untitled3000.services.forge.config import ForgeSettings
from untitled3000.services.forge.models import LineEdit, Suggestion
from untitled3000.services.forge.remotes import (
    RemoteUrl,
    detect_repo,
    normalize_host,
    parse_remote_url,
    provider_for_host,
)
from untitled3000.services.forge.suggestions import (
    apply_line_edit,
    suggestion_edit,
    suggestion_range,
)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/acme/widgets.git", RemoteUrl("github.com", "acme/widgets", "https")),
        ("https://github.com/acme/widgets", RemoteUrl("github.com", "acme/widgets", "https")),
        ("https://github.com/acme/widgets/", RemoteUrl("github.com", "acme/widgets", "https")),
        (
            "https://user:secret@GitHub.com/acme/widgets.git",
            RemoteUrl("github.com", "acme/widgets", "https"),
        ),
        ("git@github.com:acme/widgets.git", RemoteUrl("github.com", "acme/widgets", "ssh")),
        ("github.com:acme/widgets", RemoteUrl("github.com", "acme/widgets", "ssh")),
        (
            "ssh://git@ssh.github.com:443/acme/widgets.git",
            RemoteUrl("ssh.github.com", "acme/widgets", "ssh", 443),
        ),
        (
            "git+ssh://git@gitlab.com/acme/tools/widgets.git",
            RemoteUrl("gitlab.com", "acme/tools/widgets", "ssh"),
        ),
        (
            "git@gitlab.example.com:group/sub/deeper/project.git",
            RemoteUrl("gitlab.example.com", "group/sub/deeper/project", "ssh"),
        ),
        (
            "https://gitlab.example.com:8443/group/project.git",
            RemoteUrl("gitlab.example.com", "group/project", "https", 8443),
        ),
        ("git://github.com/acme/widgets", RemoteUrl("github.com", "acme/widgets", "git")),
    ],
)
def test_parse_remote_url_forms(url: str, expected: RemoteUrl) -> None:
    assert parse_remote_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "",
        "C:/repos/widgets",
        "C:\\repos\\widgets",
        "/srv/git/widgets.git",
        "file:///srv/git/widgets.git",
        "\\\\server\\share\\widgets",
        "../widgets",
        "https://github.com/onlyowner",
        "ftp://github.com/acme/widgets",
    ],
)
def test_parse_remote_url_rejects_local_paths(url: str) -> None:
    assert parse_remote_url(url) is None


def test_web_host_keeps_https_port() -> None:
    u = parse_remote_url("https://gitlab.example.com:8443/g/p.git")
    assert u is not None and u.web_host == "gitlab.example.com:8443"
    s = parse_remote_url("ssh://git@gitlab.example.com:2222/g/p.git")
    assert s is not None and s.web_host == "gitlab.example.com"


def test_provider_for_host() -> None:
    assert provider_for_host("github.com") == "github"
    assert provider_for_host("ssh.github.com") == "github"
    assert provider_for_host("gitlab.com") == "gitlab"
    assert provider_for_host("code.corp.example") is None
    assert provider_for_host("code.corp.example", gitlab_hosts=["code.corp.example"]) == "gitlab"
    assert (
        provider_for_host("ghe.corp.example", github_hosts=["https://ghe.corp.example/"])
        == "github"
    )
    assert provider_for_host("gitlab.corp.example") == "gitlab"  # heuristic
    assert provider_for_host("gitlab.corp.example", guess=False) is None
    assert provider_for_host("github.corp.example") == "github"
    assert provider_for_host("gitlab.example.com:8443", gitlab_hosts=["gitlab.example.com"])


def test_normalize_host() -> None:
    assert normalize_host(" GitLab.Example.com ") == "gitlab.example.com"
    assert normalize_host("https://git.example.com:8443/") == "git.example.com:8443"
    assert normalize_host("https://git.example.com:443") == "git.example.com"
    assert normalize_host("") == ""


def test_detect_prefers_branch_remote_then_origin() -> None:
    remotes = [
        ("fork", "git@github.com:me/widgets.git"),
        ("origin", "https://github.com/acme/widgets.git"),
        ("upstream", "https://github.com/upstream/widgets.git"),
    ]
    ref = detect_repo(remotes)
    assert ref is not None and (ref.remote, ref.path, ref.provider) == (
        "origin",
        "acme/widgets",
        "github",
    )
    ref = detect_repo(remotes, preferred="upstream")
    assert ref is not None and ref.path == "upstream/widgets"
    ref = detect_repo([("a", "C:/local/repo"), ("b", "git@gitlab.com:g/s/p.git")])
    assert ref is not None and ref.remote == "b" and ref.provider == "gitlab"
    assert ref.path == "g/s/p" and ref.owner == "g/s" and ref.name == "p"
    assert ref.project_id == "g%2Fs%2Fp"
    assert detect_repo([("origin", "https://example.org/a/b.git")]) is None
    # GitHub paths are exactly owner/repo
    assert detect_repo([("origin", "https://github.com/a/b/c.git")]) is None


def test_detect_hosts_and_aliases() -> None:
    ref = detect_repo([("origin", "ssh://git@ssh.github.com:443/acme/widgets.git")])
    assert ref is not None and ref.host == "github.com" and ref.gh_repo == "acme/widgets"
    ref = detect_repo(
        [("origin", "git@ghe.corp.example:team/app.git")], github_hosts=["ghe.corp.example"]
    )
    assert (
        ref is not None and ref.provider == "github" and ref.gh_repo == "ghe.corp.example/team/app"
    )
    ref = detect_repo(
        [("origin", "https://code.corp.example:8443/g/p.git")],
        gitlab_hosts=["code.corp.example:8443"],
    )
    assert ref is not None and ref.provider == "gitlab" and ref.host == "code.corp.example:8443"


def test_settings_from() -> None:
    values = {
        "forge.enabled": False,
        "forge.gh_path": "C:/bin/gh.exe",
        "forge.github_hosts": ["ghe.example.com", " "],
        "forge.gitlab_hosts": "not a list",
        "forge.refresh_seconds": -1,
        "forge.list_limit": 0,
    }
    s = settings_from(lambda k, d: values.get(k, d))
    assert s == ForgeSettings(
        enabled=False,
        gh_path="C:/bin/gh.exe",
        github_hosts=("ghe.example.com",),
        gitlab_hosts=(),
        refresh_seconds=120,
        list_limit=30,
    )
    assert settings_from(lambda k, d: d) == ForgeSettings()


def test_default_settings_file_matches_dataclass() -> None:
    from untitled3000.core.jsonc import loads
    from untitled3000.core.paths import package_data_dir

    data = loads((package_data_dir() / "default_settings.jsonc").read_text(encoding="utf-8"))
    forge = data["forge"]
    s = settings_from(lambda k, d: forge.get(k.split(".", 1)[1], d))
    assert s == ForgeSettings()
    # the rest of the section belongs to the UI (ui/forge/bridge.py), not to the service
    ui_keys = {"status_bar", "threads_in_editor", "show_resolved_threads"}
    assert set(forge) == set(ForgeSettings.__dataclass_fields__) | ui_keys


# ----------------------------------------------------------------------------- suggestions


def test_parse_github_and_gitlab_suggestions() -> None:
    body = (
        "Use a constant:\n\n```suggestion\nLIMIT = 10\nuse(LIMIT)\n```\n\n"
        "and\n````suggestion\n```\ncode\n```\n````\n"
        "GitLab:\n```suggestion:-2+1\nx\n```\n"
        "Delete:\n```suggestion\n```\n"
        "Not one:\n```python\nprint()\n```\n"
    )
    assert parse_suggestions(body) == (
        Suggestion("LIMIT = 10\nuse(LIMIT)"),
        Suggestion("```\ncode\n```"),
        Suggestion("x", 2, 1),
        Suggestion(""),
    )
    assert parse_suggestions("```suggestion\nunterminated") == ()
    assert parse_suggestions("no code") == ()
    assert parse_suggestions("~~~suggestion\r\nA\r\n~~~\r\n") == (Suggestion("A"),)


def test_suggestion_ranges_and_edits() -> None:
    assert suggestion_range(Suggestion("x"), None, 5) == (5, 5)
    assert suggestion_range(Suggestion("x"), 3, 5) == (3, 5)
    assert suggestion_range(Suggestion("x", 2, 1), None, 5) == (3, 6)
    assert suggestion_range(Suggestion("x", 9, 0), None, 5) == (1, 5)
    e = suggestion_edit("a.py", Suggestion("A\nB"), 2, 3)
    assert e == LineEdit("a.py", 2, 3, ("A", "B"))
    assert e.text == "A\nB\n"
    assert apply_line_edit(["1", "2", "3", "4"], e) == ["1", "A", "B", "4"]
    d = suggestion_edit("a.py", Suggestion(""), None, 2)
    assert d.lines == () and d.text == ""
    assert apply_line_edit(["1", "2", "3"], d) == ["1", "3"]
    clamped = suggestion_edit("a.py", Suggestion("x", 0, 5), None, 2, line_count=3)
    assert (clamped.start, clamped.end) == (2, 3)


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        ("https://user:s3cret@github.com/o/r.git", "https://user:***@github.com/o/r.git"),
        ("https://ghp_abc123@github.com/o/r", "https://***@github.com/o/r"),
        (
            "http://x-access-token:t@git.example.com/o/r",
            "http://x-access-token:***@git.example.com/o/r",
        ),
        ("ssh://git@github.com/o/r.git", "ssh://git@github.com/o/r.git"),
        ("ssh://me:pw@host/o/r", "ssh://me:***@host/o/r"),
        ("git@github.com:o/r.git", "git@github.com:o/r.git"),
        ("D:/repos/r.git", "D:/repos/r.git"),
        ("a https://t@h/x and https://u:p@h/y", "a https://***@h/x and https://u:***@h/y"),
    ],
)
def test_redact_url_hides_credentials(url: str, shown: str) -> None:
    from untitled3000.services.forge.remotes import redact_url

    assert redact_url(url) == shown


def test_credentials_of_remotes_stay_out_of_refs_and_errors() -> None:
    from untitled3000.services.forge.errors import NoForgeRemote

    ref = detect_repo([("origin", "https://me:tok@github.com/o/r.git")])
    assert ref is not None and "tok" not in ref.url and ref.url.startswith("https://")
    err = NoForgeRemote(["origin https://me:tok@example.org/o/r.git"])
    assert "tok" not in str(err) and "tok" not in "".join(err.remotes)
