"""The Claude Code hooks of the agent changes review (``docs/dev/agent-changes.md``).

Each hook is a few lines handing a fact to the store (``app.agent_changes``, created on
first use); none blocks the GUI thread (store calls run on the ``AsyncRuntime``, results
come back through the Dispatcher):

* **prompt** — ``TerminalManager.before_prompt``: right before the editor types a prompt
  into Claude Code (sent at once or later from the queue) a ``prompt`` checkpoint is taken
  and awaited; the prompt is typed after it (or after :data:`GATE_TIMEOUT_S`, or a failure:
  a prompt is never lost because of the review);
* **openDiff** — ``ClaudeBridgeService.open_diff_listeners``: the file's bytes when Claude
  Code proposes a change, before it can write it → ``record_pre_image(..., "source")``;
* **watcher** — a subscriber of the project index's tree events (the one tree watch of the
  project, already filtered by the index's ignore rules: ``exclude`` + ``.gitignore``):
  file changes while a Claude Code session of this project is connected and the project
  has a checkpoint → ``note_changed``; a ``Rescan`` only refreshes the pane;
* **turn end** — ``TerminalManager.on_turn_end`` (a heuristic, ``TurnWatch``): Claude Code
  looks idle again after a prompt the editor submitted → a ``turn_end`` checkpoint;
* **Claude Code hooks** — ``ClaudeBridgeService.on_hook`` (``core/claude_hooks.py``, HTTP
  hooks of the ``claude`` the editor started): ``UserPromptSubmit`` — also a prompt typed
  straight into Claude Code — → a ``prompt`` checkpoint before Claude Code works on it (its
  answer waits for the checkpoint); ``Stop`` → the turn end. The prompt the editor's gate
  already took a checkpoint for is not taken twice (the gate's mark, consumed by the next
  prompt hook of that terminal within :data:`GATE_MATCH_S`); once a terminal's ``claude``
  sent a hook event its ``Stop`` is the turn end and the heuristic is ignored for it
  (until its Claude Code session disconnects).

A project whose tree is not watched (WSL, a share, ``files.watch.force_polling``, a failed
native watch: no tree events) is **scanned** instead (:meth:`AgentHooks.unwatched_scan`,
``services/agent_changes/scan.py``): before the turn-end checkpoint and when the pane lists
the changes; the files modified since the newest checkpoint are noted under the watcher's
rule (``should_note``, the index's ignore rule, the store's exclusions).

``agent_changes.enabled`` false turns all of them off (``agent_changes.cli_hooks`` false:
the Claude Code hooks only).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import TYPE_CHECKING, Any

from untitled3000.core.agent_changes import MAX_FILES
from untitled3000.core.agent_review import prompt_label, should_note, tree_note_paths
from untitled3000.core.agent_scan import needs_scan
from untitled3000.core.async_bridge import run_async
from untitled3000.core.paths import path_key
from untitled3000.core.watch import Rescan
from untitled3000.ui.agent_changes import work

if TYPE_CHECKING:
    from untitled3000.core.agent_changes import Checkpoint, Origin
    from untitled3000.core.claude_hooks import HookEvent
    from untitled3000.core.watch import TreeEvent
    from untitled3000.services.agent_changes.scan import ScanResult
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

ENABLED_SETTING = "agent_changes.enabled"
CLI_HOOKS_SETTING = "agent_changes.cli_hooks"
#: seconds a prompt waits for its checkpoint at most (then it is typed anyway)
GATE_TIMEOUT_S = 20.0
#: tree events of one burst above which the filtering runs off the GUI thread
BIG_BURST = 500
#: seconds after the gate opened in which the prompt hook of that terminal is the gate's
#: prompt (its checkpoint is taken already): the gate's wait + typing, with a margin
GATE_MATCH_S = GATE_TIMEOUT_S + 40.0


class AgentHooks:
    """The hooks of one window. ``changed(root, new_checkpoint)`` asks the pane to refresh."""

    def __init__(self, frame: MainFrame, changed: Callable[[Path, bool], None]) -> None:
        self.frame = frame
        self.app = frame.app
        self.changed = changed
        self.known: dict[str, bool] = {}  # root key -> the project has a checkpoint
        self._asking: set[str] = set()
        self._indexes: dict[str, tuple[Any, Callable[[TreeEvent], None]]] = {}
        self._events: dict[str, list[TreeEvent]] = {}
        self._subs: list[Any] = []
        self._wanted: dict[str, Path] = {}  # root key -> root: projects whose index to watch
        self._terminal: Any = None
        self._bridge: Any = None
        self._turn_sub: Any = None
        self._settings_sub: Any = None
        self.attached = False  # the hooks are in place (agent_changes.enabled)
        self.closed = False
        #: checkpoints whose range a scan could not cover completely (the pane says so)
        self.scan_cut: set[str] = set()
        self.clock: Callable[[], float] = time.monotonic
        #: terminal id -> (root, when the gate opened): a prompt the editor sends
        self._gates: dict[str, tuple[Path, float]] = {}
        #: terminal id -> root: its claude sends hook events (Stop ends its turns)
        self._hooked: dict[str, Path] = {}

    # -- set-up -------------------------------------------------------------------------------
    def enabled(self) -> bool:
        return bool(self.app.settings.get(ENABLED_SETTING, True))

    def hook(self) -> None:
        """After every subsystem is installed (the terminal and the bridge are others).
        The hooks are attached only while ``agent_changes.enabled`` is true; off, the
        terminal, the bridge and the watcher run exactly as without the review."""
        ext = self.frame.ext
        if ext.has("terminal") and hasattr(ext.get("terminal"), "on_turn_end"):
            self._terminal = ext.get("terminal")
        if ext.has("claude_bridge") and hasattr(ext.get("claude_bridge"), "open_diff_listeners"):
            self._bridge = ext.get("claude_bridge")
        self._settings_sub = self.app.settings.subscribe(self._settings_changed)
        # the project index is created after the workspace is shown (and again after it was
        # pruned); a Claude Code session may connect to a project not watched yet
        listeners = getattr(self.app, "index_listeners", None)
        if listeners is not None:
            listeners.append(self._index_created)
        if self._bridge is not None and hasattr(self._bridge, "client_listeners"):
            self._bridge.client_listeners.append(self._client_changed)
        self.sync_enabled()

    def _index_created(self, root: Path, _index: Any) -> None:
        if path_key(root) in self._wanted:
            self.watch(root)

    def _client_changed(self, root: Path) -> None:
        if self.connected(root):
            self.watch(root)
        # a terminal whose Claude Code session left: the next claude there may come without
        # working hooks (an untrusted folder, an old version) — the heuristic is back
        self._forget_hooks(root, keep=self._served(root))

    def _served(self, root: Path) -> set[str] | None:
        """Terminal ids of ``root`` with a connected Claude Code session (None = unknown)."""
        b = self._bridge.bridge_of(root) if self._bridge is not None else None
        if b is None or not b.connected:
            return set()
        clients, endpoints = getattr(b, "clients", None), getattr(b, "endpoints", None)
        if clients is None or endpoints is None:
            return None
        return {tid for c in clients() if (ep := endpoints.get(c.endpoint)) for tid in ep.targets}

    def _forget_hooks(
        self, root: Path | None = None, keep: AbstractSet[str] | None = frozenset()
    ) -> None:
        """Drop the hook state of ``root``'s terminals (all: ``root=None``) except
        ``keep`` (``None``: keep all)."""
        if keep is None:
            return
        key = path_key(root) if root is not None else None
        for tid, (r, _at) in list(self._gates.items()):
            if tid not in keep and (key is None or path_key(r) == key):
                del self._gates[tid]
        for tid, r in list(self._hooked.items()):
            if tid not in keep and (key is None or path_key(r) == key):
                del self._hooked[tid]

    def _settings_changed(self, keys: set[str]) -> None:
        if ENABLED_SETTING in keys or any(ENABLED_SETTING.startswith(k + ".") for k in keys):
            self.sync_enabled()

    def sync_enabled(self) -> None:
        """Attach or detach the hooks to follow the setting."""
        on = self.enabled() and not self.closed
        if on == self.attached:
            return
        self.attached = on
        term, bridge = self._terminal, self._bridge
        if on:
            if term is not None:
                term.before_prompt = self.before_prompt
                self._turn_sub = term.on_turn_end(self.turn_ended)
            if bridge is not None:
                bridge.open_diff_listeners.append(self.open_diff)
                if hasattr(bridge, "on_hook"):
                    bridge.on_hook = self.hook_event
            for root in list(self._wanted.values()):
                self.watch(root)
            return
        if term is not None and term.before_prompt == self.before_prompt:
            term.before_prompt = None
        if self._turn_sub is not None:
            self._turn_sub.dispose()
            self._turn_sub = None
        if bridge is not None and self.open_diff in bridge.open_diff_listeners:
            bridge.open_diff_listeners.remove(self.open_diff)
        if bridge is not None and getattr(bridge, "on_hook", None) == self.hook_event:
            bridge.on_hook = None
        self._forget_hooks()
        for idx, fn in self._indexes.values():
            if fn in idx.listeners:
                idx.listeners.remove(fn)
        self._indexes.clear()
        self._events.clear()

    def close(self) -> None:
        self.closed = True
        self.sync_enabled()
        listeners = getattr(self.app, "index_listeners", None)
        if listeners is not None and self._index_created in listeners:
            listeners.remove(self._index_created)
        bridge = self._bridge
        if bridge is not None and self._client_changed in getattr(bridge, "client_listeners", []):
            bridge.client_listeners.remove(self._client_changed)
        if self._settings_sub is not None:
            self._settings_sub.dispose()
            self._settings_sub = None
        for sub in self._subs:
            sub.dispose()
        self._subs.clear()

    # -- checkpoints ------------------------------------------------------------------------
    def new_checkpoint(
        self,
        root: Path,
        origin: Origin,
        label: str = "",
        then: Callable[[Checkpoint | None], None] | None = None,
        scan: work.Scan | None = None,
    ) -> None:
        """Take a checkpoint on the runtime; ``then(cp or None)`` on the GUI thread.
        ``scan`` (an unwatched project): look for changed files first and note them against
        the checkpoint that is the newest until then (:func:`work.checkpoint_after_scan`)."""
        svc = self.app.agent_changes

        def done(cp: Checkpoint | None) -> None:
            if cp is None:  # skipped: a newer checkpoint came during the scan
                if not self.closed:
                    self.changed(root, False)
                if then is not None:
                    then(None)
                return
            self.known[path_key(root)] = True
            if not self.closed:
                self.watch(root)
                self.changed(root, True)
            if then is not None:
                then(cp)

        def failed(exc: BaseException) -> None:
            log.warning("agent changes: no checkpoint for %s: %s", root, exc)
            if then is not None:
                then(None)

        if scan is None:
            run_async(
                self.app.runtime,
                self.app.dispatcher,
                svc.new_checkpoint(root, label=label, origin=origin),
                on_done=done,
                on_error=failed,
            )
            return

        def scanned(result: tuple[Checkpoint | None, work.ScanOutcome]) -> None:
            self.scanned(result[1])
            done(result[0])

        run_async(
            self.app.runtime,
            self.app.dispatcher,
            work.checkpoint_after_scan(svc, root, scan, label=label, origin=origin),
            on_done=scanned,
            on_error=failed,
        )

    def before_prompt(
        self, _terminal_id: str, root: Path | None, text: str, proceed: Callable[[], None]
    ) -> None:
        """The prompt hook: a ``prompt`` checkpoint, awaited, then the prompt is typed."""
        if root is None or not self.enabled():
            proceed()
            return
        self._gates[_terminal_id] = (root, self.clock())  # its prompt hook is not a new prompt
        timer = self.app.dispatcher.call_later(GATE_TIMEOUT_S, proceed)

        def then(_cp: Checkpoint | None) -> None:
            timer.cancel()
            proceed()

        try:
            self.new_checkpoint(root, "prompt", prompt_label(text), then)
        except Exception:
            timer.cancel()  # the manager types the prompt itself
            raise

    def turn_ended(self, terminal_id: str, root: Path | None) -> None:
        """The turn-end hook (heuristic): a ``turn_end`` checkpoint — in a project whose
        tree is not watched after a scan for what the turn changed. Ignored for a terminal
        whose ``claude`` sends hook events (its ``Stop`` hook is the turn end)."""
        if terminal_id in self._hooked:
            log.debug("agent changes: turn end of %s comes from its Stop hook", terminal_id)
            return
        if root is not None and self.enabled() and not self.closed:
            self.new_checkpoint(root, "turn_end", scan=self.unwatched_scan(root))

    def hook_event(
        self, terminal_id: str, root: Path, event: HookEvent, done: Callable[[], None]
    ) -> None:
        """A Claude Code hook of ``terminal_id``'s ``claude`` (``core/claude_hooks.py``):
        ``prompt`` → a ``prompt`` checkpoint (in an unwatched project after a scan), then
        ``done()`` — unless it is the prompt the editor's gate took one for; ``stop`` →
        ``done()`` at once, then the turn end."""
        if self.closed or not self.enabled() or not self.app.settings.get(CLI_HOOKS_SETTING, True):
            done()
            return
        self._hooked[terminal_id] = root
        if event.kind == "stop":
            done()
            self.new_checkpoint(root, "turn_end", scan=self.unwatched_scan(root))
            return
        gate = self._gates.pop(terminal_id, None)
        if gate is not None and self.clock() - gate[1] <= GATE_MATCH_S:
            done()  # the editor's prompt: its checkpoint was taken by the gate
            return
        try:
            self.new_checkpoint(
                root,
                "prompt",
                prompt_label(event.prompt),
                lambda _cp: done(),
                scan=self.unwatched_scan(root),
            )
        except Exception:
            done()
            raise

    # -- projects without tree events --------------------------------------------------------
    def unwatched_scan(self, root: Path) -> work.Scan | None:
        """The scan for files modified since a time, for a project whose tree watch is set
        up but not native (WSL, a network share, ``force_polling``, a failed watch). None —
        nothing to scan: a watched project (its events are the source), a watch not set up
        yet, no index, the hooks off, or nothing would be noted (``should_note``: no Claude
        Code session of this project connected; the checkpoint is the scan's own start)."""
        if not self.attached or self.closed:
            return None
        idx = self.app.index_of(root)
        if idx is None or not needs_scan(
            watch_started=bool(getattr(idx, "watch_started", False)),
            tree_watched=bool(getattr(idx, "tree_watched", True)),
        ):
            return None
        if not should_note(
            enabled=self.enabled(), connected=self.connected(root), has_checkpoint=True
        ):
            return None
        store = self.app.agent_changes
        rules = getattr(idx, "rules", None)
        patterns = (*getattr(rules, "excludes", ()), *getattr(store, "history_exclude", ()))
        max_files = int(getattr(store, "max_files", MAX_FILES))
        ignored = idx.is_ignored

        async def scan(since_ms: int) -> ScanResult:
            from untitled3000.services.agent_changes.scan import modified_since

            return await modified_since(
                root, since_ms, ignored=ignored, patterns=patterns, max_files=max_files
            )

        return scan

    def scanned(self, outcome: work.ScanOutcome) -> None:
        """Remember whether the range of the scanned checkpoint was covered (GUI thread)."""
        if outcome.checkpoint_id is None:
            return
        if outcome.complete:
            self.scan_cut.discard(outcome.checkpoint_id)
        else:
            self.scan_cut.add(outcome.checkpoint_id)

    # -- openDiff ---------------------------------------------------------------------------
    def open_diff(self, root: Path, path: Path, data: bytes | None, as_of_ms: int) -> None:
        """The openDiff hook: the file's bytes before Claude Code's proposed change."""
        if not self.enabled():
            return
        run_async(
            self.app.runtime,
            self.app.dispatcher,
            self.app.agent_changes.record_pre_image(root, path, data, "source", as_of_ms=as_of_ms),
            on_error=lambda e: log.warning("agent changes: pre-image not recorded: %s", e),
        )

    # -- the watcher ------------------------------------------------------------------------
    def watch(self, root: Path) -> None:
        """Subscribe to the tree events of ``root``'s project index (once per index; only
        while the review is enabled — the project is remembered for later)."""
        key = path_key(root)
        self._wanted[key] = root
        if not self.attached:
            return
        idx = self.app.index_of(root)
        old = self._indexes.get(key)
        if idx is None or (old is not None and old[0] is idx):
            return
        if old is not None and old[1] in old[0].listeners:
            old[0].listeners.remove(old[1])

        def listener(ev: TreeEvent) -> None:
            if not self.connected(root):  # nothing will be noted: no work per event
                if isinstance(ev, Rescan):
                    self.changed(root, False)
                return
            queue = self._events.setdefault(key, [])
            queue.append(ev)
            if len(queue) == 1:
                self.app.dispatcher.post(lambda: self._drain(root, idx))

        idx.listeners.append(listener)
        self._indexes[key] = (idx, listener)

    def connected(self, root: Path) -> bool:
        bridge = self._bridge
        b = bridge.bridge_of(root) if bridge is not None else None
        return b is not None and bool(b.connected)

    def _drain(self, root: Path, idx: Any) -> None:
        key = path_key(root)
        events = self._events.pop(key, [])
        if self.closed or not events:
            return
        if not (self.enabled() and self.connected(root)):
            if any(isinstance(ev, Rescan) for ev in events):
                self.changed(root, False)
            return
        if len(events) > BIG_BURST:  # a checkout / install: filter off the GUI thread

            async def work() -> tuple[list[Path], bool]:
                return await asyncio.to_thread(tree_note_paths, events, idx.is_ignored)

            run_async(
                self.app.runtime,
                self.app.dispatcher,
                work(),
                on_done=lambda r: self._filtered(root, *r) if not self.closed else None,
                on_error=lambda e: log.warning("agent changes: filtering events failed: %s", e),
            )
            return
        self._filtered(root, *tree_note_paths(events, idx.is_ignored))

    def _filtered(self, root: Path, paths: list[Path], rescan: bool) -> None:
        key = path_key(root)
        enabled, connected = self.enabled(), self.connected(root)
        if paths and enabled and connected and key not in self.known:
            self._ask_known(root, paths)  # after a restart: does it have a checkpoint?
            paths = []
        known = self.known.get(key, False)
        if paths and should_note(enabled=enabled, connected=connected, has_checkpoint=known):
            self.app.agent_changes.note_changed(root, *paths)
            self.changed(root, False)
        if rescan:
            self.changed(root, False)

    def _ask_known(self, root: Path, paths: list[Path]) -> None:
        key = path_key(root)
        if key in self._asking:
            return
        self._asking.add(key)

        def done(cps: list[Checkpoint]) -> None:
            self._asking.discard(key)
            self.known[key] = self.known.get(key, False) or bool(cps)
            if self.known[key] and not self.closed and self.connected(root):
                self.app.agent_changes.note_changed(root, *paths)
                self.changed(root, False)

        def failed(_exc: BaseException) -> None:
            self._asking.discard(key)

        run_async(
            self.app.runtime,
            self.app.dispatcher,
            self.app.agent_changes.checkpoints(root),
            on_done=done,
            on_error=failed,
        )
