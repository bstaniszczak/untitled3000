"""Which settings a plugin may write and inspect (Plugin API ``Settings.set`` / ``unset`` /
``inspect``), the pure decisions — the GUI side (``ui/plugins/host_services.py``) asks
these before anything is written.

* **Its own settings** (``<plugin>.<name>…``, or a short key without a dot): exactly the
  rules of API 1.3.0 (:func:`~untitled3000.core.plugin_host.setting_path`) — any key of its
  namespace, any JSON value, every scope.
* **Any other setting** needs the permission ``"settings.write_any"``
  (:mod:`untitled3000.core.plugin_permissions`); without it the key is refused as before
  (``ValueError``, now naming the permission). With it (:func:`setting_target`):

  - the key must be a setting of the schema (:mod:`untitled3000.core.settings_schema`:
    the editor's settings and the contributing plugins'), written as its ``key`` — no new
    keys, no key inside a setting (``lsp.servers.ruff`` — write ``lsp.servers`` whole), no
    namespace (``editor``), no per-syntax section (``syntax.python.…``, not in API 1.6);
  - the value's JSON type must be the default's (:func:`check_value`): any number for an
    ``integer`` / ``number`` default, the extra types the settings check accepts
    (``claude.enabled``: also true / false; ``files.watch.force_polling``: also a list),
    anything when the default is ``null``; ``null`` itself only then (``unset`` is how a
    setting goes back to its default);
  - into an **untrusted** project's ``project.json``: nothing the editor would hold back
    there (:func:`check_project_trust`) — a machine-scoped setting, or the machine-scoped
    parts of an object (``lsp.servers.<name>.command``). ``unset`` is always allowed.

* **A plugin named like an editor section** (``git``, ``lsp`` …; only a plugin installed
  before the manifest check existed — it is refused now, and not loaded): none of its keys
  is "its own"; all need the permission and the rules above.

Errors are :class:`~untitled3000.core.plugin_host.SettingKeyError` (a ``ValueError``; codes
``foreign_key``, ``bad_key``, ``unknown_key``, ``untrusted``) and ``TypeError`` for a value
of the wrong type.

Pure, no wx, no I/O.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from untitled3000.core.plugin_host import SettingKeyError, setting_path
from untitled3000.core.plugin_permissions import WRITE_ANY_SETTING
from untitled3000.core.settings_check import ALSO_TYPES
from untitled3000.core.settings_schema import SettingSpec, json_type
from untitled3000.core.settings_scope import split_tree

#: settings_check's type names → JSON type names (``json_type``)
_CHECK_TYPES: Mapping[str, tuple[str, ...]] = {
    "list": ("array",),
    "number": ("integer", "number"),
    "string": ("string",),
    "boolean": ("boolean",),
    "object": ("object",),
}


@dataclass(frozen=True, slots=True)
class SettingTarget:
    """A key a plugin may write / inspect: its path, and the schema entry when it is not
    one of the plugin's own settings (``None``: its own — the API 1.3.0 rules apply)."""

    path: list[str]
    spec: SettingSpec | None = None

    @property
    def key(self) -> str:
        return ".".join(self.path)


def setting_target(
    plugin: str,
    key: object,
    *,
    write_any: bool,
    known: Mapping[str, SettingSpec],
    reserved: Collection[str] = (),
) -> SettingTarget:
    """The setting ``key`` names when plugin ``plugin`` may write / inspect it;
    ``write_any``: it has the permission; ``known``: the schema by key (needed only with
    the permission). ``TypeError`` for a non-str key, :class:`SettingKeyError` otherwise.

    A key without a dot is short for one of the plugin's own — except, with the permission,
    a top-level setting of the schema (``"theme"``) the plugin does not declare itself.

    ``reserved``: the editor's section names (``settings_schema.editor_sections``) when
    the plugin is **not** a built-in. A plugin named like one (``git``; the manifest check
    refuses that, this is the second layer for a plugin installed before it) owns no
    namespace: every key, ``git.path`` and the short ``path`` alike, is the editor's —
    foreign, so it needs the permission, must be a schema key and goes through the type and
    trust checks (never a target with ``spec=None``)."""
    if plugin in reserved:
        return _editor_target(plugin, key, write_any=write_any, known=known)
    if (
        write_any
        and isinstance(key, str)
        and key in known
        and "." not in key
        and f"{plugin}.{key}" not in known
    ):
        return SettingTarget([key], known[key])
    try:
        return SettingTarget(setting_path(plugin, key))
    except SettingKeyError as e:
        if e.code != "foreign_key":
            raise
        if not write_any:
            raise SettingKeyError(
                "foreign_key",
                f'{e}; other settings need the permission "{WRITE_ANY_SETTING}" in plugin.json',
            ) from None
    assert isinstance(key, str)
    spec = known.get(key)
    if spec is None:
        raise SettingKeyError("unknown_key", _unknown(key, known))
    return SettingTarget(key.split("."), spec)


def _editor_target(
    plugin: str, key: object, *, write_any: bool, known: Mapping[str, SettingSpec]
) -> SettingTarget:
    if not isinstance(key, str):
        raise TypeError(f"a setting key is a str, not {type(key).__name__}")
    if not key:
        raise SettingKeyError("bad_key", "an empty setting key")
    if not write_any:
        raise SettingKeyError(
            "foreign_key",
            f"{key!r}: the name {plugin!r} is a section of the editor's settings, so these are "
            f'the editor\'s own; they need the permission "{WRITE_ANY_SETTING}" in plugin.json',
        )
    full = key if "." in key or key in known else f"{plugin}.{key}"
    spec = known.get(full)
    if spec is None:
        raise SettingKeyError("unknown_key", _unknown(full, known))
    return SettingTarget(full.split("."), spec)


def _unknown(key: str, known: Mapping[str, SettingSpec]) -> str:
    if key == "syntax" or key.startswith("syntax."):
        return f"{key!r}: per-syntax settings cannot be written by a plugin"
    outer = next((k for k in known if key.startswith(k + ".")), None)
    if outer is not None:
        return f"{key!r} lies inside the setting {outer!r}: write that setting's whole value"
    if any(k.startswith(key + ".") for k in known):
        return f"{key!r} is a group of settings, not a setting: write its settings one by one"
    return f"{key!r} is not a setting (Settings.schema() lists them)"


def accepts(spec: SettingSpec, value: Any) -> bool:
    """``value`` has a JSON type the setting takes (see the module docs)."""
    if spec.type == "null":
        return True
    got = json_type(value)
    if got == spec.type:
        return True
    if spec.type in ("integer", "number") and got in ("integer", "number"):
        return True
    also = {t for name in ALSO_TYPES.get(spec.key, ()) for t in _CHECK_TYPES.get(name, ())}
    return got in also


def check_value(target: SettingTarget, value: Any) -> None:
    """``TypeError`` when ``value`` is not of a type the schema setting of ``target`` takes
    (nothing for the plugin's own settings)."""
    spec = target.spec
    if spec is None or accepts(spec, value):
        return
    got = json_type(value)
    hint = " (unset it to go back to the default)" if value is None else ""
    raise TypeError(
        f"{spec.key!r} takes {_a(spec.type)} {spec.type} like its default "
        f"{_short(spec.default)}, not {_a(got)} {got}{hint}"
    )


def held_back(path: Sequence[str], value: Any) -> list[str]:
    """The keys of ``value`` at ``path`` an untrusted project's settings would not apply
    (``core.settings_scope``), dotted and sorted."""
    tree: dict[str, Any] = {}
    node = tree
    for part in path[:-1]:
        node = node.setdefault(part, {})
    node[path[-1]] = value
    return split_tree(tree)[1]


def check_project_trust(target: SettingTarget, value: Any, *, trusted: bool) -> None:
    """``SettingKeyError("untrusted")`` when writing ``value`` to the ``project.json`` of a
    folder that is not ``trusted`` would set something the editor ignores there (schema
    settings only; the plugin's own keep the API 1.3.0 rules)."""
    if trusted or target.spec is None:
        return
    held = held_back(target.path, value)
    if not held and target.spec.scope == "machine" and target.spec.source != "core":
        held = [target.spec.key]  # a plugin's machine setting (its manifest says so)
    if held:
        raise SettingKeyError(
            "untrusted",
            f"{', '.join(held)}: not written to the project — this folder is not trusted and "
            "the setting chooses a program to run, so the editor would ignore it there "
            "(Project: Trust This Folder; or write it to the user settings)",
        )


def _a(type_name: str) -> str:
    return "an" if type_name[0] in "aeiou" else "a"


def _short(value: Any, limit: int = 40) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[: limit - 1] + "…"
