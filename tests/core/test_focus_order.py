"""FocusOrder: most recently focused first, with a base item that never leaves (no wx)."""

from __future__ import annotations

from untitled3000.core.focus_order import FocusOrder


class Item:
    """Equal to every other Item: the order must compare by identity."""

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Item)

    __hash__ = object.__hash__


def test_base_is_the_head_at_first() -> None:
    base = Item()
    order = FocusOrder(base)
    assert order.head() is base
    assert list(order) == [base] and len(order) == 1


def test_touch_moves_an_item_to_the_front() -> None:
    a, b, c = Item(), Item(), Item()
    order = FocusOrder(a)
    order.add(b)
    order.add(c)
    assert order.head() is a  # added, not focused
    assert order.touch(c)
    assert [i is x for i, x in zip(order, [c, a, b], strict=True)] == [True] * 3
    assert not order.touch(c)  # already the head
    assert order.touch(a)
    assert order.head() is a


def test_touch_adds_a_new_item() -> None:
    a, b = Item(), Item()
    order = FocusOrder(a)
    assert order.touch(b)
    assert b in order and len(order) == 2


def test_add_twice_keeps_one_entry() -> None:
    a, b = Item(), Item()
    order = FocusOrder(a)
    order.add(b)
    order.add(b)
    assert len(order) == 2


def test_removing_the_head_returns_to_the_previously_focused() -> None:
    a, b, c = Item(), Item(), Item()
    order = FocusOrder(a)
    order.touch(b)
    order.touch(c)
    assert order.remove(c)
    assert order.head() is b
    assert not order.remove(a)  # the base stays
    assert not order.remove(Item())  # unknown
    assert not order.remove(a) and a in order
    order.touch(a)
    assert not order.remove(b)  # not the head: the head is unchanged
    assert order.head() is a and len(order) == 1


def test_head_skips_items_that_are_not_alive() -> None:
    a, b, c = Item(), Item(), Item()
    order = FocusOrder(a)
    order.touch(b)
    order.touch(c)
    dead = {id(c)}
    assert order.head(lambda i: id(i) not in dead) is b
    dead.add(id(b))
    assert order.head(lambda i: id(i) not in dead) is a
    assert order.head(lambda i: False) is a  # the base as the last resort
    assert len(order) == 3  # nothing was removed
