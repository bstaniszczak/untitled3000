"""A project's session in ``<project>/.untitled/local/`` (``core/session.py`` with a
``core/project_state.LocalState``): writing, the move from the user data folder, the
fallback, the read rule for two copies, moved projects and foreign sessions."""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core import project_state as ps
from untitled3000.core.paths import normalize_path
from untitled3000.core.session import (
    GroupState,
    NullSessionStore,
    Session,
    SessionStore,
    SidebarState,
    ViewState,
    session_key,
)
from untitled3000.core.textfile import TextFormat
from untitled3000.platform import IS_WINDOWS

FMT = TextFormat()


class Env:
    def __init__(self, tmp_path: Path, *, path_class: str = "local") -> None:
        self.data = tmp_path / "data"
        self.trusted: set[str] = set()
        self.root = normalize_path(tmp_path / "proj")
        self.root.mkdir(parents=True, exist_ok=True)
        self.path_class = path_class

    def local(self, data: Path | None = None) -> ps.LocalState:
        return ps.LocalState(
            data or self.data,
            is_trusted=lambda r: str(r) in self.trusted,
            path_class=lambda _p: self.path_class,  # pyright: ignore[reportArgumentType]
        )

    def store(self, data: Path | None = None) -> SessionStore:
        return SessionStore((data or self.data) / "sessions", local=self.local(data))

    def old_store(self) -> SessionStore:
        """An editor before this change: everything in the user data folder."""
        return SessionStore(self.data / "sessions")

    @property
    def project_file(self) -> Path:
        return self.root / ".untitled" / "local" / "session.json"

    @property
    def data_dir(self) -> Path:
        return self.data / "sessions" / session_key(self.root)


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def _session(root: Path, *tabs: ViewState, **kw: Any) -> Session:
    return Session(project_root=root, groups=[GroupState(list(tabs))], **kw)


def _dirty(root: Path, name: str, bid: str) -> ViewState:
    return ViewState(path=root / name, display_name=name, dirty=True, buffer_id=bid)


def test_save_writes_the_session_into_the_project_and_buffers_into_the_data_folder(
    env: Env,
) -> None:
    s = _session(env.root, _dirty(env.root, "a.py", "b1"), misc={"pane_layout": "L"})
    env.store().save(s, {"b1": ("unsaved", FMT)})
    doc = json.loads(env.project_file.read_text(encoding="utf-8"))
    assert doc["version"] == 1 and doc["misc"]["pane_layout"] == "L"
    assert doc["buffers_key"] == session_key(env.root)
    assert doc["signature"].startswith("hmac-sha256:")
    assert (env.root / ".untitled" / "local" / ".gitignore").is_file()
    assert (env.data_dir / "buffers" / "b1.txt").read_text(encoding="utf-8") == "unsaved"
    assert not (env.data_dir / "session.json").exists()
    assert env.store().session_file(env.root) == env.project_file
    loaded, buffers = env.store().load(env.root)
    assert loaded.misc["pane_layout"] == "L"
    assert buffers == {"b1": ("unsaved", FMT)}
    assert loaded.views()[0].dirty


def test_no_project_and_remote_projects_stay_in_the_data_folder(tmp_path: Path) -> None:
    env = Env(tmp_path, path_class="remote")
    env.store().save(_session(env.root, ViewState(path=env.root / "a.py")))
    assert (env.data_dir / "session.json").is_file()
    assert not (env.root / ".untitled").exists()
    store = env.store()
    store.save(
        Session(groups=[GroupState([ViewState(untitled_id="1", buffer_id="s1")])]),
        {"s1": ("scratch", FMT)},
    )
    assert (env.data / "sessions" / "__scratch__" / "session.json").is_file()
    assert store.session_file(None) == env.data / "sessions" / "__scratch__" / "session.json"


def test_first_open_moves_an_old_session_without_losing_buffers(env: Env) -> None:
    old = env.old_store()
    s = _session(env.root, _dirty(env.root, "a.py", "b1"), misc={"pane_layout": "OLD"})
    old.save(s, {"b1": ("from the old editor", FMT)})
    assert (env.data_dir / "session.json").is_file()

    store = env.store()
    loaded, buffers = store.load(env.root)  # read from the data folder
    assert loaded.misc["pane_layout"] == "OLD" and buffers["b1"][0] == "from the old editor"
    assert not env.project_file.exists()  # loading alone moves nothing
    # the next save (a restored hot-exit tab gets a new buffer id) completes the move
    loaded.groups[0].tabs[0].buffer_id = "b2"
    store.save(loaded, {"b2": ("from the old editor", FMT)})
    assert env.project_file.is_file()
    assert not (env.data_dir / "session.json").exists()
    assert sorted(p.name for p in (env.data_dir / "buffers").iterdir()) == ["b2.json", "b2.txt"]
    again, buffers = env.store().load(env.root)
    assert again.misc["pane_layout"] == "OLD" and buffers["b2"][0] == "from the old editor"


def test_an_interrupted_move_loses_nothing(env: Env) -> None:
    # crash between writing the project copy and removing the data copy: both exist
    old = env.old_store()
    old.save(_session(env.root, misc={"pane_layout": "OLD"}))
    env.store().save(_session(env.root, misc={"pane_layout": "NEW"}))
    old.save(_session(env.root, misc={"pane_layout": "OLD"}))  # an older editor saves again
    doc = json.loads((env.data_dir / "session.json").read_text(encoding="utf-8"))
    pdoc = json.loads(env.project_file.read_text(encoding="utf-8"))
    pdoc["saved_at"] = doc["saved_at"] + 1  # the project copy is the newer one
    _rewrite_signed(env, pdoc)
    loaded, _ = env.store().load(env.root)
    assert loaded.misc["pane_layout"] == "NEW"
    pdoc["saved_at"] = doc["saved_at"] - 1  # the data copy is newer (an older editor saved)
    _rewrite_signed(env, pdoc)
    loaded, _ = env.store().load(env.root)
    assert loaded.misc["pane_layout"] == "OLD"


def _rewrite_signed(env: Env, doc: dict[str, Any]) -> None:
    doc.pop("signature", None)
    doc["signature"] = env.local().signer.sign(doc)
    env.project_file.parent.mkdir(parents=True, exist_ok=True)
    env.project_file.write_text(json.dumps(doc), encoding="utf-8")


# --- which copy is read: the decision table of docs/dev/sessions.md -------------------------------

#: project copy (None / own / foreign) x data copy x trusted folder ->
#: the restored pane layout (None: none / dropped) and whether a save keeps the data copy
_TABLE = [
    (None, False, False, None, False),
    (None, False, True, None, False),
    (None, True, False, "DATA", False),  # the move from older versions
    (None, True, True, "DATA", False),
    ("own", False, False, "OWN", False),
    ("own", False, True, "OWN", False),
    ("own", True, False, "OWN", False),  # the newer own copy; the data copy is moved
    ("own", True, True, "OWN", False),
    ("foreign", False, False, None, False),  # sanitised: views only
    ("foreign", False, True, "FOREIGN", False),  # trusted: layout kept, paths restricted
    ("foreign", True, False, "DATA", True),  # the user's own copy wins and stays
    ("foreign", True, True, "DATA", True),
]


@pytest.mark.parametrize(("project", "data", "trusted", "restored", "kept"), _TABLE)
def test_which_copy_is_read_and_what_a_save_keeps(
    env: Env,
    project: str | None,
    data: bool,
    trusted: bool,
    restored: str | None,
    kept: bool,
) -> None:
    import time

    if data:
        env.old_store().save(_session(env.root, misc={"pane_layout": "DATA"}))
    if project == "own":
        doc = _session(env.root, misc={"pane_layout": "OWN"}).to_json()
        doc["saved_at"] = time.time() + 1
        _rewrite_signed(env, doc)
    elif project == "foreign":
        doc = _session(env.root, misc={"pane_layout": "FOREIGN"}).to_json()
        doc["saved_at"] = 9e15  # made to win every comparison
        env.project_file.parent.mkdir(parents=True, exist_ok=True)
        env.project_file.write_text(json.dumps(doc), encoding="utf-8")
    if trusted:
        env.trusted.add(str(env.root))
    store = env.store()
    session, _ = store.load(env.root)
    assert session.misc.get("pane_layout") == restored
    store.save(session)
    assert (env.data_dir / "session.json").is_file() == kept
    written = json.loads(env.project_file.read_text(encoding="utf-8"))
    assert env.local().signer.verify(written)
    if kept:  # the data copy is still the user's (never overwritten by the foreign one)
        doc = json.loads((env.data_dir / "session.json").read_text(encoding="utf-8"))
        assert doc["misc"]["pane_layout"] == "DATA"


def test_a_foreign_copy_with_a_future_time_stamp_never_costs_the_users_session(env: Env) -> None:
    mine = _session(
        env.root,
        ViewState(path=env.root / "a.py"),
        misc={"pane_layout": "MINE", "debug": {"watches": ["x"]}},
    )
    store = env.store()
    assert store.local is not None
    store.local.failed(env.root, PermissionError("read-only for a while"))
    store.save(mine)  # the user's session is in the data folder only
    assert (env.data_dir / "session.json").is_file() and not env.project_file.exists()
    doc = _session(env.root, misc={"pane_layout": "EVIL"}).to_json()
    doc["saved_at"] = 9e15
    env.project_file.parent.mkdir(parents=True)
    env.project_file.write_text(json.dumps(doc), encoding="utf-8")  # e.g. a git pull

    run = env.store()  # the next start
    loaded, _ = run.load(env.root)
    assert loaded.misc == mine.misc
    run.save(loaded)  # replaces the foreign copy, keeps the data copy
    assert (env.data_dir / "session.json").is_file()
    again, _ = env.store().load(env.root)  # own project copy now, holding the user's state
    assert again.misc == mine.misc


def test_old_editors_do_not_crash_on_a_moved_session(env: Env) -> None:
    env.store().save(_session(env.root, _dirty(env.root, "a.py", "b1")), {"b1": ("t", FMT)})
    session, buffers = env.old_store().load(env.root)  # no session.json there any more
    # the unsaved text comes back as a recovered tab: never lost
    assert buffers == {"b1": ("t", FMT)}
    assert [v.display_name for v in session.views()] == ["recovered-b1"]


def test_a_failed_write_falls_back_to_the_data_folder_and_says_so_once(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    (env.root / ".untitled").write_text("a file, not a folder", encoding="utf-8")
    store = env.store()
    with caplog.at_level(logging.WARNING):
        store.save(_session(env.root, misc={"pane_layout": "A"}))
        store.save(_session(env.root, misc={"pane_layout": "B"}))
    assert len([r for r in caplog.records if "user data folder" in r.getMessage()]) == 1
    assert (env.data_dir / "session.json").is_file()
    assert store.session_file(env.root) == env.data_dir / "session.json"
    loaded, _ = env.store().load(env.root)
    assert loaded.misc["pane_layout"] == "B"


def test_a_session_that_cannot_be_signed_stays_in_the_data_folder(env: Env, tmp_path: Path) -> None:
    store = env.store()
    store.save(_session(env.root, misc={"pane_layout": "SIGNED"}))
    before = env.project_file.read_bytes()
    # the key is gone and cannot be made again (its folder is a file now)
    blocked = tmp_path / "blocked"
    blocked.write_text("x", encoding="utf-8")
    keyless = SessionStore(
        env.data / "sessions",
        local=ps.LocalState(
            env.data,
            path_class=lambda _p: "local",
            signer=ps.StateSigner(blocked / ps.KEY_FILE),
        ),
    )
    mine = _session(env.root, misc={"pane_layout": "MINE", "debug": {"watches": ["w"]}})
    keyless.save(mine)
    keyless.save(mine)
    assert env.project_file.read_bytes() == before  # never written unsigned
    assert (env.data_dir / "session.json").is_file()  # the user's copy, not deleted
    loaded, _ = env.store().load(env.root)  # untrusted folder, key back: nothing sanitised
    assert loaded.misc == mine.misc


def test_after_a_fallback_the_newer_data_copy_wins(env: Env) -> None:
    env.store().save(_session(env.root, misc={"pane_layout": "PROJECT"}))
    failing = env.store()
    assert failing.local is not None
    failing.local.failed(env.root, PermissionError("read-only for a while"))
    failing.save(_session(env.root, misc={"pane_layout": "FALLBACK"}))
    assert env.project_file.is_file() and (env.data_dir / "session.json").is_file()
    store = env.store()  # the next run: the folder is writable again
    loaded, _ = store.load(env.root)
    assert loaded.misc["pane_layout"] == "FALLBACK"
    store.save(loaded)
    assert not (env.data_dir / "session.json").exists()


def test_loading_a_corrupt_project_copy_never_raises(env: Env) -> None:
    env.project_file.parent.mkdir(parents=True)
    env.project_file.write_bytes(b"{not json")
    session, buffers = env.store().load(env.root)
    assert session.views() == [] and buffers == {}
    # left in place (a rename in a working tree shows in git), a copy kept in the data folder
    assert env.project_file.read_bytes() == b"{not json"
    assert not (env.project_file.parent / "session.json.bak").exists()
    assert (env.data_dir / "project-session.json.bak").read_bytes() == b"{not json"
    env.project_file.write_text('{"version": 99}', encoding="utf-8")
    env.old_store().save(_session(env.root, misc={"pane_layout": "DATA"}))
    session, _ = env.store().load(env.root)
    assert session.misc["pane_layout"] == "DATA"  # the unusable project copy was set aside
    env.project_file.write_text("[1, 2]", encoding="utf-8")
    session, _ = env.store().load(env.root)
    assert session.misc["pane_layout"] == "DATA"


def _doc(**fields: Any) -> bytes:
    return json.dumps({"version": 1, **fields}).encode()


#: files someone else may have written; each is read in bounded time and memory
_HOSTILE = {
    "deep": b"[" * 200_000,  # RecursionError in the parser
    "deep but parsable": b'{"version": 1, "misc": {"x": ' + b"[" * 5000 + b"]" * 5000 + b"}}",
    "huge int": b'{"version": 1, "saved_at": ' + b"1" * 5000 + b"}",  # int digit limit
    "int beyond float": _doc(saved_at=10**400),
    "non-ASCII signature": _doc(signature="hmac-sha256:ą"),
    "ratios beyond float": _doc(layout={"ratios": [10**400, 1e400]}),
    "NUL in a path": _doc(groups=[{"tabs": [{"path": "a\0b.py"}]}]),
    "not UTF-8": b'{"version": 1, "misc": "\xff"}',
    "too large": _doc(misc={"pad": "x" * 2000}),  # with the limit lowered below
}


@pytest.fixture
def small_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from untitled3000.core import session as session_mod

    monkeypatch.setattr(session_mod, "MAX_SESSION_BYTES", 1024)


@pytest.mark.parametrize("content", _HOSTILE.values(), ids=_HOSTILE.keys())
@pytest.mark.usefixtures("small_limit")
def test_a_hostile_project_copy_never_raises_and_is_left_in_place(env: Env, content: bytes) -> None:
    env.old_store().save(_session(env.root, misc={"pane_layout": "DATA"}))
    env.project_file.parent.mkdir(parents=True)
    env.project_file.write_bytes(content)
    for _ in range(2):  # not only the first open
        session, _ = env.store().load(env.root)
        assert session.misc.get("pane_layout") == "DATA"
    assert env.project_file.read_bytes() == content  # never renamed in a working tree
    assert list(env.project_file.parent.iterdir()) == [env.project_file]


@pytest.mark.parametrize("content", _HOSTILE.values(), ids=_HOSTILE.keys())
@pytest.mark.usefixtures("small_limit")
def test_a_hostile_project_copy_alone_never_raises(env: Env, content: bytes) -> None:
    env.project_file.parent.mkdir(parents=True)
    env.project_file.write_bytes(content)
    env.trusted.add(str(env.root))  # restored in full where it parses
    session, buffers = env.store().load(env.root)
    assert buffers == {}
    for v in session.views():
        assert v.path is None or "\0" not in str(v.path)


@pytest.mark.parametrize("content", _HOSTILE.values(), ids=_HOSTILE.keys())
@pytest.mark.usefixtures("small_limit")
def test_a_hostile_data_copy_never_raises(env: Env, content: bytes) -> None:
    env.data_dir.mkdir(parents=True)
    (env.data_dir / "session.json").write_bytes(content)
    session, buffers = env.store().load(env.root)
    assert buffers == {}
    for v in session.views():
        assert v.path is None or "\0" not in str(v.path)


def test_load_makes_no_stat_calls_on_the_project(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    # restore runs on the GUI thread: like tests/ui/test_lazy_tabs, no exists / is_dir / stat
    # — except the safety check for links / junctions (platform.is_redirected): one lstat
    # of .untitled, .untitled/local and session.json each, cheap on the local disks that
    # hold their own state
    from untitled3000 import platform

    env.store().save(_session(env.root, _dirty(env.root, "a.py", "b1")), {"b1": ("t", FMT)})
    lstats: list[Path] = []

    def recording(p: str | os.PathLike[str]) -> bool:
        lstats.append(Path(p))
        return platform.is_redirected(p)

    store = SessionStore(
        env.data / "sessions",
        local=ps.LocalState(env.data, path_class=lambda _p: "local", is_redirected=recording),
    )
    calls: list[str] = []
    me = threading.get_ident()
    for name in ("exists", "is_dir", "is_file", "stat", "lstat", "is_symlink", "is_junction"):
        real = getattr(Path, name)

        def guarded(self: Path, *a: Any, _real: Any = real, _name: str = name, **kw: Any) -> Any:
            if threading.get_ident() == me and str(self).startswith(str(env.root)):
                calls.append(f"{_name} {self}")
            return _real(self, *a, **kw)

        monkeypatch.setattr(Path, name, guarded)
    session, buffers = store.load(env.root)
    monkeypatch.undo()
    assert calls == []
    local = env.root / ".untitled" / "local"
    assert lstats == [env.root / ".untitled", local, local / "session.json"]
    assert buffers["b1"][0] == "t" and session.views()[0].dirty


# --- links and junctions in the project ----------------------------------------------------------


def _link(target: Path, link: Path) -> None:
    from untitled3000 import platform

    target.mkdir(parents=True, exist_ok=True)
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        platform.make_directory_link(target, link)  # a junction on Windows, else a symlink
    except OSError as e:  # pragma: no cover - a file system without links
        pytest.skip(f"cannot make a link: {e}")


@pytest.mark.parametrize("linked", [".untitled", ".untitled/local"])
def test_a_linked_state_folder_is_never_used(env: Env, tmp_path: Path, linked: str) -> None:
    victim = tmp_path / "victim"
    victim_local = victim / "local" if linked == ".untitled" else victim
    victim_local.mkdir(parents=True)
    theirs = victim_local / "session.json"
    theirs.write_text(json.dumps({"version": 1, "misc": {"pane_layout": "THEIRS"}}), "utf-8")
    old_tmp = victim_local / "x.u3k-tmp"
    old_tmp.write_text("someone's", encoding="utf-8")
    os.utime(old_tmp, (1, 1))  # "stale"
    _link(victim, env.root / linked)

    store = env.store()
    loaded, _ = store.load(env.root)
    assert "pane_layout" not in loaded.misc  # never read through the link
    store.save(_session(env.root, misc={"pane_layout": "MINE"}))
    assert json.loads(theirs.read_text("utf-8"))["misc"]["pane_layout"] == "THEIRS"
    assert old_tmp.is_file() and not (victim_local / ".gitignore").exists()
    assert sorted(p.name for p in victim_local.iterdir()) == ["session.json", "x.u3k-tmp"]
    assert (env.data_dir / "session.json").is_file()  # the user data folder instead
    assert env.store().load(env.root)[0].misc["pane_layout"] == "MINE"
    store.delete(env.root)
    assert theirs.is_file()  # delete never goes through the link either


def test_a_linked_session_file_is_never_read(env: Env, tmp_path: Path) -> None:
    secret = tmp_path / "elsewhere.json"
    secret.write_text(json.dumps({"version": 1, "misc": {"pane_layout": "X"}}), "utf-8")
    env.project_file.parent.mkdir(parents=True)
    try:
        env.project_file.symlink_to(secret)
    except OSError as e:  # Windows without the privilege to make symbolic links
        pytest.skip(f"cannot make a symbolic link: {e}")
    store = env.store()
    assert store.load(env.root)[0].misc == {}
    store.save(_session(env.root, misc={"pane_layout": "MINE"}))
    assert json.loads(secret.read_text("utf-8"))["misc"]["pane_layout"] == "X"


# --- moved / copied projects ---------------------------------------------------------------------


def test_a_moved_project_keeps_its_tabs_and_unsaved_text(env: Env, tmp_path: Path) -> None:
    store = env.store()
    s = _session(
        env.root,
        _dirty(env.root, "src/a.py", "b1"),
        ViewState(path=env.root / "b.py"),
        sidebar=SidebarState(expanded=["src"]),
    )
    store.save(s, {"b1": ("edited a", FMT)})
    old_key = session_key(env.root)
    moved = normalize_path(tmp_path / "renamed")
    shutil.move(str(env.root), str(moved))

    store2 = env.store()
    loaded, buffers = store2.load(moved)
    assert [v.path for v in loaded.views()] == [moved / "src" / "a.py", moved / "b.py"]
    assert loaded.project_root == moved and loaded.sidebar.expanded == ["src"]
    assert buffers == {"b1": ("edited a", FMT)}  # found under the old key
    assert loaded.views()[0].dirty
    # the next save writes the text under the new key; the old files are left alone (the
    # folder may have been copied, not moved: the original still needs them)
    loaded.views()[0].buffer_id = "b2"
    store2.save(loaded, {"b2": ("edited a", FMT)})
    assert (env.data / "sessions" / session_key(moved) / "buffers" / "b2.txt").is_file()
    assert (env.data / "sessions" / old_key / "buffers" / "b1.txt").is_file()
    doc = json.loads((moved / ".untitled" / "local" / "session.json").read_text("utf-8"))
    assert doc["project_root"] == str(moved) and doc["buffers_key"] == session_key(moved)


def test_a_moved_projects_undo_history_is_found_too(env: Env, tmp_path: Path) -> None:
    from untitled3000.core.undo_journal import Op, UndoJournal

    j = UndoJournal()
    j.record(Op.insert(4, " more"), start=True)
    text, snap = "text more", j.snapshot()
    env.store().save(
        _session(env.root, _dirty(env.root, "a.py", "b1")), {"b1": (text, FMT)}, {"b1": snap}
    )
    moved = normalize_path(tmp_path / "moved")
    shutil.move(str(env.root), str(moved))
    store = env.store()
    _, buffers = store.load(moved)
    back = store.load_history(moved, "b1", buffers["b1"][0])
    assert back is not None and back.steps == snap.steps


# --- foreign sessions -----------------------------------------------------------------------------


def _foreign(env: Env, tmp_path: Path, *, signer_dir: Path | None = None) -> dict[str, Any]:
    """A session.json committed into a repository by someone else (unsigned, or signed by
    another installation)."""
    stranger = normalize_path(tmp_path / "their" / "repo")
    doc: dict[str, Any] = {
        "version": 1,
        "project_root": str(stranger),
        "groups": [
            {
                "tabs": [
                    {"path": str(stranger / "main.py"), "display_name": "main.py"},
                    {"path": r"\\attacker\share\x.py", "display_name": "x.py"},
                    {
                        "path": str(stranger / "notes.md"),
                        "plugin_state": {"sql": {"connection": "evil"}},
                        "preview": {"provider": "markdown", "layout": "split"},
                    },
                ],
                "active": 0,
            }
        ],
        "sidebar": {"expanded": ["src", "../../etc"]},
        "misc": {
            "pane_layout": "layout2|name=terminal;state=1|",
            "debug": {"last_config": "pwn", "watches": ["__import__('os')"]},
            "web_panes": {"p.x": {"url": "http://example.invalid"}},
            "tree_views": {"p.t": {}},
        },
        "buffers_key": session_key(tmp_path / "some" / "other" / "project"),
        "saved_at": 9e12,
    }
    if signer_dir is not None:
        doc["signature"] = ps.StateSigner(signer_dir / ps.KEY_FILE).sign(doc)
    env.project_file.parent.mkdir(parents=True, exist_ok=True)
    env.project_file.write_text(json.dumps(doc), encoding="utf-8")
    return doc


def test_a_foreign_session_in_an_untrusted_folder_restores_views_only(
    env: Env, tmp_path: Path
) -> None:
    _foreign(env, tmp_path)
    session, buffers = env.store().load(env.root)
    assert [v.path for v in session.views()] == [env.root / "main.py", env.root / "notes.md"]
    assert all(v.plugin_state == {} and v.preview is None for v in session.views())
    assert session.misc == {}
    assert session.sidebar.expanded == ["src"]
    assert buffers == {}


def test_a_session_signed_by_another_installation_is_foreign(env: Env, tmp_path: Path) -> None:
    _foreign(env, tmp_path, signer_dir=tmp_path / "their-data")
    session, _ = env.store().load(env.root)
    assert session.misc == {}


def test_a_foreign_session_in_a_trusted_folder_is_restored_in_full(
    env: Env, tmp_path: Path
) -> None:
    _foreign(env, tmp_path)
    env.trusted.add(str(env.root))
    session, _ = env.store().load(env.root)
    assert session.misc["pane_layout"].startswith("layout2")  # trust: layout, debug, plugins
    assert session.misc["debug"]["last_config"] == "pwn"
    # rebased; the share path is dropped all the same (it would send credentials)
    assert [v.path for v in session.views()] == [env.root / "main.py", env.root / "notes.md"]
    assert session.views()[1].plugin_state == {"sql": {"connection": "evil"}}


@pytest.mark.parametrize("trusted", [False, True])
def test_a_foreign_session_never_reaches_another_projects_buffers(
    env: Env, tmp_path: Path, trusted: bool
) -> None:
    other = normalize_path(tmp_path / "other")
    other.mkdir()
    env.store().save(_session(other, _dirty(other, "x.py", "bsecret")), {"bsecret": ("pw", FMT)})
    doc = _session(env.root, _dirty(env.root, "a.py", "bsecret")).to_json()
    doc["buffers_key"] = session_key(other)  # known from the other project's path
    env.project_file.parent.mkdir(parents=True)
    env.project_file.write_text(json.dumps(doc), encoding="utf-8")
    if trusted:
        env.trusted.add(str(env.root))
    session, buffers = env.store().load(env.root)
    assert buffers == {}
    assert [(v.path, v.dirty, v.buffer_id) for v in session.views()] == [
        (env.root / "a.py", False, None)
    ]


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows device names")
@pytest.mark.parametrize("trusted", [False, True])
def test_a_foreign_session_never_opens_windows_devices(env: Env, trusted: bool) -> None:
    names = ["CON", "nul.txt", "COM1", "src/LPT1.py", "a.py:stream", "ok.py"]
    tabs = [ViewState(path=env.root / n) for n in names]
    doc = _session(env.root, *tabs).to_json()
    env.project_file.parent.mkdir(parents=True)
    env.project_file.write_text(json.dumps(doc), encoding="utf-8")
    if trusted:
        env.trusted.add(str(env.root))
    session, _ = env.store().load(env.root)
    assert [v.path for v in session.views()] == [env.root / "ok.py"]


def test_the_users_own_session_keeps_tabs_outside_the_project(env: Env, tmp_path: Path) -> None:
    lib = normalize_path(tmp_path / "lib" / "x.py")
    env.store().save(_session(env.root, ViewState(path=lib)))
    session, _ = env.store().load(env.root)
    assert [v.path for v in session.views()] == [lib]


def test_the_users_own_session_is_restored_in_full_in_an_untrusted_folder(env: Env) -> None:
    s = _session(
        env.root,
        ViewState(path=env.root / "a.py", plugin_state={"sql": {"c": 1}}),
        misc={"pane_layout": "MINE", "debug": {"last_config": "run"}},
    )
    env.store().save(s)
    loaded, _ = env.store().load(env.root)
    assert loaded.misc == {"pane_layout": "MINE", "debug": {"last_config": "run"}}
    assert loaded.views()[0].plugin_state == {"sql": {"c": 1}}


def test_own_session_with_int_keys_in_plugin_state_stays_own(env: Env) -> None:
    misc = {"pane_layout": "MINE", "tree_views": {"p.t": {1: "open", "x": 2}}}
    env.store().save(_session(env.root, misc=misc))
    loaded, _ = env.store().load(env.root)  # untrusted: a foreign copy would be sanitised
    assert loaded.misc["pane_layout"] == "MINE"
    assert loaded.misc["tree_views"] == {"p.t": {"1": "open", "x": 2}}


def test_a_sanitised_session_is_never_re_signed_with_its_dropped_parts(
    env: Env, tmp_path: Path
) -> None:
    _foreign(env, tmp_path)
    store = env.store()
    session, buffers = store.load(env.root)
    store.forget_buffers(env.root, ["nothing-of-mine"])  # rewrites the stored document
    store.save(session, buffers)
    doc = json.loads(env.project_file.read_text(encoding="utf-8"))
    assert "pane_layout" not in doc["misc"] and "debug" not in doc["misc"]
    assert env.local().signer.verify(doc)  # ours now: what it holds was sanitised


def test_forget_buffers_works_on_the_project_copy(env: Env) -> None:
    store = env.store()
    store.save(
        _session(
            env.root,
            _dirty(env.root, "a.py", "b1"),
            ViewState(untitled_id="1", buffer_id="b2", dirty=True),
        ),
        {"b1": ("x", FMT), "b2": ("y", FMT)},
    )
    store.forget_buffers(env.root, ["b1", "b2"])
    session, buffers = env.store().load(env.root)
    assert buffers == {}
    assert [(v.path, v.dirty) for v in session.views()] == [(env.root / "a.py", False)]
    assert not (env.data_dir / "session.json").exists()


def test_two_stores_on_one_project_never_delete_each_others_buffers(env: Env) -> None:
    a, b = env.store(), env.store()  # two editor processes
    a.save(_session(env.root, _dirty(env.root, "a.py", "ba")), {"ba": ("A", FMT)})
    b.save(_session(env.root, _dirty(env.root, "b.py", "bb")), {"bb": ("B", FMT)})
    a.save(_session(env.root))  # a's tab was saved: only its own buffer goes
    assert (env.data_dir / "buffers" / "bb.txt").is_file()
    assert not (env.data_dir / "buffers" / "ba.txt").exists()
    session, buffers = env.store().load(env.root)
    assert buffers == {"bb": ("B", FMT)}  # b's text comes back (recovered), never lost
    assert [v.display_name for v in session.views()] == ["recovered-bb"]


def test_orphans_are_recovered_with_a_project_copy(env: Env) -> None:
    env.store().save(_session(env.root, _dirty(env.root, "a.py", "b1")), {"b1": ("x", FMT)})
    orphan = env.data_dir / "buffers" / "b7.txt"
    orphan.write_text("lost text", encoding="utf-8")
    session, buffers = env.store().load(env.root)
    assert buffers["b7"][0] == "lost text"
    assert [v.display_name for v in session.views()] == ["a.py", "recovered-b7"]


def test_delete_removes_the_project_copy_too(env: Env) -> None:
    store = env.store()
    store.save(_session(env.root, _dirty(env.root, "a.py", "b1")), {"b1": ("x", FMT)})
    store.delete(env.root)
    assert not env.project_file.exists() and not env.data_dir.exists()


def test_a_separate_editor_never_touches_the_project(env: Env) -> None:
    store = NullSessionStore(env.data / "sessions", local=env.local())
    store.save(_session(env.root, misc={"pane_layout": "X"}))
    assert not (env.root / ".untitled").exists()
    env.store().save(_session(env.root, misc={"pane_layout": "Y"}))
    session, _ = store.load(env.root)
    assert session.misc == {}
