"""Docker debugging commands (``docker.*`` around the debugger); they act on
``frame.ext.get("docker_debug")`` (:class:`~.controller.DockerDebugController`)."""

from __future__ import annotations

from typing import Any

from untitled3000.core.commands import CommandContext, CommandSet

COMMANDS = CommandSet(owner="builtin")


def _ctl(ctx: CommandContext) -> Any:  # DockerDebugController
    return ctx.window.ext.get("docker_debug")


def _available(ctx: CommandContext) -> bool:
    return ctx.window.ext.has("docker_debug") and ctx.window.project_root is not None


def _in_debug_mode(ctx: CommandContext) -> bool:
    return _available(ctx) and bool(_ctl(ctx).debug_services())


@COMMANDS.command(
    "docker.new_debug_config",
    title="Docker: New Debug Configuration…",
    is_enabled=_available,
)
def new_debug_config(
    ctx: CommandContext, template: str | None = None, service: str | None = None
) -> None:
    """Add a configuration for debugging Python inside a docker compose container to
    `.untitled/launch.json`: pick a template — Django `runserver` (with `--noreload`), the
    service's own command, pytest or the active script in a one-off container — and the
    service. The `pathMappings` come from the service's bind mounts; what cannot be mapped
    (named volumes, code baked into the image) is listed. `template`: `django`, `service`,
    `pytest` or `script`."""
    _ctl(ctx).new_config(template, service)


@COMMANDS.command(
    "docker.debug_service",
    title="Docker: Run Service in Debug Mode…",
    is_enabled=_available,
)
def debug_service(ctx: CommandContext, service: str | None = None) -> None:
    """Run a compose service under debugpy and attach the debugger: a Docker configuration
    from launch.json, or a service with its own command. A generated compose override (in the
    user cache, never in the project) replaces the command and publishes the debug port on
    127.0.0.1 only; `docker compose -f <yours> -f <override> up -d <service>` starts it."""
    _ctl(ctx).debug_service(service)


@COMMANDS.command(
    "docker.restart_debug_service",
    title="Docker: Restart Debug Service",
    is_enabled=_available,
)
def restart_debug_service(ctx: CommandContext) -> None:
    """Restart the service that runs in debug mode and attach again — needed after changing
    code, because Django's autoreloader is off under the debugger (`--noreload`). Same as
    Debug: Restart during a Docker debug session."""
    _ctl(ctx).restart_service()


@COMMANDS.command(
    "docker.restore_service",
    title="Docker: Run Service Normally Again",
    is_enabled=_in_debug_mode,
)
def restore_service(ctx: CommandContext, service: str | None = None) -> None:
    """Run a service that is in debug mode normally again: `docker compose up -d <service>`
    with your compose files only (the debug override is left out, the debug port closed)."""
    _ctl(ctx).restore(service)
