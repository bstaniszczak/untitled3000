"""Host services of the plugin API 1.3.0, the pure part (no wx, no I/O):

* **settings a plugin writes** (``ctx.settings.set`` / ``unset``): its own keys only
  (:func:`setting_path`), JSON values (:func:`check_setting_value`), the edit of the user
  settings file or of ``.untitled/project.json``'s ``"settings"`` object that keeps the
  file's comments and layout (:func:`edit_setting`, through ``core.jsonc_edit``);
* **storage** (``ctx.storage`` / ``ctx.project_storage``): keys, values, the size limit and
  the file format (:func:`check_storage_key`, :func:`encode_store`, :func:`decode_store`,
  :func:`storage_file_name`);
* **file dialogs** (``window.save_file_dialog`` / ``open_file_dialog``): the filters as a
  wx wildcard (:func:`check_filters`, :func:`file_wildcard`), where the dialog starts
  (:func:`dialog_target`, :func:`split_target`) and the extension a saved name gets
  (:func:`with_extension`).

Test vectors: ``tests/vectors/plugin_host/``.
"""

from __future__ import annotations

import json
import ntpath
import posixpath
import re
from collections.abc import Sequence
from typing import Any

from untitled3000.core import jsonc_edit
from untitled3000.core.jsonstore import too_deep
from untitled3000.core.paths import wsl_parts

# == settings ==================================================================================
SETTING_SCOPES = ("user", "project")
#: the object of ``project.json`` that holds the project's settings
PROJECT_SETTINGS = ("settings",)
MAX_SETTING_KEY = 256
MAX_SETTING_BYTES = 256 * 1024  # one value, as JSON

_KEY_PART = re.compile(r"^[A-Za-z0-9_-]+$")


class SettingKeyError(ValueError):
    """A key a plugin may not write; ``code``: ``foreign_key`` (not ``<plugin>.…``) or
    ``bad_key`` (empty parts, characters other than letters, digits, ``_`` and ``-``)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def setting_path(plugin: str, key: object) -> list[str]:
    """The key path of setting ``key`` (``"sql_client.connections"`` →
    ``["sql_client", "connections"]``) when plugin ``plugin`` may write it: its own
    namespace, ``<plugin>.<name>[.<name>…]``. A key without a dot is short for one of the
    plugin's own (``"connections"`` → ``sql_client.connections``, as ``get_own`` reads
    it). ``TypeError`` for a non-str key, :class:`SettingKeyError` otherwise."""
    if not isinstance(key, str):
        raise TypeError(f"a setting key is a str, not {type(key).__name__}")
    if not key:
        raise SettingKeyError("bad_key", "an empty setting key")
    if "." not in key:
        key = f"{plugin}.{key}"
    if not key.startswith(f"{plugin}.") or key == f"{plugin}.":
        raise SettingKeyError(
            "foreign_key", f"{key!r}: a plugin writes only its own settings ({plugin}.<name>)"
        )
    parts = key.split(".")
    if len(key) > MAX_SETTING_KEY or not all(_KEY_PART.match(p) for p in parts[1:]):
        raise SettingKeyError("bad_key", f"{key!r}: use letters, digits, _ and - between the dots")
    return parts


def check_setting_value(value: Any) -> None:
    """``TypeError`` unless ``value`` is JSON data (dict with str keys, list, str, int,
    float, bool, None; no NaN), ``ValueError`` when it is larger than
    :data:`MAX_SETTING_BYTES` as JSON."""
    _check_json(value, MAX_SETTING_BYTES, "setting")


def check_scope(scope: object) -> str:
    if scope not in SETTING_SCOPES:
        raise ValueError(f'scope must be "user" or "project", not {scope!r}')
    return str(scope)


def edit_setting(
    text: str, path: Sequence[str], value: Any = None, *, scope: str, remove: bool = False
) -> str:
    """The settings file ``text`` with the setting at ``path`` set to ``value`` (or removed
    with ``remove``): the user settings file (``scope="user"``: the top level) or a
    ``project.json`` (``"project"``: its ``"settings"`` object, created when missing).
    Comments and layout are kept; a long object / list value is written over several lines.
    Raises :class:`~untitled3000.core.jsonc.JsoncError` when the file is not valid JSONC."""
    within = PROJECT_SETTINGS if scope == "project" else ()
    if remove:
        return jsonc_edit.remove_member(text, path, within=within)
    return jsonc_edit.set_member(text, path, value, within=within, pretty=True)


# == storage ===================================================================================
MAX_STORAGE_BYTES = 1024 * 1024  # one store as JSON
MAX_STORAGE_KEY = 256
MAX_STORAGE_DEPTH = 512  # a stored file nested deeper is not read (decode_store)
STORAGE_VERSION = 1


def check_storage_key(key: object) -> str:
    """A storage key: a str of 1 to :data:`MAX_STORAGE_KEY` characters without control
    characters (``TypeError`` / ``ValueError``)."""
    if not isinstance(key, str):
        raise TypeError(f"a storage key is a str, not {type(key).__name__}")
    if not key or len(key) > MAX_STORAGE_KEY or any(ord(c) < 0x20 or ord(c) == 0x7F for c in key):
        raise ValueError(f"storage key {key!r}: 1 to {MAX_STORAGE_KEY} characters, no control ones")
    return key


def check_storage_value(value: Any) -> None:
    _check_json(value, MAX_STORAGE_BYTES, "storage value")


def encode_store(items: dict[str, Any]) -> bytes:
    """The store file: ``{"version": 1, "items": {…}}`` as UTF-8 JSON; ``ValueError`` when
    the items are larger than :data:`MAX_STORAGE_BYTES` as JSON (the limit counts the items
    object, not the envelope)."""
    body = json.dumps(items, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    size = len(body.encode("utf-8", "surrogatepass"))
    if size > MAX_STORAGE_BYTES:
        raise ValueError(f"the storage would be {size} bytes, more than {MAX_STORAGE_BYTES}")
    return f'{{"version":{STORAGE_VERSION},"items":{body}}}\n'.encode("utf-8", "surrogatepass")


def decode_store(data: bytes | None) -> dict[str, Any]:
    """The items of a store file; ``{}`` for a missing (None), unreadable or foreign file."""
    if not data:
        return {}
    try:  # surrogatepass: a lone surrogate a plugin stored (written the same way)
        obj = json.loads(data.decode("utf-8-sig", "surrogatepass"))
    except ValueError, RecursionError:  # also: an integer beyond the digit limit, deep nesting
        return {}
    if too_deep(obj, MAX_STORAGE_DEPTH):  # get() deep-copies values: Python recursion
        return {}
    items = obj.get("items") if isinstance(obj, dict) else None
    if not isinstance(items, dict):
        return {}
    return {k: v for k, v in items.items() if isinstance(k, str)}


def storage_size(items: dict[str, Any]) -> int:
    """The size the limit counts (UTF-8 bytes of the items as compact JSON)."""
    body = json.dumps(items, ensure_ascii=False, separators=(",", ":"))
    return len(body.encode("utf-8", "surrogatepass"))


def _check_json(value: Any, limit: int, what: str) -> None:
    try:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as e:
        raise TypeError(f"the {what} is not JSON data: {e}") from None
    if len(text.encode("utf-8", "surrogatepass")) > limit:
        raise ValueError(f"the {what} is larger than {limit} bytes as JSON")


# == file dialogs ===============================================================================
_PATTERN = re.compile(r"^[^|;\x00-\x1f]+$")


def check_filters(filters: object) -> list[tuple[str, list[str]]]:
    """``[(label, patterns), …]`` from ``filters``: a sequence of ``(label, pattern)``
    pairs, ``pattern`` one glob (``"*.step"``) or several (``"*.step;*.stp"``, or a list).
    ``TypeError`` / ``ValueError`` for anything else (``|`` is not allowed: it separates
    the entries of the native wildcard)."""
    if filters is None:
        return []
    if isinstance(filters, str) or not isinstance(filters, Sequence):
        raise TypeError("filters must be a list of (label, pattern) pairs")
    out: list[tuple[str, list[str]]] = []
    for f in filters:
        if isinstance(f, str) or not isinstance(f, Sequence) or len(f) != 2:
            raise TypeError(f"a filter is a (label, pattern) pair, not {f!r}")
        label, pattern = f[0], f[1]
        if not isinstance(label, str) or not label.strip() or "|" in label:
            raise ValueError(f"filter label {label!r}: a non-empty str without |")
        globs = pattern.split(";") if isinstance(pattern, str) else pattern
        if isinstance(globs, str) or not isinstance(globs, Sequence):
            raise TypeError(f"filter pattern {pattern!r}: a str or a list of str")
        parts = [g.strip() for g in globs if isinstance(g, str)]
        if len(parts) != len(globs) or not parts or not all(_PATTERN.match(g) for g in parts):
            raise ValueError(f"filter pattern {pattern!r}: globs like *.step, without | or ;")
        out.append((label.strip(), parts))
    return out


def file_wildcard(filters: Sequence[tuple[str, Sequence[str]]]) -> str:
    """The native dialogs' wildcard: ``"STEP (*.step;*.stp)|*.step;*.stp|…"`` ("" = every
    file)."""
    entries = []
    for label, globs in filters:
        joined = ";".join(globs)
        entries.append(f"{label} ({joined})|{joined}")
    return "|".join(entries)


def dialog_target(
    default_path: str | None, project_root: str | None, *, home: str, windows: bool
) -> str:
    r"""The absolute path a file dialog starts from (a folder or a file in it — the caller
    checks which): ``default_path`` as given when absolute; relative to the project root
    (else ``home``); None / "" → the project root (else ``home``). In a project inside WSL
    (``\\wsl.localhost\<distro>\…``) a Linux path (``/home/me/x``) is that distribution's
    path."""
    mod = ntpath if windows else posixpath
    base = project_root or home
    if not default_path:
        return mod.normpath(base)
    path = default_path
    if windows and project_root is not None and path.startswith("/"):
        parts = wsl_parts(project_root)
        if parts is not None:
            rest = posixpath.normpath(path).strip("/").replace("/", "\\")
            return f"\\\\wsl.localhost\\{parts[0]}\\{rest}"
    if wsl_parts(path) is not None:
        return path
    if not mod.isabs(path):
        path = mod.join(base, path)
    return mod.normpath(path)


def split_target(target: str, *, is_dir: bool, windows: bool) -> tuple[str, str]:
    """``(folder, file name)`` the dialog opens with: a folder as it is, a file → its
    folder and name."""
    if is_dir:
        return target, ""
    mod = ntpath if windows else posixpath
    folder, name = mod.split(target)
    return folder, name


def with_extension(name: str, globs: Sequence[str]) -> str:
    """A file name the user typed into a save dialog with the chosen filter's extension
    added when it has none — only for a filter of one ``*.<ext>`` glob (``"model"`` +
    ``["*.step"]`` → ``"model.step"``)."""
    if len(globs) != 1:
        return name
    m = re.fullmatch(r"\*(\.[^*?\[\]]+)", globs[0])
    if m is None:
        return name
    stem = name.replace("\\", "/").rsplit("/", 1)[-1]
    if "." in stem.lstrip("."):
        return name
    return name + m.group(1)
