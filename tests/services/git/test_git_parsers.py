"""Pure parsers with synthetic git output (cases a Windows filesystem cannot produce)."""

from __future__ import annotations

from untitled3000.services.git import parse_progress
from untitled3000.services.git.parsers import (
    BRANCH_FIELDS,
    parse_blame_porcelain,
    parse_branches,
    parse_log,
    parse_push_porcelain,
    parse_remotes,
    parse_status_v2,
)

H0 = "0" * 40
H1 = "1" * 40
H2 = "2" * 40


def test_status_headers_and_all_entry_kinds() -> None:
    recs = [
        f"# branch.oid {H1}",
        "# branch.head feature/ł",
        "# branch.upstream origin/feature/ł",
        "# branch.ab +3 -1",
        "# stash 2",
        f"1 .M N... 100644 100644 100644 {H1} {H1} with space.txt",
        f"1 A. N... 000000 100644 100644 {H0} {H2} new\nline\tname.txt",
        f"1 .M SC.U 160000 160000 160000 {H1} {H1} sub/module",
        f"2 R. N... 100644 100644 100644 {H1} {H1} R87 new name.txt",
        "old name.txt",
        f"2 C. N... 100644 100644 100644 {H1} {H1} C100 copy.txt",
        "orig.txt",
        f"u UU N... 100644 100644 100644 100644 {H1} {H1} {H2} both.txt",
        f"u DU N... 100644 000000 100644 100644 {H1} {H0} {H2} del by us.txt",
        f"1 .A N... 000000 000000 100644 {H0} {H0} ita.txt",
        "? zażółć.txt",
        "! build/out.o",
    ]
    data = b"\0".join(r.encode() for r in recs) + b"\0"
    st = parse_status_v2(data)
    b = st.branch
    assert (b.oid, b.head, b.upstream, b.ahead, b.behind) == (
        H1,
        "feature/ł",
        "origin/feature/ł",
        3,
        1,
    )
    assert st.stash_count == 2
    paths = [e.path for e in st.entries]
    assert paths == [
        "with space.txt",
        "new\nline\tname.txt",
        "sub/module",
        "new name.txt",
        "copy.txt",
        "both.txt",
        "del by us.txt",
        "ita.txt",
        "zażółć.txt",
        "build/out.o",
    ]
    e = st.get("new\nline\tname.txt")
    assert e is not None and e.index == "A" and e.oid_index == H2 and e.mode_head == "000000"
    sub = st.get("sub/module")
    assert sub is not None and sub.submodule is not None
    assert sub.submodule.commit_changed and not sub.submodule.modified and sub.submodule.untracked
    assert st.get("with space.txt").submodule is None  # type: ignore[union-attr]
    ren = st.get("new name.txt")
    assert ren is not None and ren.kind == "renamed" and ren.orig_path == "old name.txt"
    assert ren.score == 87 and ren.staged
    cp = st.get("copy.txt")
    assert cp is not None and cp.kind == "copied" and cp.orig_path == "orig.txt"
    both = st.get("both.txt")
    assert both is not None and both.conflict == "both_modified" and both.conflicted
    assert st.get("del by us.txt").conflict == "deleted_by_us"  # type: ignore[union-attr]
    ita = st.get("ita.txt")
    assert ita is not None and ita.intent_to_add and not ita.staged and ita.unstaged
    assert [x.path for x in st.conflicted] == ["both.txt", "del by us.txt"]
    assert [x.path for x in st.untracked] == ["zażółć.txt"]
    assert not st.clean


def test_status_initial_detached_and_gone_upstream() -> None:
    st = parse_status_v2(b"# branch.oid (initial)\0# branch.head main\0")
    assert st.branch.initial and st.branch.head == "main" and st.clean
    st = parse_status_v2(f"# branch.oid {H1}\0# branch.head (detached)\0".encode())
    assert st.branch.detached and st.branch.oid == H1
    # upstream configured but gone: no branch.ab line
    st = parse_status_v2(
        f"# branch.oid {H1}\0# branch.head x\0# branch.upstream origin/x\0".encode()
    )
    assert st.branch.upstream == "origin/x" and st.branch.ahead is None
    assert parse_status_v2(b"").entries == ()


def test_status_non_utf8_path_round_trips() -> None:
    raw = b"? caf\xe9.txt\0"
    (e,) = parse_status_v2(raw).entries
    assert e.path.encode("utf-8", "surrogateescape") == b"caf\xe9.txt"


def _branch_rec(*values: str) -> bytes:
    assert len(values) == len(BRANCH_FIELDS)
    return "\0".join(values).encode() + b"\0\n"


def test_branches() -> None:
    data = b"".join(
        [
            _branch_rec(
                "refs/heads/main",
                H1,
                "*",
                "refs/remotes/origin/main",
                "origin/main",
                "ahead 2, behind 1",
                "1700000000",
                "Ann",
                "",
                "",
                "Subject: with: colons",
            ),
            _branch_rec(
                "refs/heads/old",
                H2,
                " ",
                "refs/remotes/origin/old",
                "origin/old",
                "gone",
                "1600000000",
                "Bob",
                "",
                "",
                "",
            ),
            _branch_rec(
                "refs/heads/wt",
                H2,
                " ",
                "",
                "",
                "",
                "1600000000",
                "Bob",
                "D:/wt",
                "",
                "x",
            ),
            _branch_rec(
                "refs/remotes/origin/HEAD",
                H1,
                " ",
                "",
                "",
                "",
                "1700000000",
                "Ann",
                "",
                "refs/remotes/origin/main",
                "s",
            ),
            _branch_rec(
                "refs/remotes/origin/feat/x",
                H1,
                " ",
                "",
                "",
                "",
                "1700000000",
                "Ann",
                "",
                "",
                "s",
            ),
        ]
    )
    main, old, wt, head, feat = parse_branches(data)
    assert main.name == "main" and main.current and main.upstream == "origin/main"
    assert (main.ahead, main.behind) == (2, 1) and main.subject == "Subject: with: colons"
    assert main.date == 1700000000 and main.author == "Ann" and not main.is_remote
    assert old.upstream_gone and old.ahead is None
    assert wt.worktree == "D:/wt" and wt.upstream is None and wt.ahead is None
    assert head.symref == "refs/remotes/origin/main" and head.remote == "origin"
    assert feat.name == "origin/feat/x" and feat.remote == "origin" and feat.is_remote


def test_branches_up_to_date_upstream() -> None:
    data = _branch_rec(
        "refs/heads/main",
        H1,
        "*",
        "refs/remotes/origin/main",
        "origin/main",
        "",
        "1",
        "A",
        "",
        "",
        "s",
    )
    (b,) = parse_branches(data)
    assert (b.ahead, b.behind) == (0, 0)


def test_remotes() -> None:
    text = (
        "origin\thttps://example.com/r.git (fetch)\n"
        "origin\tgit@example.com:r.git (push)\n"
        "local\tD:/repos/with space.git (fetch)\n"
        "local\tD:/repos/with space.git (push)\n"
    )
    origin, local = parse_remotes(text)
    assert origin.fetch_url == "https://example.com/r.git"
    assert origin.push_url == "git@example.com:r.git"
    assert local.fetch_url == "D:/repos/with space.git"


def test_remotes_of_a_partial_clone() -> None:
    # git prints the partial clone filter after the fetch kind
    text = (
        "origin\thttps://github.com/o/r.git (fetch) [blob:none]\n"
        "origin\thttps://github.com/o/r.git (push)\n"
        "tree\tD:/r (x).git (fetch) [tree:0]\n"
    )
    origin, tree = parse_remotes(text)
    assert origin.fetch_url == origin.push_url == "https://github.com/o/r.git"
    assert tree.fetch_url == tree.push_url == "D:/r (x).git"


def test_log() -> None:
    def rec(oid: str, parents: str, subject: str) -> bytes:
        return "\0".join([oid, parents, "Ann", "a@x", "100", "Cid", "c@x", "200", subject]).encode()

    data = rec(H2, f"{H1} {H0}", "merge: ünïcode") + b"\0" + rec(H1, "", "") + b"\0"
    merge, root = parse_log(data)
    assert merge.parents == (H1, H0) and merge.subject == "merge: ünïcode"
    assert merge.author_time == 100 and merge.committer_time == 200
    assert merge.committer_name == "Cid" and merge.author_email == "a@x"
    assert root.parents == () and root.subject == ""
    assert parse_log(b"") == []


BLAME = (
    f"{H1} 1 1 2\n"
    "author Ann\nauthor-mail <a@x>\nauthor-time 100\nauthor-tz +0100\n"
    "committer Cid\ncommitter-mail <c@x>\ncommitter-time 200\ncommitter-tz -0500\n"
    "summary first\nboundary\nfilename old name.txt\n\tline one\n"
    f"{H1} 2 2\n\tline two\n"
    f"{H0} 3 3 1\n"
    "author External file (--contents)\nauthor-mail <external.file>\nauthor-time 300\n"
    "author-tz +0000\ncommitter External file (--contents)\ncommitter-mail <external.file>\n"
    "committer-time 300\ncommitter-tz +0000\nsummary Version of x from standard input\n"
    f'previous {H1} "tab\\there.txt"\nfilename new.txt\n\t\tindented with tab\n'
    f"{H1} 3 4 1\n\tline three\n"
).encode()


def test_blame_porcelain() -> None:
    lines = parse_blame_porcelain(BLAME)
    assert [b.line for b in lines] == [0, 1, 2, 3]
    assert [b.orig_line for b in lines] == [0, 1, 2, 2]
    first = lines[0].commit
    assert first.author == "Ann" and first.author_mail == "<a@x>"
    assert first.author_time == 100 and first.author_tz == "+0100"
    assert first.committer == "Cid" and first.committer_tz == "-0500"
    assert first.summary == "first" and first.boundary and not first.uncommitted
    assert lines[1].commit is first and lines[3].commit is first
    assert lines[0].filename == "old name.txt" and lines[3].filename == "old name.txt"
    unc = lines[2]
    assert unc.uncommitted and unc.oid == H0 and unc.filename == "new.txt"
    assert unc.commit.previous_oid == H1 and unc.commit.previous_path == "tab\there.txt"
    assert parse_blame_porcelain(b"") == []


def test_push_porcelain() -> None:
    out = (
        b"To D:/remote.git\n"
        b"*\trefs/heads/feature:refs/heads/feature\t[new branch]\n"
        b"!\trefs/heads/main:refs/heads/main\t[rejected] (fetch first)\n"
        b"=\trefs/heads/x:refs/heads/x\t[up to date]\n"
        b"Done\n"
    )
    res = parse_push_porcelain(out, "hint: pull first\n")
    assert res.url == "D:/remote.git" and res.messages.startswith("hint")
    new, rej, same = res.refs
    assert new.flag == "*" and new.local_ref == "refs/heads/feature" and not new.rejected
    assert rej.rejected and rej.summary == "[rejected] (fetch first)"
    assert same.flag == "="


def test_progress_lines() -> None:
    p = parse_progress("Receiving objects:  45% (450/1000), 1.20 MiB | 2.00 MiB/s")
    assert p is not None
    assert (p.phase, p.percent, p.current, p.total, p.remote, p.done) == (
        "Receiving objects",
        45,
        450,
        1000,
        False,
        False,
    )
    p = parse_progress("remote: Counting objects: 100% (10/10), done.")
    assert p is not None and p.remote and p.done and p.percent == 100
    p = parse_progress("remote: Enumerating objects: 5, done.")
    assert p is not None and p.percent is None and p.current == 5 and p.done
    p = parse_progress("Resolving deltas: 100% (3/3), completed with 2 local objects.")
    assert p is not None and p.percent == 100
    assert parse_progress("From D:/remote") is None
    assert parse_progress("error: failed to push some refs to 'x'") is None
    assert parse_progress(" * [new branch]      main -> origin/main") is None
    assert parse_progress("fatal: Authentication failed: 401") is None
