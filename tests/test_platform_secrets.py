"""The OS credential stores (``platform/secrets.py`` + ``wincred`` / ``mackeychain`` /
``libsecret``).

Always: the ctypes struct layouts and which store each OS gets. **The real store** only
when opted in with ``U3K_REAL_SECRETS=1`` (CI; never by default on a developer's machine):
each test uses a unique throwaway key of the plugin ``u3k_selftest`` and deletes it
afterwards. When the OS has no usable store (Linux without a Secret Service) those tests
are skipped — or fail with ``U3K_REAL_SECRETS=require``.
"""

from __future__ import annotations

import ctypes
import os
import sys
import uuid
from collections.abc import Iterator

import pytest

from untitled3000.core.secrets_naming import MAX_VALUE_BYTES, SecretName, secret_name
from untitled3000.platform.secrets import (
    SecretStore,
    SecretStoreError,
    UnavailableStore,
    native_store,
)

REAL = os.environ.get("U3K_REAL_SECRETS", "")
BITS64 = ctypes.sizeof(ctypes.c_void_p) == 8


def test_native_store_per_os() -> None:
    store = native_store()
    expected = {
        "win32": "CredentialManager",
        "darwin": "Keychain",
    }.get(sys.platform, "LibSecret" if sys.platform.startswith("linux") else "UnavailableStore")
    assert type(store).__name__ == expected
    assert store.display_name


def test_unavailable_store() -> None:
    store = UnavailableStore("nothing here")
    name = secret_name("p", "k")
    assert store.probe() == "nothing here"
    for call in (lambda: store.get(name), lambda: store.set(name, "v"), lambda: store.delete(name)):
        with pytest.raises(SecretStoreError, match="nothing here"):
            call()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows structures")
def test_credentialw_layout() -> None:
    from untitled3000.platform import wincred

    size = ctypes.sizeof(wincred.CREDENTIALW)
    assert size == (80 if BITS64 else 52)
    offsets = {
        f[0]: getattr(wincred.CREDENTIALW, f[0]).offset for f in wincred.CREDENTIALW._fields_
    }
    if BITS64:
        assert offsets["LastWritten"] == 24
        assert offsets["CredentialBlobSize"] == 32
        assert offsets["CredentialBlob"] == 40
        assert offsets["Persist"] == 48
        assert offsets["UserName"] == 72
    assert wincred.CRED_MAX_CREDENTIAL_BLOB_SIZE == MAX_VALUE_BYTES


def test_secret_schema_layout() -> None:
    from untitled3000.platform import libsecret

    # name, flags, 32 * {name, type}, reserved int, 7 pointers (secret-schema.h)
    if BITS64:
        assert ctypes.sizeof(libsecret.SecretSchemaAttribute) == 16
        assert libsecret.SecretSchema.attributes.offset == 16
        assert ctypes.sizeof(libsecret.SecretSchema) == 592
        assert ctypes.sizeof(libsecret.GError) == 16
    else:
        assert ctypes.sizeof(libsecret.SecretSchema) == 296


# -- the real store (opt-in) ---------------------------------------------------------------------
real = pytest.mark.skipif(not REAL, reason="real credential store: set U3K_REAL_SECRETS=1")


@pytest.fixture
def store() -> SecretStore:
    s = native_store()
    reason = s.probe()
    if reason is not None:
        if REAL == "require":
            pytest.fail(f"no usable credential store: {reason}")
        pytest.skip(f"no usable credential store: {reason}")
    return s


@pytest.fixture
def name(store: SecretStore) -> Iterator[SecretName]:
    n = secret_name("u3k_selftest", f"t-{uuid.uuid4().hex}")
    try:
        yield n
    finally:
        store.delete(n)


@real
def test_real_round_trip(store: SecretStore, name: SecretName) -> None:
    assert store.get(name) is None
    store.set(name, "zażółć gęślą jaźń 🔑\nline 2")
    assert store.get(name) == "zażółć gęślą jaźń 🔑\nline 2"
    store.set(name, "replaced")  # update in place
    assert store.get(name) == "replaced"
    assert store.delete(name) is True
    assert store.delete(name) is False
    assert store.get(name) is None


@real
def test_real_limits(store: SecretStore, name: SecretName) -> None:
    store.set(name, "")
    assert store.get(name) == ""
    biggest = "ą" * (MAX_VALUE_BYTES // 2)
    store.set(name, biggest)
    assert store.get(name) == biggest
    with pytest.raises(SecretStoreError, match="2560 bytes") as e:
        store.set(name, biggest + "x")
    assert "ą" not in str(e.value)
    assert store.get(name) == biggest  # unchanged


@real
def test_real_keys_are_separate(store: SecretStore, name: SecretName) -> None:
    other = secret_name("u3k_selftest", name.key + "-other")
    try:
        store.set(name, "one")
        store.set(other, "two")
        assert (store.get(name), store.get(other)) == ("one", "two")
    finally:
        store.delete(other)


@real
def test_real_keys_are_case_sensitive(store: SecretStore, name: SecretName) -> None:
    """``Key`` and ``key`` are two entries — on Windows too, whose credential names compare
    case-insensitively (the upper-case letters are encoded: ``^key``)."""
    upper = secret_name("u3k_selftest", name.key[0].upper() + name.key[1:])
    assert upper.key != name.key and upper.key.lower() == name.key
    try:
        store.set(name, "lower")
        assert store.get(upper) is None
        store.set(upper, "upper")
        assert (store.get(name), store.get(upper)) == ("lower", "upper")
        assert store.delete(upper) is True
        assert store.get(name) == "lower"
    finally:
        store.delete(upper)
