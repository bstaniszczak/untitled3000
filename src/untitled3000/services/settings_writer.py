"""Writing one setting into a settings file in the background (Plugin API 1.3.0:
``ctx.settings.set`` / ``unset``).

:class:`SettingsWriter` edits the user settings file or a project's ``.untitled/project.json``
with ``core.plugin_host.edit_setting`` (the file's comments and layout stay), on the
:class:`~untitled3000.core.async_bridge.AsyncRuntime` loop with the file I/O in its
executor — never on the GUI thread. Writes to one file run one after another in the order
they were asked for. The text is read and written as bytes: line endings and a BOM stay;
the write is atomic (``core.jsonstore``).

After the write the new layer is read in the same worker (``after``), so the GUI can apply
it at once. wx-free.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.core.jsonstore import atomic_write_bytes
from untitled3000.core.paths import path_key
from untitled3000.core.plugin_host import edit_setting


def write_setting(
    file: Path, path: Sequence[str], value: Any, *, scope: str, remove: bool = False
) -> bool:
    """Edit ``file`` (blocking): the setting at ``path`` set to ``value`` (or removed);
    False when the text stayed the same (nothing written). A missing file is created
    (``remove``: left missing). Raises ``JsoncError`` (not valid JSONC), ``OSError``,
    ``UnicodeDecodeError``."""
    try:
        data = file.read_bytes()
    except FileNotFoundError:
        if remove:
            return False
        data = b""
    text = data.decode("utf-8")
    new = edit_setting(text, list(path), value, scope=scope, remove=remove)
    if new == text:
        return False
    if not text.strip() and not new.endswith("\n"):
        new += "\n"
    atomic_write_bytes(file, new.encode("utf-8"), user_file=True)  # may be a dotfiles link
    return True


class SettingsWriter:
    """Background writes of single settings, in order per file."""

    def __init__(self, runtime: AsyncRuntime) -> None:
        self._runtime = runtime
        self._locks: dict[str, asyncio.Lock] = {}  # loop thread only

    def write(
        self,
        file: Path,
        path: Sequence[str],
        value: Any,
        *,
        scope: str,
        remove: bool = False,
        after: Callable[[], Any] | None = None,
    ) -> concurrent.futures.Future[tuple[bool, Any]]:
        """Edit ``file`` in the background: ``(changed, after())`` — ``after`` runs in the
        same worker right after the write (e.g. reading the layer back), also when nothing
        changed; the future fails with the write's exception."""
        key = path_key(file)
        parts = list(path)

        async def go() -> tuple[bool, Any]:
            lock = self._locks.setdefault(key, asyncio.Lock())
            async with lock:
                loop = asyncio.get_running_loop()

                def work() -> tuple[bool, Any]:
                    changed = write_setting(file, parts, value, scope=scope, remove=remove)
                    return changed, after() if after is not None else None

                return await loop.run_in_executor(None, work)

        return self._runtime.submit(go())
