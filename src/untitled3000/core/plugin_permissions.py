"""Plugin permissions (Plugin API 1.6.0): what a plugin may do through the API beyond its
own things, asked for in ``plugin.json`` and granted by the user.

* A manifest lists them: ``"permissions": ["settings.write_any"]`` (:data:`PERMISSIONS` are
  the valid ones; anything else refuses the manifest — ``core.plugin_manifest``).
* The user **accepts** them where a plugin is installed or updated: the install asks before
  anything is installed, an update that adds one asks before it replaces the old version
  (``ui/plugins/manager.py``). ``plugins.json`` records what was accepted
  (``InstalledPlugin.permissions``).
* The host **grants** a permission only when the loaded manifest asks for it *and* the user
  accepted it (:func:`granted`): a plugin whose files are changed on disk to ask for more
  gets nothing more. Built-in plugins ship with the editor and get what they ask for.

A plugin already runs arbitrary Python inside the editor, so a permission is not a sandbox:
it makes what the plugin does through the API **visible and consented** — the user sees it
before installing, and an update cannot add it silently.

Pure, no wx, no I/O.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

WRITE_ANY_SETTING = "settings.write_any"

#: Every permission and what it lets a plugin do (shown where the user decides).
PERMISSIONS: Mapping[str, str] = {
    WRITE_ANY_SETTING: (
        "change any of your settings — in your user settings and in a project's "
        ".untitled/project.json — including the ones that choose programs the editor runs "
        "(git, language servers, terminal profiles)"
    ),
}


def valid_list() -> str:
    """The valid permissions for a message: ``"settings.write_any"``."""
    return ", ".join(f'"{p}"' for p in PERMISSIONS)


def granted(requested: Iterable[str], accepted: Iterable[str], *, builtin: bool) -> frozenset[str]:
    """The permissions a plugin has: those its manifest asks for (``requested``) that the
    user accepted (``accepted``, from ``plugins.json``) — all it asks for when ``builtin``.
    Unknown names never count."""
    asked = frozenset(p for p in requested if p in PERMISSIONS)
    return asked if builtin else asked & frozenset(accepted)


def consent_text(
    title: str, version: str, permissions: Iterable[str], *, update_from: str | None = None
) -> str:
    """The question shown before installing (``update_from`` None) or updating plugin
    ``title`` to ``version`` when it asks for ``permissions`` not accepted yet."""
    perms = list(dict.fromkeys(permissions))
    one = len(perms) == 1
    them = "this permission" if one else "these permissions"
    lines = "\n".join(f"  • {p} — {PERMISSIONS.get(p, 'unknown permission')}" for p in perms)
    if update_from is None:
        head = f"The plugin {title} {version} asks for {them}:"
        ask = "Install it with " + ("this permission?" if one else "these permissions?")
    else:
        head = (
            f"The update of {title} ({update_from} → {version}) adds "
            f"{'a permission' if one else 'permissions'}:"
        )
        ask = "Update it and give it " + ("this permission?" if one else "these permissions?")
    return (
        f"{head}\n\n{lines}\n\n"
        "Plugins run with the editor's full rights; a permission lets the plugin do this "
        "through the editor without asking you each time. Give it only to plugins you trust."
        f"\n\n{ask}"
    )


def describe(permissions: Iterable[str]) -> str:
    """A short note for the plugin list: ``may change any setting``."""
    notes = {WRITE_ANY_SETTING: "may change any setting"}
    return ", ".join(notes.get(p, p) for p in permissions)


def not_accepted(requested: Iterable[str], accepted: Iterable[str]) -> tuple[str, ...]:
    """The permissions of ``requested`` the user has not accepted yet, in manifest order."""
    have = frozenset(accepted)
    return tuple(dict.fromkeys(p for p in requested if p not in have))
