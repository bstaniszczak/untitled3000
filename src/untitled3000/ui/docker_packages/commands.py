"""``docker.*`` commands of the container packages (``frame.ext.get("docker_sitepackages")``,
:class:`~untitled3000.ui.docker_packages.controller.PackagesController`)."""

from __future__ import annotations

from typing import Any

from untitled3000.core.commands import CommandContext, CommandSet

COMMANDS = CommandSet(owner="builtin")


def _ctl(ctx: CommandContext) -> Any:  # PackagesController
    return ctx.window.ext.get("docker_sitepackages")


def _installed(ctx: CommandContext) -> bool:
    return ctx.window is not None and ctx.window.ext.has("docker_sitepackages")


def _copying(ctx: CommandContext) -> bool:
    if not _installed(ctx):
        return False
    info = _ctl(ctx).known(ctx.window.project_root)
    return info is not None and info.job is not None


@COMMANDS.command(
    "docker.refresh_python_packages",
    title="Docker: Refresh Container Python Packages",
    is_enabled=_installed,
)
def refresh_python_packages(ctx: CommandContext) -> None:
    """Copy the Python packages (site-packages and other non-mounted ``sys.path`` folders)
    of the project's compose service into the local cache and point the language server
    (basedpyright ``extraPaths``) at them — imports such as Django resolve and go to
    definition opens the library's files. Run it again after ``pip install`` into a running
    container; a rebuilt image is noticed by itself. Asks which service when several
    qualify (``docker.service``)."""
    _ctl(ctx).refresh(ctx.window)


@COMMANDS.command(
    "docker.cancel_python_packages",
    title="Docker: Cancel Copying Container Python Packages",
    is_enabled=_copying,
)
def cancel_python_packages(ctx: CommandContext) -> None:
    """Stop copying the container's packages (also: click the progress in the status bar);
    the copy made before stays in use."""
    if not _ctl(ctx).cancel(ctx.window.project_root):
        ctx.window.set_status_message("Nothing is being copied")


@COMMANDS.command(
    "docker.clear_python_packages",
    title="Docker: Clear Container Python Packages",
    is_enabled=_installed,
)
def clear_python_packages(ctx: CommandContext) -> None:
    """Delete this project's copies of the container's packages (frees the disk space) and
    stop using them; automatic refreshes and the offer in the status bar stop until you copy
    them again with *Docker: Refresh Container Python Packages*."""
    _ctl(ctx).clear(ctx.window)


@COMMANDS.command(
    "docker.dismiss_python_packages",
    title="Docker: Stop Offering Container Python Packages",
    is_enabled=_installed,
)
def dismiss_python_packages(ctx: CommandContext) -> None:
    """Stop offering (status bar, Docker pane) to copy the container's Python packages in
    this project, e.g. when the imports are meant to stay unresolved; *Docker: Refresh
    Container Python Packages* still copies them."""
    _ctl(ctx).dismiss(ctx.window)
