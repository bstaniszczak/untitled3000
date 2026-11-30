"""Plugin commands: the plugin manager (install / update / enable / disable / uninstall) and
tools for plugin authors (reload, log). Design: ARCHITECTURE §10, ``docs/user/plugins.md``."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from untitled3000.core.commands import CommandContext, CommandSet

if TYPE_CHECKING:
    from untitled3000.ui.plugins.host import PluginHost, PluginRecord

commands = CommandSet(owner="builtin")

_STATE = {
    "inactive": "not loaded yet",
    "active": "running",
    "failed": "failed",
    "disabled": "disabled",
    "invalid": "invalid",
}


def _host(ctx: CommandContext) -> PluginHost:
    return ctx.app.plugins


def open_folder(path: object) -> None:
    """Show a folder in the file manager (module-level so tests can replace it)."""
    import wx

    wx.LaunchDefaultApplication(str(path))


def _describe(rec: PluginRecord, host: PluginHost) -> str:
    parts = [rec.version or "?", "built-in" if rec.builtin else ""]
    entry = host.store.get(rec.name) if not rec.builtin else None
    if entry is not None:
        if entry.ref:
            parts.append(f"{entry.ref_kind} {entry.ref}")
        if entry.repo_url:
            parts.append(entry.repo_url)
    mgr = host._manager
    upd = mgr.updates.get(rec.name) if mgr is not None else None
    if upd is not None:
        parts.append(f"update: {upd.latest}")
    parts.append(_STATE.get(rec.state, rec.state))
    return " · ".join(p for p in parts if p)


def _pick(
    ctx: CommandContext,
    records: list[PluginRecord],
    then: Callable[[PluginRecord], None],
    placeholder: str,
    empty: str,
) -> None:
    from untitled3000.ui.palette import QuickItem

    if not records:
        ctx.window.set_status_message(empty)
        return
    host = _host(ctx)
    items = [QuickItem(r.title, _describe(r, host), r) for r in records]
    ctx.window.quick_panel().show(items, lambda it: then(it.payload), placeholder=placeholder)


def _records(ctx: CommandContext) -> list[PluginRecord]:
    return sorted(_host(ctx).records.values(), key=lambda r: (r.builtin, r.title.casefold()))


def _named(ctx: CommandContext, name: str) -> PluginRecord | None:
    rec = _host(ctx).records.get(name)
    if rec is None:
        ctx.window.show_error(f"No plugin named {name!r}")
    return rec


# -- the manager ------------------------------------------------------------------------------
@commands.command("plugins.install_from_url", title="Plugins: Install from URL…")
def install_from_url(
    ctx: CommandContext,
    url: str | None = None,
    ref: str | None = None,
    branch: str | None = None,
    path: str | None = None,
    prefix: str | None = None,
) -> None:
    """Install a plugin from a git repository: at its newest version tag (`v1.2.3`) unless
    you give a tag (`ref`) or a `branch`. A plugin in a folder of a repository of several
    plugins (a monorepo): `path` = the folder, its version tags are `<folder>/v1.2.3`
    (another `prefix` if needed). In the prompt type `<url>`, `<url> <tag>`,
    `<url> branch:<name>`, `<url> path:<folder> [tag:<tag>]` or `<url>#<folder>`. Without
    git, GitHub / GitLab repositories (and `.zip` URLs) are downloaded as an archive. The
    plugin is checked before it is enabled; nothing is left behind on failure."""
    from untitled3000.core.plugin_source import (
        SpecError,
        default_prefix,
        full_tag,
        normalize_subdir,
        parse_spec,
    )

    text = url
    if text is None:
        from untitled3000.ui import dialogs

        def check(text: str) -> str:
            try:
                parse_spec(text)
            except SpecError as e:
                msg = str(e)
                return msg[:1].upper() + msg[1:]
            return ""

        text = dialogs.ask_name(
            ctx.window,
            "Plugin repository (git URL or local path); optionally a tag after a space, "
            "or branch:<name>.\nA plugin in a folder of a repository of several plugins: "
            "<url>#<folder> or <url> path:<folder> [tag:<tag>].\nPlugins run with the "
            "editor's full rights — install only code you trust.",
            "https://github.com/",
            check,
        )
        if text is None:
            return
    try:
        spec = parse_spec(text)  # the arguments path / prefix / ref / branch win over it
        subdir = normalize_subdir(path) if path is not None else spec.subdir
    except SpecError as e:
        ctx.window.show_error(f"Install from URL: {e}")
        return
    if prefix is None:
        prefix = spec.tag_prefix if path is None else default_prefix(subdir)
    to_ref, kind = spec.ref, spec.kind
    if branch:
        to_ref, kind = branch, "branch"
    elif ref:
        to_ref, kind = full_tag(ref, prefix), "tag"
    _host(ctx).manager.install(spec.url, ref=to_ref, kind=kind, subdir=subdir, tag_prefix=prefix)


@commands.command("plugins.list", title="Plugins: Manage Installed Plugins")
def list_plugins(ctx: CommandContext) -> None:
    """List the built-in and installed plugins (version, pinned tag / branch, source URL,
    state); choosing one offers enable / disable, update, reload, uninstall and open
    folder."""
    _pick(
        ctx,
        _records(ctx),
        lambda rec: _actions(ctx, rec),
        "Plugins (built-in and installed)…",
        "No plugins",
    )


def _actions(ctx: CommandContext, rec: PluginRecord) -> None:
    from untitled3000.ui.palette import QuickItem

    host = _host(ctx)
    frame = ctx.window
    acts: list[tuple[str, str, Callable[[], None]]] = []
    if rec.state == "disabled":
        acts.append(("Enable", "", lambda: frame.run_command("plugins.enable", {"name": rec.name})))
    else:
        acts.append(
            ("Disable", "", lambda: frame.run_command("plugins.disable", {"name": rec.name}))
        )
        acts.append(
            (
                "Reload",
                "re-read the code",
                lambda: frame.run_command("plugins.reload", {"name": rec.name}),
            )
        )
    if not rec.builtin:
        upd = host.manager.updates.get(rec.name)
        hint = f"to {upd.latest}" if upd else "newest tag / branch tip"
        acts.append(
            ("Update", hint, lambda: frame.run_command("plugins.update", {"name": rec.name}))
        )
        acts.append(
            ("Uninstall", "", lambda: frame.run_command("plugins.uninstall", {"name": rec.name}))
        )
    acts.append(
        (
            "Open Folder",
            str(rec.path),
            lambda: frame.run_command("plugins.open_folder", {"name": rec.name}),
        )
    )
    if rec.error:
        acts.append(("Show Log", rec.error, lambda: frame.run_command("plugins.show_log")))
    items = [QuickItem(t, h, fn) for t, h, fn in acts]
    frame.quick_panel().show(items, lambda it: it.payload(), placeholder=f"{rec.title}: …")


@commands.command("plugins.enable", title="Plugins: Enable Plugin…")
def enable(ctx: CommandContext, name: str | None = None) -> None:
    """Enable a disabled plugin (no restart needed)."""
    if name is None:
        recs = [r for r in _records(ctx) if r.state == "disabled"]
        _pick(ctx, recs, lambda r: enable(ctx, r.name), "Enable plugin…", "No disabled plugins")
        return
    rec = _named(ctx, name)
    if rec is None:
        return
    if _host(ctx).enable(name):
        ctx.window.set_status_message(f"Enabled {rec.title}")
    else:
        ctx.window.show_error(f"{rec.title} cannot run: {rec.error or rec.state}")


@commands.command("plugins.disable", title="Plugins: Disable Plugin…")
def disable(ctx: CommandContext, name: str | None = None) -> None:
    """Disable a plugin without uninstalling it: it is stopped at once and everything it
    added (commands, key bindings, menu entries, decorations) is removed."""
    if name is None:
        recs = [r for r in _records(ctx) if r.state != "disabled"]
        _pick(ctx, recs, lambda r: disable(ctx, r.name), "Disable plugin…", "No enabled plugins")
        return
    rec = _named(ctx, name)
    if rec is None:
        return
    _host(ctx).disable(name)
    ctx.window.set_status_message(f"Disabled {rec.title}")


@commands.command("plugins.uninstall", title="Plugins: Uninstall Plugin…")
def uninstall(ctx: CommandContext, name: str | None = None) -> None:
    """Uninstall a plugin installed from a URL: stop it, move its folder to the Recycle Bin
    and remove it from the installed list (asks first)."""
    if name is None:
        recs = [r for r in _records(ctx) if not r.builtin]
        _pick(
            ctx, recs, lambda r: uninstall(ctx, r.name), "Uninstall plugin…", "No installed plugins"
        )
        return
    rec = _named(ctx, name)
    if rec is None:
        return
    if rec.builtin:
        ctx.window.show_error(f"{rec.title} is built in — disable it instead")
        return
    from untitled3000.ui import dialogs

    if not dialogs.confirm(
        ctx.window,
        f"Uninstall the plugin {rec.title}?\n\nIts folder goes to the Recycle Bin:\n{rec.path}",
        action="Uninstall",
    ):
        return
    _host(ctx).manager.uninstall(name)


@commands.command("plugins.update", title="Plugins: Update Plugins…")
def update(ctx: CommandContext, name: str | None = None) -> None:
    """Update a plugin to its newest version tag (or its branch's newest commit); `name`
    `"*"` = every update the last check found. Without a name: pick from those updates
    ("Update all" first), or check now when none is known."""
    from untitled3000.ui.palette import QuickItem

    host = _host(ctx)
    mgr = host.manager
    if name == "*":
        if mgr.updates:
            mgr.update(sorted(mgr.updates))
        else:
            mgr.check_updates()
        return
    if name is not None:
        if _named(ctx, name) is not None:
            mgr.update([name])
        return
    if not mgr.updates:
        mgr.check_updates()
        return
    ups = sorted(mgr.updates.values(), key=lambda u: u.name)
    items = [QuickItem(f"Update all ({len(ups)})", "", [u.name for u in ups])]
    items += [QuickItem(u.name, f"{u.current} → {u.latest}", [u.name]) for u in ups]
    ctx.window.quick_panel().show(items, lambda it: mgr.update(it.payload), placeholder="Update…")


@commands.command("plugins.check_updates", title="Plugins: Check for Updates")
def check_updates(ctx: CommandContext) -> None:
    """Ask the plugins' repositories for newer version tags (git ls-remote — nothing is
    downloaded or changed). Found updates are offered, never installed silently (unless
    `plugins.auto_update` is on)."""
    _host(ctx).manager.check_updates()


# -- for plugin authors ---------------------------------------------------------------------
@commands.command("plugins.reload", title="Plugins: Reload Plugin…")
def reload(ctx: CommandContext, name: str | None = None) -> None:
    """Stop a plugin, re-read its plugin.json and code from disk and start it again — for
    plugin authors, after editing a plugin."""
    if name is None:
        recs = [r for r in _records(ctx) if r.state != "disabled"]
        _pick(ctx, recs, lambda r: reload(ctx, r.name), "Reload plugin…", "No enabled plugins")
        return
    rec = _named(ctx, name)
    if rec is None:
        return
    if _host(ctx).reload(name):
        ctx.window.set_status_message(f"Reloaded {rec.title}")
    else:
        ctx.window.show_error(f"{rec.title}: {rec.error or rec.state} (Plugins: Show Log)")


@commands.command("plugins.show_log", title="Plugins: Show Log")
def show_log(ctx: CommandContext) -> None:
    """Open the Plugins log in a tab: what plugins wrote, why one could not load, the
    tracebacks of plugin errors. The tab follows new entries while it is open."""
    _host(ctx).manager.show_log(ctx.window)


@commands.command("plugins.open_folder", title="Plugins: Open Plugins Folder")
def open_plugins_folder(ctx: CommandContext, name: str | None = None) -> None:
    """Open the folder of a plugin (`name`) or the folder of the installed plugins in the
    file manager."""
    if name is not None:
        rec = _named(ctx, name)
        if rec is not None:
            open_folder(rec.path)
        return
    folder = ctx.app.paths.plugins_dir
    folder.mkdir(parents=True, exist_ok=True)
    open_folder(folder)
