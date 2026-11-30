"""A fake OS credential store for plugin-secret tests (``platform/secrets.py``'s
``SecretStore``): a dict, a switch to make it unavailable, failures on demand and the
thread of every call (the store must never be called on the GUI / loop thread)."""

from __future__ import annotations

import threading

from untitled3000.core.secrets_naming import SecretName, value_bytes
from untitled3000.platform.secrets import SecretStoreError


class FakeStore:
    display_name = "Fake Keychain"

    def __init__(self, *, unavailable: str | None = None) -> None:
        self.items: dict[tuple[str, str], str] = {}  # (service, account) -> value
        self.unavailable = unavailable
        self.fail: BaseException | None = None  # raised by the next get / set / delete
        self.threads: set[int] = set()
        self.calls: list[str] = []
        self.probes = 0

    def _enter(self, what: str) -> None:
        self.threads.add(threading.get_ident())
        self.calls.append(what)
        if self.unavailable is not None:
            raise SecretStoreError(self.unavailable)
        if self.fail is not None:
            e, self.fail = self.fail, None
            raise e

    def probe(self) -> str | None:
        self.probes += 1
        return self.unavailable

    def get(self, name: SecretName) -> str | None:
        self._enter("get")
        return self.items.get((name.service, name.account))

    def set(self, name: SecretName, value: str) -> None:
        self._enter("set")
        value_bytes(value)
        self.items[(name.service, name.account)] = value

    def delete(self, name: SecretName) -> bool:
        self._enter("delete")
        return self.items.pop((name.service, name.account), None) is not None
