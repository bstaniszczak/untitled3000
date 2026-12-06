from __future__ import annotations

import codecs

import pytest

from untitled3000.core.wsl import decode_wsl_output, parse_distro_list

# what `wsl.exe -l -q` printed on Windows 11 26200 / WSL 3.0.1 (UTF-16LE, no BOM, CRLF)
OBSERVED = "Ubuntu-22.04\r\ndocker-desktop\r\n".encode("utf-16-le")


@pytest.mark.parametrize(
    "data",
    [
        OBSERVED,
        codecs.BOM_UTF16_LE + OBSERVED,
        b"Ubuntu-22.04\r\ndocker-desktop\r\n",  # WSL_UTF8=1
        codecs.BOM_UTF8 + b"Ubuntu-22.04\ndocker-desktop\n",
        "Ubuntu-22.04\r\n\r\n  \r\ndocker-desktop".encode("utf-16-le"),  # blank lines, no EOL
        OBSERVED + b"\x00",  # odd trailing byte
    ],
)
def test_parse_distro_list_encodings(data: bytes) -> None:
    assert parse_distro_list(data) == ["Ubuntu-22.04"]
    assert parse_distro_list(data, include=["Docker-Desktop"]) == ["Ubuntu-22.04", "docker-desktop"]


def test_parse_distro_list_skips_internal_and_duplicates() -> None:
    text = "Debian\r\ndocker-desktop-data\r\nrancher-desktop\r\nUbuntu\r\ndebian\r\n"
    assert parse_distro_list(text.encode("utf-16-le")) == ["Debian", "Ubuntu"]


def test_parse_distro_list_empty() -> None:
    assert parse_distro_list(b"") == []
    assert parse_distro_list("\r\n".encode("utf-16-le")) == []


def test_decode_non_ascii_names() -> None:
    name = "Zażółć-Linux"
    assert decode_wsl_output(f"{name}\r\n".encode("utf-16-le")).strip() == name
    assert decode_wsl_output(f"{name}\n".encode()).strip() == name


def test_git_trust_env_only_for_wsl_paths(monkeypatch) -> None:
    from untitled3000.core import wsl

    monkeypatch.setattr(wsl, "TRUST_WSL_REPOSITORIES", True)
    root = r"\\wsl.localhost\Ubuntu-22.04\home\me\proj"
    env = wsl.git_trust_env(r"\\wsl$\Ubuntu-22.04\home\me\proj\sub", root=root)
    # only the trusted folder (and what is below it), never the whole distribution
    assert env == {
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "safe.directory",
        "GIT_CONFIG_VALUE_0": "//wsl.localhost/Ubuntu-22.04/home/me/proj",
        "GIT_CONFIG_KEY_1": "safe.directory",
        "GIT_CONFIG_VALUE_1": "//wsl.localhost/Ubuntu-22.04/home/me/proj/*",
    }
    # not trusted: git's own ownership check stays on
    assert wsl.git_trust_env(r"\\wsl$\Ubuntu-22.04\home\me\proj") == {}
    # a trusted distribution root
    whole = wsl.git_trust_env(r"\\wsl.localhost\Debian\x", root="//wsl.localhost/Debian/")
    assert whole["GIT_CONFIG_COUNT"] == "1"
    assert whole["GIT_CONFIG_VALUE_0"] == "//wsl.localhost/Debian/*"
    # a folder of another distribution does not count
    assert wsl.git_trust_env(r"\\wsl.localhost\Debian\x", root=root) == {}
    assert wsl.git_trust_env(r"D:\untitled", root=r"D:\untitled") == {}
    assert wsl.git_trust_env(None, root=root) == {}
    # existing command-scope entries are kept: ours are appended
    more = wsl.git_trust_env(
        r"\\wsl.localhost\Debian\x", {"GIT_CONFIG_COUNT": "2"}, root=r"\\wsl.localhost\Debian\x"
    )
    assert more["GIT_CONFIG_COUNT"] == "4" and more["GIT_CONFIG_KEY_2"] == "safe.directory"
    monkeypatch.setattr(wsl, "TRUST_WSL_REPOSITORIES", False)
    assert wsl.git_trust_env(r"\\wsl.localhost\Ubuntu-22.04\x", root=root) == {}


def test_git_share_env_turns_file_modes_off_on_wsl_paths_only() -> None:
    from untitled3000.core import wsl

    assert wsl.git_share_env(r"\\wsl.localhost\Ubuntu-22.04\home\me\proj") == {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.fileMode",
        "GIT_CONFIG_VALUE_0": "false",
    }
    more = wsl.git_share_env(r"\\wsl$\Debian\x", {"GIT_CONFIG_COUNT": "2"})
    assert more == {
        "GIT_CONFIG_COUNT": "3",
        "GIT_CONFIG_KEY_2": "core.fileMode",
        "GIT_CONFIG_VALUE_2": "false",
    }
    assert wsl.git_share_env(r"D:\untitled") == {}
    assert wsl.git_share_env(None) == {}
