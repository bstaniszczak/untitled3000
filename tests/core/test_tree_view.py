"""Plugin tree views (Plugin API 1.3.0): the pure rules of ``core/tree_view.py`` — item checks,
the shared model (lazy levels, generations, refresh, errors), reconciling shown rows, the
session state and the filter. The manifest's ``contributes.tree_views`` / ``menus`` are
tested at the end. The tree in a window: tests/ui/test_plugin_trees_ui.py."""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any

import pytest

from untitled3000 import api
from untitled3000.core import tree_view as tv
from untitled3000.core.plugin_manifest import ManifestError, parse_manifest


def item(item_id: str, label: str | None = None, **kw: Any) -> api.TreeItem:
    return api.TreeItem(item_id, label if label is not None else item_id, **kw)


# == checks ==================================================================================
def test_icons_match_the_api() -> None:
    assert tv.TREE_ICONS == api.TREE_ICONS
    assert len(set(tv.TREE_ICONS)) == len(tv.TREE_ICONS)


def test_check_item_keeps_everything() -> None:
    it = item(
        "db1/users",
        "users",
        description="1,204 rows",
        icon="table",
        tooltip="public.users",
        collapsible=True,
        expanded=True,
        context="table",
        data={"schema": "public", "n": [1, 2]},
    )
    node = tv.check_item(it)
    assert node.id == "db1/users"
    assert node.text == "users — 1,204 rows"
    assert (node.icon, node.tooltip, node.context) == ("table", "public.users", "table")
    assert node.collapsible and node.expanded
    assert node.item is it
    assert node.payload("sql.databases") == {
        "id": "db1/users",
        "label": "users",
        "context": "table",
        "data": {"schema": "public", "n": [1, 2]},
        "view": "sql.databases",
    }
    assert tv.check_item(item("x", "a\nb", description="c\nd")).text == "a b — c d"
    assert tv.check_item(item("x", description="")).description is None


@dataclass
class Duck:  # not an api.TreeItem, but has its attributes
    id: str
    label: str


def test_check_item_accepts_any_object_with_the_attributes() -> None:
    assert tv.check_item(Duck("a", "A")).label == "A"


@pytest.mark.parametrize(
    ("bad", "error"),
    [
        ("a string", TypeError),
        ({"id": "a", "label": "a"}, TypeError),
        (None, TypeError),
        (item(""), ValueError),
        (api.TreeItem(1, "x"), TypeError),  # type: ignore[arg-type]
        (api.TreeItem("a", None), TypeError),  # type: ignore[arg-type]
        (item("a", icon="rocket"), ValueError),  # type: ignore[arg-type]
        (item("a", collapsible=1), TypeError),  # type: ignore[arg-type]
        (item("a", context=3), TypeError),  # type: ignore[arg-type]
        (item("a", data={1: 2}), TypeError),
        (item("a", data=float("nan")), TypeError),
        (item("a", data=object()), TypeError),
        (item("a", data="x" * (tv.MAX_DATA_BYTES + 1)), ValueError),
        (item("x" * (tv.MAX_ID + 1)), ValueError),
    ],
)
def test_check_item_refuses(bad: Any, error: type[Exception]) -> None:
    with pytest.raises(error):
        tv.check_item(bad)


def test_check_children() -> None:
    nodes = tv.check_children([item("a"), item("b")])
    assert [n.id for n in nodes] == ["a", "b"]
    assert tv.check_children(()) == []
    for bad in ("ab", None, {"a": 1}, item("a")):
        with pytest.raises(TypeError):
            tv.check_children(bad)
    with pytest.raises(ValueError, match="item 1: the id 'a' is there twice"):
        tv.check_children([item("a"), item("a")])
    with pytest.raises(ValueError, match="item 0: "):
        tv.check_children([item("a", icon="nope")])  # type: ignore[arg-type]


# == the model ===============================================================================
class Harness:
    """A model whose loads wait until the test answers them."""

    def __init__(self) -> None:
        self.loads: list[tuple[str | None, int]] = []
        self.changed: list[str | None] = []
        self.model = tv.TreeModel(self._load, self.changed.append)

    def _load(self, parent: tv.Node | None, gen: int) -> None:
        self.loads.append((parent.id if parent else None, gen))

    def answer(self, parent: str | None, items: Any) -> bool:
        gen = next(g for p, g in reversed(self.loads) if p == parent)
        return self.model.arrived(parent, gen, items)


def test_levels_load_once_on_demand() -> None:
    h = Harness()
    m = h.model
    assert m.level(None) is None
    lv = m.ensure(None)
    assert lv.state == "loading" and lv.pending
    m.ensure(None)  # still loading: no second load
    assert len(h.loads) == 1
    assert h.answer(None, [item("a", collapsible=True), item("b")])
    assert h.changed == [None]
    lv = m.ensure(None)
    assert lv.state == "ready" and [n.id for n in lv.nodes] == ["a", "b"]
    assert len(h.loads) == 1  # loaded: not again
    m.ensure("a")
    assert h.loads[-1][0] == "a"
    h.answer("a", [item("a/1")])
    assert m.path_to("a/1") == ["a", "a/1"]
    assert m.parent_of("a/1") == "a"
    assert m.node("a/1") is not None
    assert m.path_to("nope") is None
    assert set(m.loaded()) == {None, "a"}


def test_a_late_answer_is_dropped() -> None:
    h = Harness()
    m = h.model
    m.ensure(None)
    first_gen = h.loads[0][1]
    h.answer(None, [item("a")])
    m.refresh()
    assert not m.arrived(None, first_gen, [item("old")])  # superseded
    assert h.answer(None, [item("b")])
    assert [n.id for n in m.ensure(None).nodes] == ["b"]
    assert m.node("a") is None  # gone with its level


def test_errors_are_a_level_state_and_retry_on_demand() -> None:
    h = Harness()
    m = h.model
    m.ensure(None)
    gen = h.loads[-1][1]
    assert m.failed(None, gen, "connection refused")
    lv = m.ensure(None)
    assert (lv.state, lv.error, lv.nodes) == ("error", "connection refused", [])
    assert len(h.loads) == 1  # not again by itself
    m.ensure(None, retry=True)
    assert len(h.loads) == 2
    with pytest.raises(TypeError):
        h.answer(None, "not a list")
    lv = m.ensure(None)
    assert lv.state == "error" and "children must return a list" in lv.error


def test_refresh_keeps_rows_and_marks_the_levels_below_stale() -> None:
    h = Harness()
    m = h.model
    assert not m.refresh()  # never loaded: nothing
    m.ensure(None)
    h.answer(None, [item("a", collapsible=True), item("b", collapsible=True)])
    m.ensure("a")
    h.answer("a", [item("a/1", collapsible=True)])
    m.ensure("a/1")
    h.answer("a/1", [item("a/1/x")])
    n_loads = len(h.loads)
    assert m.refresh("a")
    assert len(h.loads) == n_loads + 1  # only "a" now
    lv = m.level("a")
    assert lv is not None and lv.stale and lv.pending
    assert [n.id for n in lv.nodes] == ["a/1"]  # still shown meanwhile
    below = m.level("a/1")
    assert below is not None and below.stale and not below.pending
    h.answer("a", [item("a/1", collapsible=True), item("a/2")])
    assert m.level("a/1") is below  # kept (it is still there)
    m.ensure("a/1")  # shown again: loads again
    assert h.loads[-1][0] == "a/1"
    h.answer("a/1", [item("a/1/y")])
    assert m.node("a/1/x") is None and m.node("a/1/y") is not None
    # an item that went away takes its levels with it
    m.refresh("a")
    h.answer("a", [item("a/2")])
    assert m.level("a/1") is None and m.node("a/1/y") is None


def test_ensure_of_a_dropped_parent_is_an_error() -> None:
    h = Harness()
    lv = h.model.ensure("ghost")
    assert lv.state == "error"
    assert not h.loads


def test_duplicate_ids_under_two_parents_are_noted() -> None:
    h = Harness()
    m = h.model
    m.ensure(None)
    h.answer(None, [item("a", collapsible=True), item("b", collapsible=True)])
    m.ensure("a")
    h.answer("a", [item("x")])
    m.ensure("b")
    h.answer("b", [item("x")])
    assert m.duplicates == ["x"]
    assert m.parent_of("x") == "b"


def test_an_id_under_two_parents_is_in_one_place_only() -> None:
    h = Harness()
    m = h.model
    changed: list[Any] = []
    m.ensure(None)
    h.answer(None, [item("a", collapsible=True), item("b", collapsible=True)])
    m.ensure("a")
    h.answer("a", [item("x"), item("y")])
    m.ensure("b")
    m._changed = changed.append  # pyright: ignore[reportAttributeAccessIssue]
    h.answer("b", [item("x")])
    lv_a, lv_b = m.level("a"), m.level("b")
    assert lv_a is not None and lv_b is not None
    assert [n.id for n in lv_a.nodes] == ["y"]  # the newer answer wins: x left a
    assert [n.id for n in lv_b.nodes] == ["x"]
    assert changed == ["a", "b"]  # a's rows are updated too


def test_an_item_moved_to_another_parent_survives_the_old_parents_reload() -> None:
    h = Harness()
    m = h.model
    m.ensure(None)
    h.answer(None, [item("a", collapsible=True), item("b", collapsible=True)])
    m.ensure("a")
    h.answer("a", [item("x", collapsible=True)])
    m.ensure("x")
    h.answer("x", [item("x/1")])
    m.ensure("b")
    h.answer("b", [item("x", collapsible=True)])  # moved from a to b
    m.refresh("a")
    h.answer("a", [])  # a no longer lists it
    assert m.node("x") is not None and m.parent_of("x") == "b"
    assert m.node("x/1") is not None  # its loaded children stay too
    lv_b = m.level("b")
    assert lv_b is not None and [n.id for n in lv_b.nodes] == ["x"]


def test_clear_drops_late_answers() -> None:
    h = Harness()
    h.model.ensure(None)
    h.model.clear()
    assert not h.answer(None, [item("a")])


# == reconcile ===============================================================================
def _apply(old: list[str], plan: tv.Plan) -> list[str]:
    rows = [x for x in old if x not in plan.removed]
    for i, x in plan.inserts:
        rows.insert(i, x)
    return rows


@pytest.mark.parametrize(
    ("old", "new", "kept"),
    [
        ([], ["a", "b"], set()),
        (["a", "b"], [], set()),
        (["a", "b", "c"], ["a", "b", "c"], {"a", "b", "c"}),
        (["a", "b", "c"], ["a", "x", "c"], {"a", "c"}),
        (["a", "b", "c"], ["c", "a", "b"], {"a", "b"}),
        (["a", "b", "c", "d"], ["d", "c", "b", "a"], {"a"}),
        (["a", "b"], ["x", "a", "y", "b", "z"], {"a", "b"}),
    ],
)
def test_reconcile(old: list[str], new: list[str], kept: set[str]) -> None:
    plan = tv.reconcile(old, new)
    assert _apply(old, plan) == new
    assert len(plan.kept) == len(kept)
    if len(kept) > 1 or not kept:
        assert set(plan.kept) == kept


def test_reconcile_random() -> None:
    rnd = random.Random(7)
    for _ in range(300):
        pool = [f"i{n}" for n in range(12)]
        old = rnd.sample(pool, rnd.randint(0, 12))
        new = rnd.sample(pool, rnd.randint(0, 12))
        plan = tv.reconcile(old, new)
        assert _apply(old, plan) == new
        # what stays is in the same order in both
        stay_old = [x for x in old if x in plan.kept]
        stay_new = [x for x in new if x in plan.kept]
        assert stay_old == stay_new


def test_reconcile_is_fast_for_big_levels() -> None:
    old = [f"t{n}" for n in range(20_000)]
    new = [*old[:5000], "fresh", *old[5001:]]
    plan = tv.reconcile(old, new)
    assert plan.removed == ("t5000",) and plan.inserts == ((5000, "fresh"),)


# == state ===================================================================================
def test_state_follows_the_user_and_the_defaults() -> None:
    st = tv.TreeState()
    plain = tv.check_item(item("a", collapsible=True))
    open_default = tv.check_item(item("b", collapsible=True, expanded=True))
    leaf = tv.check_item(item("c", expanded=True))
    assert not tv.should_expand(plain, st)
    assert tv.should_expand(open_default, st)
    assert not tv.should_expand(leaf, st)  # not collapsible
    st.expanded_now(plain, True)
    st.expanded_now(open_default, False)
    assert tv.should_expand(plain, st) and not tv.should_expand(open_default, st)
    assert st.collapsed == {"b"}
    st.expanded_now(open_default, True)
    st.expanded_now(plain, False)
    assert st.expanded == {"b"} and st.collapsed == set()  # plain's default: nothing kept
    st.selected, st.top = "b", "b"
    st.forget(["b"])
    assert (st.expanded, st.selected, st.top) == (set(), None, None)


def test_state_json_round_trip() -> None:
    st = tv.TreeState({"b", "a"}, {"c"}, "a", "b")
    raw = st.to_json()
    assert raw == {"expanded": ["a", "b"], "collapsed": ["c"], "selected": "a", "top": "b"}
    assert tv.TreeState.from_json(raw) == st
    assert tv.TreeState().to_json() == {}
    for junk in (None, [], "x", {"expanded": "a", "selected": 3, "top": ""}):
        assert tv.TreeState.from_json(junk) == tv.TreeState()
    assert tv.TreeState.from_json({"expanded": ["a", 1, "", None]}).expanded == {"a"}
    many = tv.TreeState({f"i{n}" for n in range(tv.MAX_STATE_IDS + 10)})
    assert len(many.to_json()["expanded"]) == tv.MAX_STATE_IDS


# == filter ==================================================================================
def test_filter_keeps_matches_and_their_ancestors() -> None:
    n = tv.check_item
    levels: dict[str | None, list[tv.Node]] = {
        None: [n(item("db1", collapsible=True)), n(item("db2", collapsible=True))],
        "db1": [n(item("db1/users", "users")), n(item("db1/orders", "orders"))],
        "db2": [n(item("db2/User_Roles", "User_Roles")), n(item("db2/x", "x"))],
    }
    shown, matches = tv.filter_levels(levels, "  USER ")
    assert matches == {"db1/users", "db2/User_Roles"}
    assert {p: [x.id for x in ns] for p, ns in shown.items()} == {
        None: ["db1", "db2"],
        "db1": ["db1/users"],
        "db2": ["db2/User_Roles"],
    }
    shown, matches = tv.filter_levels(levels, "db2")
    assert {p: [x.id for x in ns] for p, ns in shown.items()} == {None: ["db2"]}
    shown, matches = tv.filter_levels(levels, "")
    assert matches == set() and shown == levels
    assert tv.filter_levels(levels, "zzz") == ({}, set())


# == the manifest ============================================================================
def _manifest(**contributes: Any) -> dict[str, Any]:
    return {"name": "sql", "version": "1.0.0", "entry": "main:activate", "contributes": contributes}


def test_manifest_tree_views_and_menus() -> None:
    m = parse_manifest(
        _manifest(
            tree_views=[
                {"id": "databases", "title": " Databases "},
                {"id": "history", "title": "History", "placement": "bottom"},
            ],
            menus={
                "tree/sql.databases": [
                    {
                        "command": "sql.new_query",
                        "caption": "New Query",
                        "when": "tree_item_context == 'db'",
                    },
                    {"command": "sql.drop", "args": {"force": True}, "group": "danger"},
                ],
                "editor/context": [{"command": "sql.run"}],  # a later editor's menu
            },
        )
    )
    assert [(t.id, t.title, t.placement) for t in m.tree_views] == [
        ("databases", "Databases", "left"),
        ("history", "History", "bottom"),
    ]
    assert m.tree_view("history") is not None and m.tree_view("nope") is None
    entries = m.context_menu("tree/sql.databases")
    assert [(e.command, e.caption, dict(e.args), e.when, e.group) for e in entries] == [
        ("sql.new_query", "New Query", {}, "tree_item_context == 'db'", ""),
        ("sql.drop", None, {"force": True}, None, "danger"),
    ]
    assert m.context_menu("tree/sql.other") == []
    assert any("editor/context" in w for w in m.warnings)


@pytest.mark.parametrize(
    ("contributes", "problem"),
    [
        ({"tree_views": {}}, '"contributes.tree_views" must be a list'),
        ({"tree_views": ["x"]}, "tree_views[0]: must be an object"),
        ({"tree_views": [{"id": "Bad", "title": "T"}]}, '"id": "Bad" must be lower case'),
        ({"tree_views": [{"id": "a", "title": ""}]}, '"title" must be a non-empty string'),
        ({"tree_views": [{"id": "a", "title": "T", "placement": "top"}]}, '"placement": "top"'),
        (
            {"tree_views": [{"id": "a", "title": "T"}, {"id": "a", "title": "U"}]},
            'duplicate tree view id "a"',
        ),
        (
            {"tree_views": [{"id": "a", "title": "T"}], "panes": [{"id": "a", "title": "P"}]},
            'tree_views: "a" is the id of a pane too',
        ),
        ({"menus": []}, '"contributes.menus" must be an object'),
        ({"menus": {"tree/sql": []}}, 'must look like "tree/<plugin name>.<view id>"'),
        ({"menus": {"tree/sql.a": {}}}, 'menus["tree/sql.a"] must be a list'),
        ({"menus": {"tree/sql.a": [3]}}, "[0]: must be an object"),
        ({"menus": {"tree/sql.a": [{"caption": "x"}]}}, '"command" is missing'),
        ({"menus": {"tree/sql.a": [{"command": "a.b", "when": "&&"}]}}, "tree/sql.a"),
        ({"menus": {"tree/sql.a": [{"command": "a.b", "args": []}]}}, '"args" must be an object'),
        ({"menus": {"tree/sql.a": [{"command": "a.b", "group": 1}]}}, '"group" must be a string'),
        ({"menus": {"tree/sql.a": [{"command": "a.b", "caption": 1}]}}, '"caption" must be'),
    ],
)
def test_manifest_problems(contributes: dict[str, Any], problem: str) -> None:
    with pytest.raises(ManifestError) as e:
        parse_manifest(_manifest(**contributes))
    assert any(problem in p for p in e.value.problems), e.value.problems


def test_manifest_unknown_keys_are_warnings() -> None:
    m = parse_manifest(
        _manifest(
            tree_views=[{"id": "a", "title": "A", "icon": "x"}],
            menus={"tree/sql.a": [{"command": "a.b", "order": 1}]},
        )
    )
    assert len(m.warnings) == 2
