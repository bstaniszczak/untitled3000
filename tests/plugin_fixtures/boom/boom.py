"""Test fixture: a plugin whose activate() raises (must stay isolated)."""

from __future__ import annotations

from untitled3000 import api


def activate(ctx: api.PluginContext) -> None:
    ctx.log.info("about to fail")
    raise RuntimeError("boom in activate")
