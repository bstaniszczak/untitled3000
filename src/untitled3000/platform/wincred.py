"""Windows Credential Manager (``advapi32``) for plugin secrets — see ``platform/secrets.py``.

One *generic* credential per key (``CRED_TYPE_GENERIC``, ``CRED_PERSIST_LOCAL_MACHINE``:
kept across logons on this computer, not roamed): target name
``untitled3000/plugin/<plugin>/<win key>``, user name ``plugin/<plugin>/<win key>``, the value as
UTF-8 bytes in ``CredentialBlob`` (at most ``CRED_MAX_CREDENTIAL_BLOB_SIZE`` = 2560 bytes —
the same limit ``core/secrets_naming.py`` applies everywhere). They show up in *Control
Panel → Credential Manager → Windows Credentials → Generic Credentials*.

Memory: ``CredReadW`` allocates the credential, ``CredFree`` releases it (always, in a
``finally``); the blob we pass to ``CredWriteW`` is our own buffer, zeroed after the call.
Target names compare case-insensitively, while keys are case-sensitive: the names carry
the key encoded by ``core/secrets_naming.windows_key`` (``Prod`` → ``^prod``). Import only
on Windows.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from functools import cache
from typing import Any

from untitled3000.core.secrets_naming import SecretName, SecretNameError, value_bytes
from untitled3000.platform.secrets import SecretStoreError

CRED_TYPE_GENERIC = 1
CRED_TYPE_MAXIMUM = 7  # CredGetSessionTypes: one entry per credential type
CRED_PERSIST_NONE = 0
CRED_PERSIST_LOCAL_MACHINE = 2
CRED_MAX_CREDENTIAL_BLOB_SIZE = 5 * 512
ERROR_NOT_FOUND = 1168


class CREDENTIALW(ctypes.Structure):
    """``wincred.h`` ``CREDENTIALW`` (80 bytes on 64-bit Windows, 52 on 32-bit)."""

    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),  # PCREDENTIAL_ATTRIBUTEW (we use none)
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


PCREDENTIALW = ctypes.POINTER(CREDENTIALW)


@cache
def _advapi32() -> Any:
    lib = ctypes.WinDLL("advapi32", use_last_error=True)
    lib.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(PCREDENTIALW),
    ]
    lib.CredReadW.restype = wintypes.BOOL
    lib.CredWriteW.argtypes = [PCREDENTIALW, wintypes.DWORD]
    lib.CredWriteW.restype = wintypes.BOOL
    lib.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    lib.CredDeleteW.restype = wintypes.BOOL
    lib.CredFree.argtypes = [ctypes.c_void_p]
    lib.CredFree.restype = None
    lib.CredGetSessionTypes.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    lib.CredGetSessionTypes.restype = wintypes.BOOL
    return lib


def _failure(what: str, name: SecretName, err: int) -> SecretStoreError:
    text = ctypes.FormatError(err).strip() or "unknown error"
    return SecretStoreError(
        f"Credential Manager could not {what} {name.target!r}: {text} (error {err})"
    )


class CredentialManager:
    display_name = "Windows Credential Manager"

    def probe(self) -> str | None:
        try:
            lib = _advapi32()
        except OSError as e:
            return f"advapi32 cannot be loaded ({e})"
        persist = (wintypes.DWORD * CRED_TYPE_MAXIMUM)()
        if (
            lib.CredGetSessionTypes(CRED_TYPE_MAXIMUM, persist)
            and persist[CRED_TYPE_GENERIC] < CRED_PERSIST_LOCAL_MACHINE
        ):
            return "Credential Manager cannot keep credentials in this logon session"
        return None

    def get(self, name: SecretName) -> str | None:
        lib = _advapi32()
        cred = PCREDENTIALW()
        if not lib.CredReadW(name.target, CRED_TYPE_GENERIC, 0, ctypes.byref(cred)):
            err = ctypes.get_last_error()
            if err == ERROR_NOT_FOUND:
                return None
            raise _failure("read", name, err)
        try:
            c = cred.contents
            data = (
                ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize)
                if c.CredentialBlob
                else b""
            )
        finally:
            lib.CredFree(cred)
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            raise SecretStoreError(f"{name.target!r} does not hold UTF-8 text") from None

    def set(self, name: SecretName, value: str) -> None:
        lib = _advapi32()
        try:
            blob = value_bytes(value)
        except SecretNameError as e:
            raise SecretStoreError(str(e)) from None
        buf = (ctypes.c_ubyte * max(len(blob), 1)).from_buffer_copy(blob.ljust(1, b"\0"))
        cred = CREDENTIALW()
        cred.Type = CRED_TYPE_GENERIC
        cred.TargetName = name.target
        cred.Comment = name.label
        cred.CredentialBlobSize = len(blob)
        cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
        cred.Persist = CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = name.windows_user
        try:
            ok = lib.CredWriteW(ctypes.byref(cred), 0)
            err = ctypes.get_last_error()
        finally:
            ctypes.memset(buf, 0, ctypes.sizeof(buf))
        if not ok:
            raise _failure("save", name, err)

    def delete(self, name: SecretName) -> bool:
        lib = _advapi32()
        if lib.CredDeleteW(name.target, CRED_TYPE_GENERIC, 0):
            return True
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return False
        raise _failure("delete", name, err)

    def __repr__(self) -> str:
        return "<CredentialManager>"
