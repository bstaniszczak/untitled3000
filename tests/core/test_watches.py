from __future__ import annotations

from untitled3000.core.watches import WatchList


def test_watch_list() -> None:
    w = WatchList()
    a = w.add(" x + 1 ")
    assert a is not None and a.expression == "x + 1"
    assert w.add("   ") is None
    b = w.add("len(items)")
    c = w.add("self")
    assert b is not None and c is not None
    w.move(c.id, 0)
    assert [x.expression for x in w.items()] == ["self", "x + 1", "len(items)"]
    edited = w.edit(a.id, "x * 2")
    assert edited is not None and edited.id == a.id and w.get(a.id) == edited
    assert w.edit(b.id, "") is None and len(w) == 2  # blank edit removes
    assert w.remove(c.id) and not w.remove(c.id)
    back = WatchList.from_json([*w.to_json(), 3, "y"])
    assert back.to_json() == ["x * 2", "y"]
    w.clear()
    assert len(w) == 0 and WatchList.from_json(None).to_json() == []
