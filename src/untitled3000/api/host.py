"""Host services (Plugin API 1.3.0): results that arrive later (:class:`Pending`), a
plugin's persistent key / value storage (:class:`Storage`), one of its settings layer by
layer (:class:`SettingLayers`) and the system clipboard (:class:`Clipboard`). Re-exported by
:mod:`untitled3000.api`; author guide: ``docs/dev/plugins.md``, "Host services (API
1.3.0)".

Where they are used: :meth:`~untitled3000.api.Settings.set` / ``unset`` and the file dialogs
(:meth:`~untitled3000.api.Window.save_file_dialog`, ``open_file_dialog``) return a
:class:`Pending`; :attr:`~untitled3000.api.PluginContext.storage` and
:attr:`~untitled3000.api.PluginContext.project_storage` are :class:`Storage`;
:meth:`~untitled3000.api.Settings.inspect` returns :class:`SettingLayers`;
:attr:`~untitled3000.api.PluginContext.clipboard` is a :class:`Clipboard`.

This module is part of the plugin API contract (it imports only the standard library).
"""

from __future__ import annotations

import abc
import concurrent.futures
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

__all__ = [
    "MAX_CLIPBOARD_BYTES",
    "MAX_STORAGE_BYTES",
    "Clipboard",
    "FileFilter",
    "Pending",
    "SettingInfo",
    "SettingInfoScope",
    "SettingLayer",
    "SettingLayers",
    "SettingScope",
    "SettingType",
    "Storage",
]

type SettingScope = Literal["user", "project"]
"""Where :meth:`~untitled3000.api.Settings.set` writes: the user settings file or the
active project's ``.untitled/project.json`` (its ``"settings"`` object)."""

type SettingLayer = Literal["default", "user", "project"]
"""A layer of :class:`SettingLayers`: the defaults (yours from ``contributes.settings``), the
user settings file, the active project's ``project.json``."""

type FileFilter = tuple[str, str | Sequence[str]]
"""A file dialog filter: ``(label, pattern)`` — ``("STEP", "*.step;*.stp")`` or
``("Images", ["*.png", "*.jpg"])``; ``("All files", "*")`` matches everything."""

MAX_STORAGE_BYTES = 1024 * 1024
"""The largest :class:`Storage` (all its items as compact JSON, UTF-8)."""

MAX_CLIPBOARD_BYTES = 16 * 1024 * 1024
"""The largest text :meth:`Clipboard.set_text` takes (UTF-8)."""


class Pending[T](abc.ABC):
    """A result that arrives later — a file the user picks, a setting written to disk.
    Added in API 1.3.0.

    The call that returns it never waits: the work goes on in the background or in a
    dialog the editor shows once your code has returned. Get the result on the GUI thread
    with :meth:`then`, or await the object in a coroutine (``path = await pending``, e.g.
    inside :meth:`~untitled3000.api.PluginContext.run_async`); a failure raises there.
    Nothing needs to wait for it at all (``ctx.settings.set(...)`` and carry on)."""

    @property
    @abc.abstractmethod
    def done(self) -> bool:
        """The result (or the failure) is there."""

    @abc.abstractmethod
    def result(self) -> T:
        """The result; ``RuntimeError`` while it is not there yet; the failure's exception
        when it failed."""

    @abc.abstractmethod
    def then(
        self, fn: Callable[[T], None], on_error: Callable[[BaseException], None] | None = None
    ) -> None:
        """Call ``fn(result)`` on the GUI thread once it is there (soon after this call when
        it already is) — or ``on_error(exception)`` when it failed (without ``on_error`` the
        failure goes to the Plugins log). Neither runs after your plugin stopped."""

    @abc.abstractmethod
    def future(self) -> concurrent.futures.Future[T]:
        """The result as a :class:`concurrent.futures.Future` (set on the GUI thread)."""

    def __await__(self) -> Generator[Any, None, T]:
        import asyncio

        return asyncio.wrap_future(self.future()).__await__()


class Storage(abc.ABC):
    """A plugin's **persistent key / value storage**: small JSON values that survive
    restarts and plugin updates — remembered choices, recent items, a cache of what a slow
    tool found. Added in API 1.3.0.

    * :attr:`~untitled3000.api.PluginContext.storage` is global (in the editor's data
      folder); :attr:`~untitled3000.api.PluginContext.project_storage` belongs to one
      project and lives **outside** its folder (with the editor's per-project state), so
      it never shows up in the repository.
    * Keys: str, 1 to 256 characters without control characters. Values: JSON data (dict
      with str keys, list, str, int, float, bool, None) — ``TypeError`` otherwise; at most
      :data:`MAX_STORAGE_BYTES` for the whole store as JSON (``ValueError``, nothing
      changes).
    * Reading is instant (the store is read once, then kept in memory); :meth:`set` and
      :meth:`delete` change it at once and write it to disk in the background, atomically
      (a crash leaves the old or the new file, never a torn one).
    * Each plugin sees only its own. Uninstalling the plugin deletes it (with the plugin's
      other data); disabling or updating it does not.
    * Not for secrets (:attr:`~untitled3000.api.PluginContext.secrets`) nor for settings
      the user edits (:meth:`~untitled3000.api.Settings.set`)."""

    @abc.abstractmethod
    def get(self, key: str, default: Any = None) -> Any:
        """The value of ``key`` (a copy: change it and :meth:`set` it again), ``default``
        when there is none."""

    @abc.abstractmethod
    def set(self, key: str, value: Any) -> None:
        """Store ``value`` (JSON data) under ``key``, replacing an older one."""

    @abc.abstractmethod
    def delete(self, key: str) -> bool:
        """Forget ``key``; False when there was nothing."""

    @abc.abstractmethod
    def keys(self) -> list[str]:
        """Every key, sorted."""


@dataclass(frozen=True, slots=True)
class SettingLayers:
    """One of your plugin's settings **layer by layer** — what
    :meth:`~untitled3000.api.Settings.inspect` returns. Added in API 1.3.0.

    * ``key``: the full key (``"sql_client.connections"``). ``value``: what
      :meth:`~untitled3000.api.Settings.get` returns (None when no layer sets it).
    * ``default``: the default — your manifest's ``contributes.settings`` (merged with the
      editor's own defaults, if any). ``user``: the value in the **user settings file**,
      ``project``: in the **active window's project** (``.untitled/project.json``,
      ``"settings"``) — each that file's own value, an object *not* merged with the layers
      below: write it back changed with :meth:`~untitled3000.api.Settings.set` and that
      ``scope``, and the file keeps everything else it had.
    * ``has_default`` / ``has_user`` / ``has_project``: whether that layer sets the key at
      all — a key set to ``null`` in a file has ``has_user=True`` and ``user=None``; a key a
      layer does not set has ``False`` and None. Per-syntax sections are not layers here.
    * The values are copies (change them freely)."""

    key: str
    value: Any = None
    default: Any = None
    user: Any = None
    project: Any = None
    has_default: bool = False
    has_user: bool = False
    has_project: bool = False

    @property
    def source(self) -> SettingLayer | None:
        """The highest layer that sets the key (``"project"``, ``"user"``, ``"default"``) —
        where ``value`` comes from (for an object: its top layer) — or None."""
        if self.has_project:
            return "project"
        if self.has_user:
            return "user"
        return "default" if self.has_default else None


type SettingType = Literal["boolean", "integer", "number", "string", "array", "object", "null"]
"""The JSON type of a setting's default (:attr:`SettingInfo.type`)."""

type SettingInfoScope = Literal["machine", "any"]
"""Where a setting applies from (:attr:`SettingInfo.scope`)."""


@dataclass(frozen=True, slots=True)
class SettingInfo:
    """One setting of the editor or of a plugin — what
    :meth:`~untitled3000.api.Settings.schema` lists. Added in API 1.6.0.

    * ``key``: the dotted key :meth:`~untitled3000.api.Settings.get` takes
      (``"editor.font_size"``, ``"sql_client.connections"``).
    * ``default``: the default value (JSON data; a copy — change it freely).
    * ``type``: the JSON type of the default (:data:`SettingType`): ``"boolean"``,
      ``"integer"`` (an int), ``"number"`` (a float), ``"string"``, ``"array"``,
      ``"object"`` or ``"null"`` (a ``null`` default: the setting takes any JSON value).
    * ``description``: the editor's description of it (the trailing comment in the default
      settings file; a plugin setting's ``description`` in its ``plugin.json``).
    * ``section``: the heading it is listed under in the default settings file
      (``"appearance"``); ``""`` when none (plugin settings).
    * ``scope``: ``"machine"`` when a project's ``.untitled/project.json`` sets it only in a
      trusted folder — it names a program, its arguments or environment, or holds such a
      setting (``lsp.servers``) — else ``"any"``.
    * ``source``: ``"core"`` (the editor) or the name of the plugin that contributes it.
    * ``docs``: descriptions of the elements **inside** an object setting whose keys are
      names you choose (``lsp.servers``, ``terminal.profiles``), keyed by the path below
      the setting: the keys joined with ``.``, a ``.`` inside a key written ``\\.`` and a
      ``\\`` written ``\\\\`` — ``{"basedpyright.command": "server command line; …",
      "basedpyright.settings": "the server's own settings, …"}``. Empty for every other
      setting.

    What one setting is: a value the default settings file writes on one line (a scalar, a
    list, ``{}``, an object written inline), plus the named-entry objects ``lsp.servers``
    and ``terminal.profiles`` as a whole. Namespaces (``editor``, ``files.watch``) are not
    settings; their keys are (the namespaces are the prefixes of ``key``)."""

    key: str
    default: Any
    type: SettingType
    description: str
    section: str
    scope: SettingInfoScope
    source: str
    docs: Mapping[str, str] = field(default_factory=lambda: {})


class Clipboard(abc.ABC):
    """The **system clipboard**, as text (:attr:`~untitled3000.api.PluginContext.clipboard`)
    — e.g. *Copy as INSERT statements*, *Copy connection URL*. Added in API 1.3.0.

    * GUI thread only (``RuntimeError`` elsewhere). Both calls are quick; while another
      program holds the clipboard (a clipboard history reading the last change) they try
      again for up to a quarter of a second, then raise ``OSError``.
    * The editor's own copy / paste and other programs share it; what you put there stays
      until something else replaces it — or, on some systems, until the editor exits.
      Text only (other formats are neither read nor kept)."""

    @abc.abstractmethod
    def get_text(self) -> str | None:
        """The clipboard's text, None when it holds no text (empty, an image, files …).
        ``OSError`` when another program keeps the clipboard busy."""

    @abc.abstractmethod
    def set_text(self, text: str) -> None:
        """Put ``text`` on the clipboard, replacing what is there (``""`` empties it as far
        as text goes). A non-str raises ``TypeError``, more than
        :data:`MAX_CLIPBOARD_BYTES` (16 MiB as UTF-8) ``ValueError``, a clipboard another
        program keeps busy ``OSError``."""
