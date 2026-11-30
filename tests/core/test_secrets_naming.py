"""Plugin secrets: names, keys, values and the index (``core/secrets_naming.py``); the
language-neutral cases are in ``tests/vectors/secrets/``."""

from __future__ import annotations

import pytest

from untitled3000.core import secrets_naming as sn


def test_names_per_store() -> None:
    n = sn.secret_name("sql_client", "Prod.Password")
    assert n == sn.SecretName("sql_client", "prod.password")
    assert n.target == "untitled3000/plugin/sql_client/prod.password"
    assert (n.service, n.account) == ("untitled3000", "plugin/sql_client/prod.password")
    assert n.attributes == {"plugin": "sql_client", "key": "prod.password"}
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


def test_value_bytes() -> None:
    assert sn.value_bytes("zażółć") == "zażółć".encode()
    assert sn.value_bytes("") == b""


def test_index_round_trip() -> None:
    index = sn.parse_index(None)
    index = sn.index_add(index, sn.secret_name("jira", "token"))
    index = sn.index_add(index, sn.secret_name("jira", "Other"))
    data = sn.dump_index(index)
    assert data == {"version": 1, "plugins": {"jira": ["other", "token"]}}
    assert sn.parse_index(data) == index
    assert sn.index_remove(index, sn.secret_name("jira", "TOKEN")) == {"jira": ["other"]}
    assert sn.index_drop_plugin(index, "jira") == {}
