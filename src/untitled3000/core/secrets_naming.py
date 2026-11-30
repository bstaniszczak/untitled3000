"""Plugin secrets (Plugin API 1.2.0 ``ctx.secrets``): how a plugin's key maps to the names
of the OS credential stores, what keys and values are allowed, and the index of saved key
names. Pure logic; the stores themselves live in ``untitled3000/platform/`` (``secrets.py``).

**Names** — every plugin sees only its own keys. Keys are **case-sensitive** on every OS
(``Token`` and ``token`` are two secrets) and stored as:

* Windows (Credential Manager, ``CRED_TYPE_GENERIC``): target name
  ``untitled3000/plugin/<plugin>/<win key>``, user name ``plugin/<plugin>/<win key>``.
  Credential Manager compares target names case-insensitively, so the key is encoded
  (:func:`windows_key`): every upper-case letter becomes ``^`` + the lower-case letter
  (``Prod`` → ``^prod``, ``ABC`` → ``^a^b^c``). ``^`` is not an allowed key character, so
  the encoding is unambiguous and reversible (:func:`from_windows_key`), and it keeps the
  names readable in Credential Manager;
* macOS (Keychain, generic password): service ``untitled3000``, account
  ``plugin/<plugin>/<key>`` — the key as given (``SecItem*`` matching is case-sensitive
  unless ``kSecMatchCaseInsensitive`` is set, which we never do);
* Linux (Secret Service via libsecret): schema ``org.untitled3000.Secret`` with the string
  attributes ``plugin`` and ``key`` — the key as given (the Secret Service spec matches
  attribute values "via case-sensitive string equality").

Every store also gets a human-readable label (:attr:`SecretName.label`).

**Keys** — 1 to :data:`MAX_KEY_LENGTH` characters: ASCII letters, digits and ``_ . - @ :``,
starting with a letter or digit (``password``, ``jira.token``, ``db:prod``,
``me@example.com``). **Values** — a string of at most :data:`MAX_VALUE_BYTES` bytes in
UTF-8 (Windows Credential Manager's limit, applied everywhere so a plugin behaves the same
on every OS), no NUL character (libsecret passes C strings).

**Index** — the stores cannot be enumerated reliably on every OS, so the editor keeps the
*names* (never values) of the keys it saved in ``plugin-secrets.json`` in the user data
folder: ``{"version": 1, "plugins": {"<plugin>": ["<key>", …]}}`` (keys sorted, plugins
without keys left out). It is used to forget a plugin's secrets (on uninstall, or *Plugins:
Forget Saved Secrets…*).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from untitled3000.core.plugin_manifest import NAME_RE

SERVICE = "untitled3000"
SCHEMA = "org.untitled3000.Secret"
ATTRIBUTES = ("plugin", "key")  # the libsecret schema's string attributes
MAX_KEY_LENGTH = 128
MAX_VALUE_BYTES = 2560  # CRED_MAX_CREDENTIAL_BLOB_SIZE (5 * 512)
INDEX_VERSION = 1

_KEY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@:-]*")

type Index = dict[str, list[str]]

#: error code → message (the message never contains a secret value)
MESSAGES: dict[str, str] = {
    "bad_plugin": "not a plugin name",
    "key_not_a_string": "a secret's key must be a str",
    "empty_key": "a secret's key must not be empty",
    "key_too_long": f"a secret's key is at most {MAX_KEY_LENGTH} characters",
    "bad_key": (
        "a secret's key may contain ASCII letters, digits and _ . - @ : "
        "and must start with a letter or digit"
    ),
    "value_not_a_string": "a secret's value must be a str",
    "value_too_long": f"a secret's value is at most {MAX_VALUE_BYTES} bytes in UTF-8",
    "value_has_nul": "a secret's value must not contain a NUL character",
    "value_not_utf8": "a secret's value must be encodable as UTF-8",
}


class SecretNameError(ValueError):
    """A bad plugin name, key or value; ``code`` is one of :data:`MESSAGES`."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        super().__init__(MESSAGES[code] + (f" ({detail})" if detail else ""))


@dataclass(frozen=True, slots=True)
class SecretName:
    """Where one key of one plugin lives in each store (build it with :func:`secret_name`)."""

    plugin: str
    key: str  # exactly as the plugin gave it (case-sensitive)

    @property
    def service(self) -> str:
        """macOS ``kSecAttrService``."""
        return SERVICE

    @property
    def account(self) -> str:
        """macOS ``kSecAttrAccount`` (the key as given)."""
        return f"plugin/{self.plugin}/{self.key}"

    @property
    def windows_user(self) -> str:
        """The Windows credential's user name (the key encoded by :func:`windows_key`)."""
        return f"plugin/{self.plugin}/{windows_key(self.key)}"

    @property
    def target(self) -> str:
        """The Windows credential's target name (the key encoded by :func:`windows_key`)."""
        return f"{SERVICE}/{self.windows_user}"

    @property
    def attributes(self) -> dict[str, str]:
        """The libsecret schema's attributes."""
        return {"plugin": self.plugin, "key": self.key}

    @property
    def label(self) -> str:
        """What the OS's keychain manager shows."""
        return f"Untitled 3000 plugin {self.plugin}: {self.key}"


def check_plugin(plugin: object) -> str | None:
    """None, or the error code ``bad_plugin``."""
    return None if isinstance(plugin, str) and NAME_RE.match(plugin) else "bad_plugin"


def check_key(key: object) -> str | None:
    """None (allowed), or an error code."""
    if not isinstance(key, str):
        return "key_not_a_string"
    if not key:
        return "empty_key"
    if len(key) > MAX_KEY_LENGTH:
        return "key_too_long"
    if _KEY_RE.fullmatch(key) is None:
        return "bad_key"
    return None


WINDOWS_ESCAPE = "^"  # not an allowed key character: the encoding is unambiguous


def windows_key(key: str) -> str:
    """``key`` for Windows' case-insensitive credential names: each ASCII upper-case
    letter becomes ``^`` + its lower-case letter (``Prod`` → ``^prod``)."""
    return "".join(WINDOWS_ESCAPE + c.lower() if "A" <= c <= "Z" else c for c in key)


def from_windows_key(encoded: str) -> str:
    """The key :func:`windows_key` encoded (``^prod`` → ``Prod``); ValueError for a ``^``
    not followed by a lower-case ASCII letter."""
    out: list[str] = []
    it = iter(encoded)
    for c in it:
        if c == WINDOWS_ESCAPE:
            nxt = next(it, "")
            if not "a" <= nxt <= "z":
                raise ValueError(f"not an encoded key: {encoded!r}")
            out.append(nxt.upper())
        else:
            out.append(c)
    return "".join(out)


def secret_name(plugin: object, key: object) -> SecretName:
    """The store names of ``plugin``'s ``key``; :class:`SecretNameError` when either is bad."""
    code = check_plugin(plugin) or check_key(key)
    if code is not None:
        raise SecretNameError(code, repr(key) if code == "bad_key" else "")
    assert isinstance(plugin, str) and isinstance(key, str)
    return SecretName(plugin, key)


def check_value(value: object) -> str | None:
    """None (allowed), or an error code — never mentions the value itself."""
    if not isinstance(value, str):
        return "value_not_a_string"
    if "\x00" in value:
        return "value_has_nul"
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        return "value_not_utf8"
    return "value_too_long" if size > MAX_VALUE_BYTES else None


def value_bytes(value: object) -> bytes:
    """``value`` in UTF-8; :class:`SecretNameError` when it may not be stored."""
    code = check_value(value)
    if code is not None:
        raise SecretNameError(code)
    assert isinstance(value, str)
    return value.encode("utf-8")


# -- the index of saved key names -----------------------------------------------------------
def parse_index(data: object) -> Index:
    """The index from ``plugin-secrets.json``'s parsed content: anything malformed (wrong
    version, bad plugin names or keys) is left out; keys are kept exactly (case-sensitive),
    de-duplicated and sorted (by code point: upper case first)."""
    if not isinstance(data, Mapping) or data.get("version") != INDEX_VERSION:
        return {}
    plugins = data.get("plugins")
    if not isinstance(plugins, Mapping):
        return {}
    out: Index = {}
    for plugin, keys in plugins.items():
        if check_plugin(plugin) is not None or not isinstance(keys, list):
            continue
        good = sorted({k for k in keys if check_key(k) is None})
        if good:
            out[plugin] = good
    return dict(sorted(out.items()))


def index_add(index: Mapping[str, list[str]], name: SecretName) -> Index:
    """A new index with ``name``'s key listed for its plugin."""
    out = {p: list(k) for p, k in index.items()}
    keys = set(out.get(name.plugin, ()))
    keys.add(name.key)
    out[name.plugin] = sorted(keys)
    return dict(sorted(out.items()))


def index_remove(index: Mapping[str, list[str]], name: SecretName) -> Index:
    """A new index without ``name``'s key (a plugin left without keys is dropped)."""
    out = {p: [k for k in keys if p != name.plugin or k != name.key] for p, keys in index.items()}
    return {p: k for p, k in sorted(out.items()) if k}


def index_drop_plugin(index: Mapping[str, list[str]], plugin: str) -> Index:
    """A new index without ``plugin``."""
    return {p: list(k) for p, k in sorted(index.items()) if p != plugin}


def dump_index(index: Mapping[str, list[str]]) -> dict[str, Any]:
    """What ``plugin-secrets.json`` contains."""
    return {"version": INDEX_VERSION, "plugins": {p: list(k) for p, k in sorted(index.items())}}
