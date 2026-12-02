"""Editor tab groups without wx: the split layout tree and the tab strip geometry.

The editor area (``ui/tabs.py``) is a tree: a leaf is a tab group (an ``int`` id), a
:class:`Split` lays its children out side by side (``horizontal``) or stacked
(``vertical``) with relative ``ratios``. Everything here is pure so it is tested without a
window: inserting a group beside another, removing one (the tree is normalised: no
single-child splits, no split nested in one of the same orientation), the neighbour in a
direction, pixel rectangles + sashes for a size, dragging a sash, the drop zone of a point
over a group, (de)serialisation for the session, and the strip of tabs that fits a width
(overflow).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal

type Orientation = Literal["horizontal", "vertical"]  # horizontal = side by side
type Side = Literal["left", "right", "top", "bottom"]
type Rect = tuple[int, int, int, int]  # x, y, width, height


@dataclass(eq=False)
class Split:
    orientation: Orientation
    children: list[Node]
    ratios: list[float] = field(default_factory=list)

    def __post_init__(self) -> None:
        if len(self.ratios) != len(self.children):
            self.ratios = [1.0] * len(self.children)
        _normalise_ratios(self)


type Node = int | Split


def orientation_of(side: Side) -> Orientation:
    return "horizontal" if side in ("left", "right") else "vertical"


def _normalise_ratios(split: Split) -> None:
    rs = [r if r > 0 else 0.0 for r in split.ratios]
    total = sum(rs)
    if total <= 0:
        rs = [1.0] * len(split.children)
        total = float(len(rs)) or 1.0
    split.ratios = [r / total for r in rs]


def leaves(node: Node) -> list[int]:
    """Group ids in display order (left to right, top to bottom)."""
    if isinstance(node, int):
        return [node]
    out: list[int] = []
    for child in node.children:
        out.extend(leaves(child))
    return out


def normalise(node: Node) -> Node:
    """No single-child splits; a child split with its parent's orientation is merged into
    the parent (its ratios scaled); ratios sum to 1."""
    if isinstance(node, int):
        return node
    children: list[Node] = []
    ratios: list[float] = []
    for child, ratio in zip(node.children, node.ratios, strict=True):
        child = normalise(child)
        if isinstance(child, Split) and child.orientation == node.orientation:
            children.extend(child.children)
            ratios.extend(r * ratio for r in child.ratios)
        else:
            children.append(child)
            ratios.append(ratio)
    if len(children) == 1:
        return children[0]
    return Split(node.orientation, children, ratios)


def _parent_of(node: Node, gid: int) -> tuple[Split, int] | None:
    if isinstance(node, int):
        return None
    for i, child in enumerate(node.children):
        if child == gid and isinstance(child, int):
            return node, i
        found = _parent_of(child, gid)
        if found is not None:
            return found
    return None


def insert_beside(root: Node, target: int, new: int, side: Side) -> Node:
    """``new`` next to group ``target`` on ``side``; the two share ``target``'s space."""
    orient = orientation_of(side)
    after = side in ("right", "bottom")
    found = _parent_of(root, target)
    if found is not None and found[0].orientation == orient:
        split, i = found
        half = split.ratios[i] / 2
        split.ratios[i] = half
        at = i + 1 if after else i
        split.children.insert(at, new)
        split.ratios.insert(at, half)
        return normalise(root)
    pair: list[Node] = [target, new] if after else [new, target]
    replacement = Split(orient, pair, [0.5, 0.5])
    if found is None:  # target is the root leaf
        return replacement
    split, i = found
    split.children[i] = replacement
    return normalise(root)


def remove(root: Node, gid: int) -> Node | None:
    """The tree without group ``gid`` (its space goes to its siblings); None if it was the
    only group."""
    if root == gid and isinstance(root, int):
        return None
    found = _parent_of(root, gid)
    if found is None:
        return root
    split, i = found
    del split.children[i]
    del split.ratios[i]
    _normalise_ratios(split)
    return normalise(root)


def _path_to(node: Node, gid: int) -> list[tuple[Split, int]] | None:
    if isinstance(node, int):
        return [] if node == gid else None
    for i, child in enumerate(node.children):
        sub = _path_to(child, gid)
        if sub is not None:
            return [(node, i), *sub]
    return None


def neighbour(root: Node, gid: int, side: Side) -> int | None:
    """The group next to ``gid`` in direction ``side`` (the nearest leaf of the adjacent
    subtree), or None at the edge of the editor area."""
    path = _path_to(root, gid)
    if not path:
        return None
    orient = orientation_of(side)
    step = 1 if side in ("right", "bottom") else -1
    for split, i in reversed(path):
        j = i + step
        if split.orientation == orient and 0 <= j < len(split.children):
            ids = leaves(split.children[j])
            return ids[0] if step > 0 else ids[-1]
    return None


# -- geometry ---------------------------------------------------------------------------------
@dataclass(eq=False)
class Sash:
    """The gap between ``split.children[index]`` and ``[index + 1]``."""

    split: Split
    index: int
    rect: Rect
    span: int  # pixels shared by the split's children (without the sashes)


def _distribute(total: int, ratios: list[float]) -> list[int]:
    sizes: list[int] = []
    acc = 0.0
    done = 0
    for r in ratios:
        acc += r * total
        edge = round(acc)
        sizes.append(max(0, edge - done))
        done = edge
    if sizes:
        sizes[-1] += total - sum(sizes)
    return sizes


def compute(root: Node, rect: Rect, sash: int) -> tuple[dict[int, Rect], list[Sash]]:
    """Pixel rectangle of every group and the sashes between them."""
    rects: dict[int, Rect] = {}
    sashes: list[Sash] = []

    def walk(node: Node, r: Rect) -> None:
        if isinstance(node, int):
            rects[node] = r
            return
        x, y, w, h = r
        horizontal = node.orientation == "horizontal"
        n = len(node.children)
        length = w if horizontal else h
        span = max(0, length - sash * (n - 1))
        sizes = _distribute(span, node.ratios)
        pos = x if horizontal else y
        for i, (child, size) in enumerate(zip(node.children, sizes, strict=True)):
            walk(child, (pos, y, size, h) if horizontal else (x, pos, w, size))
            pos += size
            if i < n - 1:
                srect = (pos, y, sash, h) if horizontal else (x, pos, w, sash)
                sashes.append(Sash(node, i, srect, span))
                pos += sash

    walk(root, rect)
    return rects, sashes


def drag_sash(s: Sash, delta: int, min_size: int) -> None:
    """Move a sash by ``delta`` pixels (children keep at least ``min_size``)."""
    split, i = s.split, s.index
    if s.span <= 0:
        return
    a, b = split.ratios[i] * s.span, split.ratios[i + 1] * s.span
    lo = min(min_size, (a + b) / 2)
    d = max(-(a - lo), min(float(delta), b - lo))
    split.ratios[i] = (a + d) / s.span
    split.ratios[i + 1] = (b - d) / s.span


def drop_zone(width: int, height: int, x: int, y: int, edge: float = 0.25) -> Side | None:
    """Where a tab dropped at (x, y) over a group's page area goes: a side (split that
    group) when near an edge, None (into the group) in the middle."""
    if width <= 0 or height <= 0:
        return None
    fx, fy = x / width, y / height
    dist: dict[Side, float] = {"left": fx, "right": 1 - fx, "top": fy, "bottom": 1 - fy}
    side = min(dist, key=lambda k: dist[k])
    return side if dist[side] < edge else None


def side_rect(rect: Rect, side: Side | None) -> Rect:
    """The half of ``rect`` a drop on ``side`` would take (all of it for None)."""
    x, y, w, h = rect
    if side == "left":
        return (x, y, w // 2, h)
    if side == "right":
        return (x + w - w // 2, y, w // 2, h)
    if side == "top":
        return (x, y, w, h // 2)
    if side == "bottom":
        return (x, y + h - h // 2, w, h // 2)
    return rect


# -- session ----------------------------------------------------------------------------------
def to_json(node: Node, index: dict[int, int]) -> Any:
    """Nested lists for the session: a group is its position in ``index`` (group id →
    index of the saved group)."""
    if isinstance(node, int):
        return index[node]
    return {
        "orientation": node.orientation,
        "ratios": [round(r, 4) for r in node.ratios],
        "children": [to_json(c, index) for c in node.children],
    }


def from_json(data: Any, count: int) -> Node | None:
    """A saved tree over groups ``0..count-1`` (each exactly once), else None."""
    seen: list[int] = []

    def walk(d: Any) -> Node:
        if isinstance(d, int) and not isinstance(d, bool):
            if not 0 <= d < count or d in seen:
                raise ValueError(d)
            seen.append(d)
            return d
        if not isinstance(d, dict):
            raise ValueError(d)
        orient = d.get("orientation")
        kids = d.get("children")
        if orient not in ("horizontal", "vertical") or not isinstance(kids, list) or not kids:
            raise ValueError(d)
        ratios = d.get("ratios")
        children = [walk(k) for k in kids]
        rs: list[float] = []
        if isinstance(ratios, list) and len(ratios) == len(children):
            rs = [_ratio(r) for r in ratios]
        return Split(orient, children, rs)

    try:
        node = walk(data)
    except ValueError, RecursionError, OverflowError:  # OverflowError: float(10**400)
        return None
    if len(seen) != count:
        return None
    return normalise(node)


def _ratio(r: object) -> float:
    if isinstance(r, float) and not math.isfinite(r):
        raise ValueError(r)  # inf / NaN: the whole tree is invalid
    if isinstance(r, int | float) and not isinstance(r, bool) and r > 0:
        return float(r)
    return 0.0


def flat(orientation: Orientation, ratios: list[float], count: int) -> Node:
    """``count`` groups in one row / column (the session's ``LayoutState``)."""
    if count <= 1:
        return 0
    rs = list(ratios) if len(ratios) == count else []
    return Split(orientation, list(range(count)), rs)


def restrict(root: Node, keep: list[int]) -> Node | None:
    """A copy of the tree with only the groups in ``keep``."""
    node: Node | None = copy(root)
    for gid in leaves(root):
        if gid not in keep and node is not None:
            node = remove(node, gid)
    return node


def relabel(node: Node, ids: list[int]) -> Node:
    """Saved group indices → group ids (``ids[index]``)."""
    if isinstance(node, int):
        return ids[node]
    return Split(node.orientation, [relabel(c, ids) for c in node.children], list(node.ratios))


def copy(node: Node) -> Node:
    if isinstance(node, int):
        return node
    return Split(node.orientation, [copy(c) for c in node.children], list(node.ratios))


# -- tab strip --------------------------------------------------------------------------------
@dataclass
class Strip:
    first: int  # first visible tab
    xs: list[tuple[int, int]]  # (tab index, x) of the visible tabs
    overflow: bool


def strip(widths: list[int], avail: int, buttons: int, gap: int, first: int) -> Strip:
    """Which tabs fit ``avail`` pixels, starting at tab ``first``. When they don't all fit,
    ``buttons`` pixels go to the scroll arrows; ``first`` is pulled back so no space is
    wasted at the end. Only whole tabs are shown."""
    n = len(widths)
    total = sum(widths) + gap * max(0, n - 1)
    if total <= avail:
        return Strip(0, _place(widths, 0, avail, gap), False)
    room = max(0, avail - buttons)
    first = max(0, min(first, n - 1))
    while first > 0 and _fits(widths, first - 1, room, gap):
        first -= 1
    return Strip(first, _place(widths, first, room, gap), True)


def _fits(widths: list[int], first: int, room: int, gap: int) -> bool:
    tail = widths[first:]
    return sum(tail) + gap * max(0, len(tail) - 1) <= room


def _place(widths: list[int], first: int, room: int, gap: int) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    x = 0
    for i in range(first, len(widths)):
        if x + widths[i] > room and out:
            break
        out.append((i, x))
        x += widths[i] + gap
    return out


def scroll_to(widths: list[int], avail: int, buttons: int, gap: int, first: int, index: int) -> int:
    """``first`` adjusted so tab ``index`` is fully visible."""
    if index < 0 or index >= len(widths):
        return first
    first = min(max(first, 0), index)
    while True:  # ends at first == index at the latest (the first tab is always shown)
        s = strip(widths, avail, buttons, gap, first)
        if any(i == index for i, _ in s.xs):
            return s.first
        first += 1


def insert_index(spans: list[tuple[int, int, int]], x: int, count: int) -> int:
    """Where a tab dropped at ``x`` goes: before the first visible tab whose middle is
    right of ``x``. ``spans`` = (tab index, left, width) of the visible tabs."""
    for i, left, width in spans:
        if x < left + width // 2:
            return i
    if spans:
        return spans[-1][0] + 1
    return count
