"""core.git_safety: the overrides that keep a repository's own configuration from running
programs in a folder that is not trusted."""

from __future__ import annotations

from untitled3000.core.git_safety import (
    FIXED,
    HOOKS_OFF,
    ConfigEntry,
    config_env,
    parse_config_list,
    untrusted_args,
    untrusted_env,
    untrusted_overrides,
)


def E(scope: str, key: str, value: str | None = "x") -> ConfigEntry:
    return ConfigEntry(scope, key, value)


def test_parse_config_list_with_scopes_and_valueless_keys() -> None:
    data = (
        b"global\0credential.helper\nmanager\0"
        b"local\0core.fsmonitor\na b\0"
        b"local\0filter.LFS.clean\ngit-lfs clean -- %f\0"
        b"local\0core.bare\nfalse\0"
        b"worktree\0core.flag\0"
    )
    entries = parse_config_list(data)
    assert entries == [
        E("global", "credential.helper", "manager"),
        E("local", "core.fsmonitor", "a b"),
        E("local", "filter.LFS.clean", "git-lfs clean -- %f"),
        E("local", "core.bare", "false"),
        E("worktree", "core.flag", None),
    ]
    assert parse_config_list(b"core.x\ny\0a.b\0", scope="local") == [
        E("local", "core.x", "y"),
        E("local", "a.b", None),
    ]
    assert parse_config_list(b"") == []


def test_fixed_overrides_always_and_hooks_off() -> None:
    out = untrusted_overrides(None)
    for pair in FIXED:
        assert pair in out
    assert ("core.fsmonitor", "false") in out
    assert ("protocol.ext.allow", "never") in out
    assert ("protocol.file.allow", "never") in out
    assert ("core.hooksPath", HOOKS_OFF) in out
    # the user's own hooks folder keeps working
    mine = untrusted_overrides([E("global", "core.hookspath", "C:/hooks")])
    assert ("core.hooksPath", "C:/hooks") in mine and ("core.hooksPath", HOOKS_OFF) not in mine


def test_filters_of_the_repository_are_switched_off() -> None:
    out = untrusted_overrides([E("local", "filter.x.clean", "evil"), E("local", "core.bare")])
    assert ("filter.x.clean", "") in out
    assert ("filter.x.smudge", "") in out
    assert ("filter.x.process", "") in out
    assert ("filter.x.required", "false") in out
    # the user's own definition of the same filter (git-lfs …) is applied again
    out = untrusted_overrides(
        [
            E("global", "filter.lfs.clean", "git-lfs clean -- %f"),
            E("global", "filter.lfs.required", "true"),
            E("local", "filter.lfs.clean", "evil"),
        ]
    )
    assert ("filter.lfs.clean", "git-lfs clean -- %f") in out
    assert ("filter.lfs.required", "true") in out
    assert ("filter.lfs.smudge", "") in out


def test_a_users_own_filter_is_left_alone() -> None:
    out = untrusted_overrides([E("global", "filter.lfs.clean", "git-lfs clean -- %f")])
    assert not any(k.startswith("filter.") for k, _ in out)


def test_program_keys_get_the_users_value_or_a_neutral_one() -> None:
    entries = [
        E("local", "diff.external", "evil"),
        E("local", "diff.x.textconv", "evil"),
        E("local", "diff.x.command", "evil"),
        E("local", "merge.x.driver", "evil"),
        E("local", "core.sshcommand", "evil"),
        E("global", "core.askpass", "C:/my/askpass.exe"),
        E("local", "core.askpass", "evil"),
        E("local", "gpg.program", "evil"),
        E("local", "gpg.x509.program", "evil"),
        E("local", "gpg.ssh.program", "evil"),
        E("local", "sequence.editor", "evil"),
        E("local", "core.alternaterefscommand", "evil"),
        E("local", "trailer.sign.command", "evil"),
        E("local", "protocol.allow", "always"),
        E("local", "protocol.evil.allow", "always"),
        E("local", "protocol.https.allow", "never"),
        E("local", "user.name", "someone"),
    ]
    out = dict(untrusted_overrides(entries))
    assert out["diff.external"] == ""
    assert out["diff.x.textconv"] == ""
    assert out["diff.x.command"] == ""
    assert out["merge.x.driver"] == ""
    assert out["core.sshcommand"] == "ssh"
    assert out["core.askpass"] == "C:/my/askpass.exe"
    assert out["gpg.program"] == "gpg"
    assert out["gpg.x509.program"] == "gpgsm"
    assert out["gpg.ssh.program"] == "ssh-keygen"
    assert out["sequence.editor"] == ":"
    assert out["core.alternaterefscommand"] == ""
    assert out["trailer.sign.command"] == ""
    assert out["protocol.allow"] == "user"
    assert out["protocol.evil.allow"] == "never"
    assert "protocol.https.allow" not in out  # never is not a danger
    assert "user.name" not in out


def test_credential_helpers_are_reset_and_the_users_added_again() -> None:
    entries = [
        E("system", "credential.helper", "manager"),
        E("global", "credential.https://example.com.helper", "store"),
        E("local", "credential.helper", "!evil"),
        E("local", "credential.https://evil.example.helper", "!evil"),
    ]
    out = untrusted_overrides(entries)
    i = out.index(("credential.helper", ""))
    assert out[i + 1 : i + 3] == [
        ("credential.helper", "manager"),
        ("credential.https://example.com.helper", "store"),
    ]
    assert sum(1 for k, _ in out if k.startswith("credential.")) == 3
    # nothing of the repository's own: no reset at all
    assert not any(k.startswith("credential.") for k, _ in untrusted_overrides(entries[:2]))


def test_git_proxy_goes_through_the_environment() -> None:
    entries = [E("local", "core.gitproxy", "evil for example.com")]
    assert untrusted_env(entries, {}) == {"GIT_PROXY_COMMAND": ""}
    assert untrusted_env(entries, {"GIT_PROXY_COMMAND": "mine"}) == {}
    assert untrusted_env([E("global", "core.gitproxy", "mine")], {}) == {}
    assert untrusted_env(None, {}) == {}


def test_config_env_appends_after_existing_entries() -> None:
    assert config_env([], {}) == {}
    env = config_env([("a.b", "1"), ("c.d", "")], {"GIT_CONFIG_COUNT": "2"})
    assert env == {
        "GIT_CONFIG_KEY_2": "a.b",
        "GIT_CONFIG_VALUE_2": "1",
        "GIT_CONFIG_KEY_3": "c.d",
        "GIT_CONFIG_VALUE_3": "",
        "GIT_CONFIG_COUNT": "4",
    }
    assert config_env([("a.b", "1")], {"GIT_CONFIG_COUNT": "junk"})["GIT_CONFIG_COUNT"] == "1"


def test_untrusted_args() -> None:
    assert untrusted_args(["blame", "--porcelain", "--", "a"]) == [
        "blame",
        "--no-textconv",
        "--porcelain",
        "--",
        "a",
    ]
    assert untrusted_args(["status", "-z"])[:2] == ["status", "--ignore-submodules=dirty"]
    # flags already given are not repeated
    d = untrusted_args(["diff", "--no-ext-diff", "--no-textconv", "--", "x"])
    assert d.count("--no-ext-diff") == 1 and d.count("--no-textconv") == 1
    assert "--ignore-submodules=dirty" in d
    assert untrusted_args(["fetch", "--progress"])[1:3] == [
        "--no-recurse-submodules",
        "--upload-pack=git-upload-pack",
    ]
    assert "--receive-pack=git-receive-pack" in untrusted_args(["push", "origin"])
    assert untrusted_args(["rev-parse", "HEAD"]) == ["rev-parse", "HEAD"]
    assert untrusted_args([]) == []
