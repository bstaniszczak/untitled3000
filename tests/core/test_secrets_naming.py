"""Plugin secrets: names, keys, values and the index (``core/secrets_naming.py``); the
language-neutral cases are in ``tests/vectors/secrets/``."""

from __future__ import annotations

import pytest

from untitled3000.core import secrets_naming as sn


def test_names_per_store() -> None:
    n = sn.secret_name("sql_client", "Prod.Password")
    assert n == sn.SecretName("sql_client", "Prod.Password")  # case-sensitive, as given
    assert n.target == "untitled3000/plugin/sql_client/^prod.^password"
    assert n.windows_user == "plugin/sql_client/^prod.^password"
    assert (n.service, n.account) == ("untitled3000", "plugin/sql_client/Prod.Password")
    assert n.attributes == {"plugin": "sql_client", "key": "Prod.Password"}
    assert sn.secret_name("sql_client", "prod.password") != n
    assert tuple(n.attributes) == sn.ATTRIBUTES


@pytest.mark.parametrize(
    ("plugin", "key", "code"),
    [
        ("p", "", "empty_key"),
        ("p", "a b", "bad_key"),
        ("p", "k" * 129, "key_too_long"),
        ("p", None, "key_not_a_string"),
        ("P", "k", "bad_plugin"),
    ],
)
def test_bad_names(plugin: str, key: object, code: str) -> None:
    with pytest.raises(sn.SecretNameError) as e:
        sn.secret_name(plugin, key)
    assert e.value.code == code
    assert isinstance(e.value, ValueError)


def test_value_errors_never_contain_the_value() -> None:
    secret = "s3cr3t-" + "x" * 3000
    for value in (secret, "s3cr3t\x00", "s3cr3t\ud800"):
        with pytest.raises(sn.SecretNameError) as e:
            sn.value_bytes(value)
        assert "s3cr3t" not in str(e.value)
        assert "s3cr3t" not in repr(e.value)
    assert sn.check_value("a\ud800") == "value_not_utf8"


@pytest.mark.parametrize(
    ("key", "encoded"),
    [("prod", "prod"), ("Prod", "^prod"), ("ABC", "^a^b^c"), ("Db1:X@y.Z-_", "^db1:^x@y.^z-_")],
)
def test_windows_key_round_trip(key: str, encoded: str) -> None:
    assert sn.windows_key(key) == encoded
    assert sn.from_windows_key(encoded) == key


def test_windows_keys_never_collide() -> None:
    # Windows compares names case-insensitively: the encoded keys must differ even then
    keys = ["a", "A", "aB", "Ab", "AB", "ab", "a1", "A1"]
    assert len({sn.windows_key(k).casefold() for k in keys}) == len(keys)
    for bad in ("^", "^A", "^1", "a^"):
        with pytest.raises(ValueError):
            sn.from_windows_key(bad)


def test_value_bytes() -> None:
    assert sn.value_bytes("zażółć") == "zażółć".encode()
    assert sn.value_bytes("") == b""


def test_index_round_trip() -> None:
    index = sn.parse_index(None)
    index = sn.index_add(index, sn.secret_name("jira", "token"))
    index = sn.index_add(index, sn.secret_name("jira", "Other"))
    index = sn.index_add(index, sn.secret_name("jira", "Token"))
    data = sn.dump_index(index)
    assert data == {"version": 1, "plugins": {"jira": ["Other", "Token", "token"]}}
    assert sn.parse_index(data) == index
    assert sn.index_remove(index, sn.secret_name("jira", "TOKEN")) == index
    assert sn.index_remove(index, sn.secret_name("jira", "Token")) == {"jira": ["Other", "token"]}
    assert sn.index_drop_plugin(index, "jira") == {}
