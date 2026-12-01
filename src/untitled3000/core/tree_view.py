"""Plugin tree views (Plugin API 1.3.0): the pure rules.

A plugin makes a tree with ``ctx.tree_view(view_id, provider=...)``; the editor shows it in a
dockable pane of every window (``ui/plugins/trees.py``). What can be decided without a
window lives here:

* **Checks** — :func:`check_item` / :func:`check_children`: the provider's items validated
  (``TypeError`` for a wrong type, ``ValueError`` for a wrong value) into frozen
  :class:`Node` records (the plugin's own object kept in :attr:`Node.item`).
* **The model** — :class:`TreeModel`: the loaded levels (children per parent id, shared by
  every window's tree), loading on demand with a generation per level (a late answer of a
  superseded load is dropped), errors as a level state, and refresh: a refreshed level and
  every level below it become *stale* — still shown, loaded again when shown next.
* **Reconciling** — :func:`reconcile`: what to delete and insert so that a shown list of
  ids becomes a new one while the rows that stay keep their place (and so their expanded
  state, selection and scroll): the longest run of ids in the same order stays.
* **State** — :class:`TreeState`: expanded / collapsed ids, the selection and the first
  visible row of one window's tree; JSON for the session (:meth:`TreeState.to_json`,
  :meth:`TreeState.from_json`), :func:`should_expand`.
* **Filter** — :func:`filter_levels`: the loaded items whose label contains the query (case
  ignored) and their ancestors.
"""

from __future__ import annotations

import bisect
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

TREE_ICONS: tuple[str, ...] = (
    "folder",
    "file",
    "database",
    "schema",
    "server",
    "table",
    "view",
    "column",
    "key",
    "index",
    "sequence",
    "function",
    "trigger",
    "user",
    "lock",
    "signal",
    "bus",
    "issue",
    "bug",
    "task",
    "warning",
    "error",
    "info",
    "check",
    "circle",
    "dot",
    "star",
    "play",
)
"""The icon names of ``api.TREE_ICONS`` (the same tuple; a test keeps them equal)."""

MAX_ID = 1000  # characters of an item id
MAX_TEXT = 10_000  # characters of a label / description / tooltip / context
MAX_DATA_BYTES = 64 * 1024  # an item's data as JSON
MAX_STATE_IDS = 5000  # expanded / collapsed ids kept per view in the session
DESCRIPTION_SEPARATOR = " — "


# == items ===================================================================================
@dataclass(frozen=True, slots=True)
class Node:
    """A checked :class:`~untitled3000.api.TreeItem`; ``item`` is the plugin's object (handed
    back to its hooks)."""

    id: str
    label: str
    description: str | None = None
    icon: str | None = None
    tooltip: str | None = None
    collapsible: bool = False
    expanded: bool = False
    context: str | None = None
    data: Any = field(default=None, compare=False)
    item: Any = field(default=None, compare=False, repr=False)

    @property
    def text(self) -> str:
        """The row's text: the label, then the description."""
        label = self.label.replace("\n", " ")
        if self.description:
            return f"{label}{DESCRIPTION_SEPARATOR}{self.description.replace('\n', ' ')}"
        return label

    def payload(self, view: str) -> dict[str, Any]:
        """``item`` as a context menu command gets it."""
        return {
            "id": self.id,
            "label": self.label,
            "context": self.context,
            "data": self.data,
            "view": view,
        }


def _text(obj: Any, name: str, *, optional: bool, limit: int = MAX_TEXT) -> str | None:
    value = getattr(obj, name, None)
    if value is None and optional:
        return None
    if not isinstance(value, str):
        raise TypeError(f"TreeItem.{name} must be a str, not {type(value).__name__}")
    if len(value) > limit:
        raise ValueError(f"TreeItem.{name} is longer than {limit} characters")
    return value


def _flag(obj: Any, name: str) -> bool:
    value = getattr(obj, name, False)
    if not isinstance(value, bool):
        raise TypeError(f"TreeItem.{name} must be True or False, not {type(value).__name__}")
    return value


def check_data(value: Any) -> Any:
    """``value`` when it is JSON data (dict with str keys, list, tuple, str, int, float,
    bool, None; no NaN) of at most :data:`MAX_DATA_BYTES`."""
    todo = [value]
    while todo:
        v = todo.pop()
        if isinstance(v, dict):
            if not all(isinstance(k, str) for k in v):
                raise TypeError("TreeItem.data must be JSON data: keys must be strings")
            todo.extend(v.values())
        elif isinstance(v, list | tuple):
            todo.extend(v)
    try:
        text = json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as e:
        raise TypeError(f"TreeItem.data must be JSON data: {e}") from None
    if len(text.encode("utf-8")) > MAX_DATA_BYTES:
        raise ValueError(f"TreeItem.data is larger than {MAX_DATA_BYTES // 1024} KB as JSON")
    return value


def check_item(obj: Any) -> Node:
    """A provider's item (an ``api.TreeItem`` or anything with its attributes) as a
    :class:`Node`."""
    if obj is None or isinstance(obj, str | bytes | Mapping):
        raise TypeError(f"a tree item must be an api.TreeItem, not {type(obj).__name__}")
    item_id = _text(obj, "id", optional=False, limit=MAX_ID)
    assert item_id is not None
    if not item_id:
        raise ValueError("TreeItem.id must not be empty")
    label = _text(obj, "label", optional=False)
    assert label is not None
    icon = getattr(obj, "icon", None)
    if icon is not None and icon not in TREE_ICONS:
        raise ValueError(f"TreeItem.icon {icon!r} is not one of api.TREE_ICONS")
    return Node(
        id=item_id,
        label=label,
        description=_text(obj, "description", optional=True) or None,
        icon=icon,
        tooltip=_text(obj, "tooltip", optional=True) or None,
        collapsible=_flag(obj, "collapsible"),
        expanded=_flag(obj, "expanded"),
        context=_text(obj, "context", optional=True),
        data=check_data(getattr(obj, "data", None)),
        item=obj,
    )


def check_children(result: Any) -> list[Node]:
    """What ``provider.children`` returned (a list / tuple of items) as nodes; two siblings
    with one id are an error."""
    if isinstance(result, str | bytes | Mapping) or not isinstance(result, Sequence):
        raise TypeError(f"children must return a list of api.TreeItem, not {type(result).__name__}")
    out: list[Node] = []
    seen: set[str] = set()
    for i, obj in enumerate(result):
        try:
            node = check_item(obj)
        except (TypeError, ValueError) as e:
            raise type(e)(f"item {i}: {e}") from None
        if node.id in seen:
            raise ValueError(f"item {i}: the id {node.id!r} is there twice")
        seen.add(node.id)
        out.append(node)
    return out


# == the model ===============================================================================
type LevelState = Literal["loading", "ready", "error"]
type ParentId = str | None  # None: the top level


@dataclass(slots=True)
class Level:
    """The children of one parent as loaded (or being loaded)."""

    state: LevelState = "loading"
    nodes: list[Node] = field(default_factory=list)
    error: str = ""
    gen: int = 0  # the generation of the newest load
    pending: bool = False  # a load runs
    stale: bool = False  # refreshed: shown as it is, loaded again when shown next


#: ``load(parent, gen)``: start loading the children of ``parent`` (None: the top level);
#: the answer comes back through :meth:`TreeModel.arrived` / :meth:`TreeModel.failed`.
Loader = Callable[[Node | None, int], None]


class TreeModel:
    """The loaded levels of one tree view, shared by every window's tree.

    ``changed(parent_id)`` is called when a level got its answer (or failed); a window's tree
    then shows that level again (:func:`reconcile`)."""

    def __init__(self, load: Loader, changed: Callable[[ParentId], None]) -> None:
        self._load = load
        self._changed = changed
        self._levels: dict[ParentId, Level] = {}
        self._nodes: dict[str, Node] = {}
        self._parent: dict[str, ParentId] = {}
        self._gen = 0
        self.duplicates: list[str] = []  # ids seen under two parents (the newer wins)

    # -- reading ------------------------------------------------------------------------------
    def level(self, parent: ParentId) -> Level | None:
        return self._levels.get(parent)

    def node(self, item_id: str) -> Node | None:
        return self._nodes.get(item_id)

    def parent_of(self, item_id: str) -> ParentId:
        return self._parent.get(item_id)

    def path_to(self, item_id: str) -> list[str] | None:
        """The ids from a top-level item down to ``item_id`` (None: not loaded)."""
        if item_id not in self._nodes:
            return None
        path = [item_id]
        seen = {item_id}
        parent = self._parent.get(item_id)
        while parent is not None:
            if parent in seen:  # pragma: no cover - a cycle cannot be built
                return None
            seen.add(parent)
            path.append(parent)
            parent = self._parent.get(parent)
        path.reverse()
        return path

    def loaded(self) -> dict[ParentId, list[Node]]:
        """Every level that has nodes (ready or stale)."""
        return {p: lv.nodes for p, lv in self._levels.items() if lv.nodes}

    # -- loading ------------------------------------------------------------------------------
    def ensure(self, parent: ParentId, *, retry: bool = False) -> Level:
        """The level of ``parent``, loading it when it was never loaded or is stale (and no
        load runs); ``retry``: also when its last load failed (the user expanded it again)."""
        lv = self._levels.get(parent)
        if lv is None:
            lv = self._levels[parent] = Level()
        again = lv.state == "loading" or lv.stale or (retry and lv.state == "error")
        if again and not lv.pending:
            if lv.state == "error":
                lv.state = "loading"
            self._start(parent, lv)
        return self._levels[parent]

    def refresh(self, parent: ParentId = None) -> bool:
        """Load the level of ``parent`` again now and mark every level below it stale (each
        loads again when it is shown next). False when ``parent`` was never loaded."""
        lv = self._levels.get(parent)
        if lv is None:
            return False
        for p in self._below(parent):
            self._levels[p].stale = True
        lv.stale = True
        lv.pending = False  # an older load's answer is dropped (its generation)
        self._start(parent, lv)
        return True

    def _below(self, parent: ParentId) -> list[str]:
        """The ids of the loaded levels under ``parent``."""
        out: list[str] = []
        todo = [n.id for n in self._levels[parent].nodes] if parent in self._levels else []
        while todo:
            pid = todo.pop()
            lv = self._levels.get(pid)
            if lv is not None:
                out.append(pid)
                todo.extend(n.id for n in lv.nodes)
        return out

    def _start(self, parent: ParentId, lv: Level) -> None:
        self._gen += 1
        lv.gen = self._gen
        lv.pending = True
        node = self._nodes.get(parent) if parent is not None else None
        if parent is not None and node is None:
            lv.pending = False
            lv.state, lv.error = "error", "the item is gone"
            return
        self._load(node, lv.gen)

    def arrived(self, parent: ParentId, gen: int, result: Any) -> bool:
        """The answer of load ``gen`` of ``parent``'s children; a bad answer makes the level
        an error (``ValueError`` / ``TypeError`` re-raised after that, for the log). False
        when the answer is late (the level was dropped or loaded again since)."""
        lv = self._levels.get(parent)
        if lv is None or lv.gen != gen:
            return False
        try:
            nodes = check_children(result)
        except (TypeError, ValueError) as e:
            self.failed(parent, gen, str(e))
            raise
        lv.pending = False
        lv.stale = False
        lv.state = "ready"
        lv.error = ""
        new_ids = {n.id for n in nodes}
        for old in lv.nodes:
            # an item that moved to another parent meanwhile is that parent's now
            if old.id not in new_ids and self._parent.get(old.id, parent) == parent:
                self._drop(old.id)
        lv.nodes = nodes
        moved_from: list[ParentId] = []
        for n in nodes:
            if n.id in self._nodes and n.id in self._parent and self._parent[n.id] != parent:
                # under two parents (or moved): the newer answer wins, the older level
                # loses the row, so every id is in one place only
                before = self._parent[n.id]
                self.duplicates.append(n.id)
                old_lv = self._levels.get(before)
                if old_lv is not None:
                    old_lv.nodes = [o for o in old_lv.nodes if o.id != n.id]
                    if before not in moved_from:
                        moved_from.append(before)
            self._nodes[n.id] = n
            self._parent[n.id] = parent
        for before in moved_from:
            self._changed(before)
        self._changed(parent)
        return True

    def failed(self, parent: ParentId, gen: int, message: str) -> bool:
        """Load ``gen`` of ``parent``'s children failed: the level shows ``message``."""
        lv = self._levels.get(parent)
        if lv is None or lv.gen != gen:
            return False
        lv.pending = False
        lv.stale = False
        lv.state = "error"
        lv.error = message or "failed"
        for old in lv.nodes:
            self._drop(old.id)
        lv.nodes = []
        self._changed(parent)
        return True

    def _drop(self, item_id: str) -> None:
        """``item_id`` left its level: it and every level below it are forgotten."""
        lv = self._levels.pop(item_id, None)
        if self._nodes.get(item_id) is not None:
            del self._nodes[item_id]
            self._parent.pop(item_id, None)
        if lv is not None:
            for n in lv.nodes:
                if self._parent.get(n.id) == item_id:
                    self._drop(n.id)

    def clear(self) -> None:
        """Forget everything (answers still under way are dropped)."""
        self._levels.clear()
        self._nodes.clear()
        self._parent.clear()


# == reconciling =============================================================================
@dataclass(frozen=True, slots=True)
class Plan:
    """How shown rows become new ones: delete ``removed`` (ids), then insert ``inserts``
    (``(index in the new list, id)``, in increasing index order); ``kept`` stay."""

    removed: tuple[str, ...]
    inserts: tuple[tuple[int, str], ...]
    kept: frozenset[str]


def reconcile(old: Sequence[str], new: Sequence[str]) -> Plan:
    """The fewest deletions and insertions that turn the id list ``old`` into ``new``
    (both without duplicates): the longest subsequence of common ids in the same order in
    both stays (O(n log n))."""
    where = {item_id: i for i, item_id in enumerate(old)}
    common = [item_id for item_id in new if item_id in where]
    # the longest increasing subsequence of their old positions, in new order
    positions = [where[c] for c in common]
    tails: list[int] = []  # smallest tail position of a run of each length
    tail_at: list[int] = []  # index into ``common`` of that tail
    back: list[int] = [-1] * len(common)
    for i, pos in enumerate(positions):
        k = bisect.bisect_left(tails, pos)
        if k == len(tails):
            tails.append(pos)
            tail_at.append(i)
        else:
            tails[k] = pos
            tail_at[k] = i
        back[i] = tail_at[k - 1] if k > 0 else -1
    kept: set[str] = set()
    i = tail_at[-1] if tail_at else -1
    while i >= 0:
        kept.add(common[i])
        i = back[i]
    removed = tuple(item_id for item_id in old if item_id not in kept)
    inserts = tuple((i, item_id) for i, item_id in enumerate(new) if item_id not in kept)
    return Plan(removed, inserts, frozenset(kept))


# == state ===================================================================================
@dataclass(slots=True)
class TreeState:
    """One window's state of a tree view: ``expanded`` ids (the user expanded them),
    ``collapsed`` ids (items shown expanded by default that the user collapsed), the
    ``selected`` id and the ``top`` (first visible) row's id."""

    expanded: set[str] = field(default_factory=set)
    collapsed: set[str] = field(default_factory=set)
    selected: str | None = None
    top: str | None = None

    def expanded_now(self, node: Node, on: bool) -> None:
        """The user expanded (``on``) or collapsed ``node``."""
        if on:
            self.expanded.add(node.id)
            self.collapsed.discard(node.id)
        else:
            self.expanded.discard(node.id)
            if node.expanded:
                self.collapsed.add(node.id)

    def forget(self, ids: Iterable[str]) -> None:
        """These items are gone."""
        for item_id in ids:
            self.expanded.discard(item_id)
            self.collapsed.discard(item_id)
            if self.selected == item_id:
                self.selected = None
            if self.top == item_id:
                self.top = None

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.expanded:
            out["expanded"] = sorted(self.expanded)[:MAX_STATE_IDS]
        if self.collapsed:
            out["collapsed"] = sorted(self.collapsed)[:MAX_STATE_IDS]
        if self.selected is not None:
            out["selected"] = self.selected
        if self.top is not None:
            out["top"] = self.top
        return out

    @classmethod
    def from_json(cls, raw: object) -> TreeState:
        """A state from a session; anything unexpected is left out."""
        if not isinstance(raw, Mapping):
            return cls()

        def ids(key: str) -> set[str]:
            value = raw.get(key)
            if not isinstance(value, list):
                return set()
            return {v for v in value[:MAX_STATE_IDS] if isinstance(v, str) and v}

        def one(key: str) -> str | None:
            value = raw.get(key)
            return value if isinstance(value, str) and value else None

        return cls(ids("expanded"), ids("collapsed"), one("selected"), one("top"))


def should_expand(node: Node, state: TreeState) -> bool:
    """Whether ``node`` is shown expanded: the user's choice, else its own default."""
    if not node.collapsible:
        return False
    if node.id in state.expanded:
        return True
    return node.expanded and node.id not in state.collapsed


# == filter ==================================================================================
def filter_levels(
    levels: Mapping[ParentId, Sequence[Node]], query: str
) -> tuple[dict[ParentId, list[Node]], set[str]]:
    """The loaded tree cut down to the items whose label contains ``query`` (case
    ignored) and their ancestors: ``(children per parent, ids of the matches)``. An empty
    query keeps everything (no matches)."""
    q = query.strip().casefold()
    if not q:
        return {p: list(ns) for p, ns in levels.items()}, set()
    matches: set[str] = set()
    keep: set[str] = set()
    parent_of: dict[str, ParentId] = {}
    for p, nodes in levels.items():
        for n in nodes:
            parent_of.setdefault(n.id, p)
            if q in n.label.casefold():
                matches.add(n.id)
    for item_id in matches:
        cur: ParentId = item_id
        while cur is not None and cur not in keep:
            keep.add(cur)
            cur = parent_of.get(cur)
    out: dict[ParentId, list[Node]] = {}
    for p, nodes in levels.items():
        if p is not None and p not in keep:
            continue
        shown = [n for n in nodes if n.id in keep]
        if shown:
            out[p] = shown
    return out, matches
