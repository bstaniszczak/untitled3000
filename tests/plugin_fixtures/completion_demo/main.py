"""SQL-like completions (test fixture) — uses only the stdlib and untitled3000.api.

Table names come at once (a cache); after ``<table>.`` the column names come from a
"backend" — a coroutine on the editor's loop, as a plugin with a real backend would await
``backend.request(...)``."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Sequence

from untitled3000 import api

TABLES = {"users": ("id", "name", "email"), "user_roles": ("user_id", "role"), "orders": ("id",)}
ASKED: list[str] = []  # what the editor asked for (read by the tests)
TABLE_BEFORE = re.compile(r"(\w+)\.(\w*)$")


async def columns_of(table: str) -> list[api.CompletionItem]:
    await asyncio.sleep(0.05)  # the backend's round trip
    return [
        api.CompletionItem(c, "field", detail=table, documentation=f"`{table}.{c}`")
        for c in TABLES.get(table, ())
    ]


def complete(
    view: api.View, pos: int
) -> Sequence[api.CompletionItem] | Awaitable[Sequence[api.CompletionItem]]:
    line = view.line_region(view.line_of(pos))
    before = view.substr(api.Region(line.begin, pos))
    m = TABLE_BEFORE.search(before)
    if m is not None:  # read what the coroutine needs here, on the GUI thread
        ASKED.append(f"columns:{m.group(1)}")
        return columns_of(m.group(1))
    ASKED.append("tables")
    return [
        api.CompletionItem(t, "class", detail="table", documentation=f"**{len(c)}** columns")
        for t, c in TABLES.items()
    ]


def activate(ctx: api.PluginContext) -> None:
    ctx.completion_provider(complete, syntaxes=["sql"], trigger_characters=["."], timeout=2.0)
