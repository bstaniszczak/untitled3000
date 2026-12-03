"""The managed esptool environment: a private virtual environment with esptool pinned to
:data:`ESPTOOL_VERSION`, built with the bundled uv on first use.

It reuses the plugin-environment machinery (:class:`~untitled3000.services.plugin_env.PluginEnvs`
— uv location, the project's variables dropped, uv's Python downloads kept out of the user's
folders, kill-on-cancel, nothing half-built left behind) with a folder of its own:
``<user cache>/mpy-tools/esptool/<key>/`` — a cache (deleting it only costs a rebuild). The
key hashes the requirement, so another pin builds a new environment and removes the old one.
esptool is GPL-2.0-or-later: it is only ever *run* as a separate program from there, never
imported by the editor or bundled with it. Never a system-wide install, never the project's
environment.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from collections.abc import Callable, Mapping
from pathlib import Path

from untitled3000.core.paths import cache_dir, path_key
from untitled3000.core.plugin_env import EnvSpec
from untitled3000.services.plugin_env import (
    EnvError,
    EnvInfo,
    PluginEnvs,
    UvLocator,
    find_uv,
)

log = logging.getLogger(__name__)

#: The ONE place the esptool version is pinned (exact; the newest stable at the time of
#: pinning). Bump it deliberately: the CLI spelling in ``core/mpy_flash.py`` and the output
#: parser are checked against this version.
ESPTOOL_VERSION = "5.7.0"
TOOLS_DIR = "mpy-tools"  # under the user cache folder
ENV_NAME = "esptool"


#: One lock per (event loop, normalised root): two :class:`EsptoolEnv` s over the same folder
#: must not build into, or delete, each other's environment.
_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)


def _root_lock(root: Path) -> asyncio.Lock:
    per_loop = _locks.setdefault(asyncio.get_running_loop(), {})
    return per_loop.setdefault(path_key(root), asyncio.Lock())


class FlashEnvError(Exception):
    """The esptool environment could not be prepared; ``str()`` is a readable reason
    (offline, uv missing …). Calling :meth:`EsptoolEnv.ensure` again retries."""


class EsptoolEnv:
    """The esptool environment under ``root`` (default ``<cache>/mpy-tools``).

    ``uv`` finds uv (default: :func:`~untitled3000.services.plugin_env.find_uv`); ``python``
    / ``env`` / ``version`` are passed to :class:`PluginEnvs` (tests: a fake uv);
    ``esptool_version`` overrides the pin (tests)."""

    def __init__(
        self,
        root: Path | None = None,
        *,
        uv: UvLocator | None = None,
        python: str | None = None,
        env: Mapping[str, str] | None = None,
        esptool_version: str = ESPTOOL_VERSION,
    ) -> None:
        self.root = root if root is not None else cache_dir() / TOOLS_DIR
        self.esptool_version = esptool_version
        self._envs = PluginEnvs(
            self.root,
            uv=uv if uv is not None else (lambda: find_uv()),
            python=python,
            env=env,
        )

    @property
    def spec(self) -> EnvSpec:
        return EnvSpec((f"esptool=={self.esptool_version}",))

    def info(self) -> EnvInfo:
        """The environment as it is on disk now (cheap, blocking); ``ready`` False when it
        has to be (re)built — first use, another pin, an interrupted build."""
        return self._envs.info(ENV_NAME, self.spec)

    @property
    def ready(self) -> bool:
        return self.info().ready

    async def ensure(self, progress: Callable[[str], None] | None = None) -> list[str]:
        """Make the environment ready (build it when needed) and return the argv prefix that
        runs esptool: ``[<env python>, "-m", "esptool"]``. ``progress`` gets uv's lines.
        Raises :class:`FlashEnvError`; cancelling the task kills uv and removes the
        half-built folder. Concurrent calls (also from other instances over the same root)
        build once."""
        async with _root_lock(self.root):
            info = await asyncio.to_thread(self.info)
            if not info.ready:
                if progress is not None:
                    progress(f"Preparing esptool {self.esptool_version} (first use)…")
                self.root.mkdir(parents=True, exist_ok=True)
                try:
                    info = await self._envs.ensure(ENV_NAME, self.root, self.spec, progress)
                except EnvError as e:
                    log.warning("esptool environment: %s", e)
                    raise FlashEnvError(
                        f"Could not prepare esptool {self.esptool_version}: {e}. "
                        "Check the connection and try again."
                    ) from None
            if info.python is None:
                raise FlashEnvError("The esptool environment has no interpreter.")
            return [str(info.python), "-m", "esptool"]

    async def remove(self) -> None:
        """Delete the environment (it is rebuilt on the next flash)."""
        async with _root_lock(self.root):
            await self._envs.remove(ENV_NAME)
