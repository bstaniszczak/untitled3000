"""The OS credential store behind one interface (Plugin API 1.2.0 ``ctx.secrets``).

* Windows: Credential Manager (``advapi32`` ``CredWriteW`` / ``CredReadW`` /
  ``CredDeleteW``) — ``platform/wincred.py``;
* macOS: the Keychain (Security.framework ``SecItem*`` on generic passwords) —
  ``platform/mackeychain.py``;
* Linux: the Secret Service through libsecret (``libsecret-1.so.0``; GNOME Keyring,
  KWallet …) — ``platform/libsecret.py``. Without the library or a Secret Service on the
  session bus (headless, WSLg, a bare window manager) the store is *unavailable*.

All own ctypes calls — no ``keyring`` package, and never a command line tool (``security``
would put the secret into a process's arguments).

**Every call blocks** (macOS and Linux may show the OS's unlock prompt): the editor makes
them in a worker thread, never on the GUI thread. Names come from
``core/secrets_naming.py`` (:class:`~untitled3000.core.secrets_naming.SecretName`).

**Secrets never leak**: :class:`SecretStoreError` messages name the operation, the key and
the OS's error code, never the value, and the stores raise them without chaining the
original exception (``from None``) so a traceback cannot show it either.
"""

from __future__ import annotations

import sys
from typing import Protocol

from untitled3000.core.secrets_naming import SecretName


class SecretStoreError(RuntimeError):
    """The OS store refused or failed (a locked keychain the user did not unlock, no
    permission …). The message never contains a secret."""


class SecretStore(Protocol):
    #: what the user knows it as ("Windows Credential Manager", "macOS Keychain" …)
    display_name: str

    def probe(self) -> str | None:
        """None when the store can be used, else why not (blocking; may start the OS's
        keyring service)."""
        ...

    def get(self, name: SecretName) -> str | None:
        """The stored value, None when there is none."""
        ...

    def set(self, name: SecretName, value: str) -> None:
        """Create or replace the value (checked with
        :func:`~untitled3000.core.secrets_naming.value_bytes` first)."""
        ...

    def delete(self, name: SecretName) -> bool:
        """Remove the value; False when there was none."""
        ...


class UnavailableStore:
    """A platform without a store we know: every call fails, :meth:`probe` says why."""

    display_name = "no credential store"

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def probe(self) -> str | None:
        return self.reason

    def get(self, name: SecretName) -> str | None:
        raise SecretStoreError(self.reason)

    def set(self, name: SecretName, value: str) -> None:
        raise SecretStoreError(self.reason)

    def delete(self, name: SecretName) -> bool:
        raise SecretStoreError(self.reason)

    def __repr__(self) -> str:
        return f"<UnavailableStore {self.reason!r}>"


def native_store() -> SecretStore:
    """This OS's store (nothing is loaded or called yet: :meth:`SecretStore.probe` does)."""
    if sys.platform == "win32":
        from untitled3000.platform.wincred import CredentialManager

        return CredentialManager()
    if sys.platform == "darwin":
        from untitled3000.platform.mackeychain import Keychain

        return Keychain()
    if sys.platform.startswith("linux"):
        from untitled3000.platform.libsecret import LibSecret

        return LibSecret()
    return UnavailableStore(f"no credential store support on {sys.platform}")
