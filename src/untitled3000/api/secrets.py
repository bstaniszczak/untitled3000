"""Secrets (Plugin API 1.2.0): passwords and tokens in the **OS credential store** — never
in settings, files or logs. Reach it as :attr:`untitled3000.api.PluginContext.secrets`.

Where the values live: Windows Credential Manager, the macOS Keychain, or the Secret
Service on Linux (GNOME Keyring, KWallet …, through libsecret). Each plugin sees only its
own keys. Without a usable store (a Linux session without a keyring daemon, WSLg …) values
are kept **in memory for the session** only, and the editor warns the user once.

Every method is a coroutine: the store is called in a worker thread (the OS may show an
unlock prompt), so ``await`` them from a coroutine — e.g. one started with
:meth:`~untitled3000.api.PluginContext.run_async` — never block the GUI thread::

    async def connect() -> None:
        password = await ctx.secrets.get("db.prod") or await ctx.secrets.prompt(
            "db.prod", "Password for the production database"
        )
        if password is None:
            return  # the user cancelled
        ...

    ctx.run_async(connect())
"""

from __future__ import annotations

import abc

__all__ = ["Secrets", "SecretsError"]


class SecretsError(RuntimeError):
    """The OS credential store refused or failed — the user did not unlock the keychain,
    no permission, the store's service stopped. The message says why; it never contains a
    secret. Added in API 1.2.0."""


class Secrets(abc.ABC):
    """A plugin's secrets (:attr:`~untitled3000.api.PluginContext.secrets`). Added in API
    1.2.0.

    **Keys**: 1 to 128 characters — ASCII letters, digits and ``_ . - @ :``, starting with a
    letter or digit (``"password"``, ``"jira.token"``, ``"db:prod"``). They are
    **case-insensitive** (``"Token"`` and ``"token"`` are one secret, as Windows compares
    them). A bad key raises ``ValueError``.

    **Values**: a ``str`` of at most 2560 bytes in UTF-8 (the Windows limit, applied on every
    OS) without NUL characters; anything else (a non-``str`` too) raises ``ValueError``.

    Store failures raise :class:`SecretsError`. Values never appear in the editor's logs,
    the Plugins log, exceptions or ``repr`` — keep it that way in your own code.
    """

    @property
    @abc.abstractmethod
    def available(self) -> bool:
        """True when values go to the OS store; False when they are kept in memory for this
        session only. Exact once the editor has checked the store (it starts checking when a
        plugin first touches ``ctx.secrets``, and every method awaits the check); before
        that it says whether the store's library is there."""

    @abc.abstractmethod
    async def get(self, key: str) -> str | None:
        """The value of ``key``: one entered in :meth:`prompt` without *Remember* this
        session, else the stored one; None when there is none."""

    @abc.abstractmethod
    async def set(self, key: str, value: str) -> None:
        """Store ``value`` for ``key`` (replacing an older one) in the OS store — or in
        memory for the session when no store is available."""

    @abc.abstractmethod
    async def delete(self, key: str) -> bool:
        """Forget ``key`` (in the store and in memory); False when there was nothing."""

    @abc.abstractmethod
    async def prompt(
        self, key: str, title: str, *, message: str = "", remember: bool = True
    ) -> str | None:
        """Ask the user for ``key``'s value in a password dialog: ``title`` (e.g. "Password
        for prod"), an optional ``message`` above the masked text field, and the check box
        *Remember in the system keychain* (initially ``remember``; disabled without a
        store). Always asks — call :meth:`get` first to use a saved value.

        OK with *Remember* stores the value like :meth:`set`; without it the value is kept
        in memory for this session (``get`` returns it until the editor quits) and a value
        stored earlier is deleted. Returns the value entered (``""`` is possible), or None
        when the user cancelled (nothing changes then) or the plugin stopped meanwhile."""
