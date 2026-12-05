"""The pure part of the scan of a project without file events (core/agent_scan.py): when to
scan, the clock threshold, the ``find`` arguments and the parsing of its output."""

from __future__ import annotations

from untitled3000.core import agent_scan as sc
from untitled3000.core.agent_changes import Checkpoint
from untitled3000.core.agent_review import SCAN_INCOMPLETE, PaneModel, notes, scan_incomplete


def test_only_a_set_up_watch_that_is_not_native_needs_a_scan() -> None:
    assert sc.needs_scan(watch_started=True, tree_watched=False)
    assert not sc.needs_scan(watch_started=True, tree_watched=True)  # behaviour unchanged
    assert not sc.needs_scan(watch_started=False, tree_watched=False)  # not decided yet


def test_threshold_follows_the_measured_clock_with_a_small_slack() -> None:
    t = 1_764_800_000_000
    # the same clock: a file written up to SLACK_MS before the checkpoint still counts
    assert sc.threshold_ns(t, offset_ms=0) == (t - sc.SLACK_MS) * 1_000_000
    # a distribution whose clock is 90 s behind the editor's: its times are 90 s lower
    assert sc.threshold_ns(t, offset_ms=-90_000) == (t - 90_000 - sc.SLACK_MS) * 1_000_000
    # not measured (a network share): the wider slack
    assert sc.threshold_ns(t, offset_ms=None) == (t - sc.UNMEASURED_SLACK_MS) * 1_000_000


def test_a_file_just_after_the_checkpoint_is_found_one_well_before_is_not() -> None:
    t = 1_764_800_000_000
    offset = sc.clock_offset_ms(1_764_799_910_000_123_456, 1_764_800_000_000)  # 90 s behind
    assert offset == -90_000
    limit = sc.threshold_ns(t, offset_ms=offset)
    written_after = (t + 1 - 90_000) * 1_000_000  # 1 ms after, in the distribution's clock
    coarse = written_after - 8_000_000  # stamped with a coarse tick (8 ms earlier)
    before = (t - 1_000 - 90_000) * 1_000_000  # one second before the checkpoint
    assert written_after > limit and coarse > limit
    assert not before > limit


def test_the_offset_is_measured_only_with_both_clocks() -> None:
    assert sc.clock_offset_ms(None, 5) is None
    assert sc.clock_offset_ms(5_000_000, None) is None


def test_prefilter_minutes_cover_the_age_and_the_start_up() -> None:
    t = 1_764_800_000_000
    assert sc.prefilter_minutes(t, t) == 5  # the margin alone
    assert sc.prefilter_minutes(t, t + 61_000) == 7
    assert sc.prefilter_minutes(t + 10**9, t) == 1  # a checkpoint "in the future": still 1


def test_prune_names_takes_only_bare_names() -> None:
    names, dirs = sc.prune_names(
        ["node_modules", ".venv/", "/out", "*.pyc", "!keep", "a/b", "build/", ".", " x ", "build"]
    )
    assert names == ("node_modules", "x", "build")
    assert dirs == (".venv",)  # "build/" is covered by the name "build"


def test_find_args_prune_and_print_nul_separated() -> None:
    args = sc.find_args(7, ["node_modules"], [".venv"], [".untitled/local"])
    # global options first: no other file system (/mnt/c, /proc), vanished files no error
    assert args[:3] == [".", "-xdev", "-ignore_readdir_race"]
    head = args[: args.index("-prune")]
    assert head[4:6] == ["-name", ".git"]
    assert "node_modules" in head and "__pycache__" in head
    assert head[head.index("-type") - 1 : head.index("-type") + 7] == [
        "(",
        "-type",
        "d",
        "(",
        "-name",
        ".venv",
        ")",
        ")",
    ]
    assert head[-3:] == ["-path", "*/.untitled/local", ")"]
    assert args[args.index("-prune") :] == [
        "-prune",
        "-o",
        "-type",
        "f",
        "-mmin",
        "-7",
        "-printf",
        "%T@\\t%p\\0",
    ]


def test_the_find_script_takes_no_paths() -> None:
    # the script is constant; paths only ever travel as separate arguments
    assert '"$@"' in sc.FIND_SCRIPT and "$1" not in sc.FIND_SCRIPT


def test_parse_find_output() -> None:
    data = (
        b"u3k-clock 1764800000123456789\n"
        b"1764800001.5000000000\t./src/a.py\0"
        b"1764800002\t./odd 'name' \xc5\xbc.txt\0"  # quotes, a space and a Polish letter
        b"1764800003.25\t./bad\xff.txt\0"  # not UTF-8: cannot be reached as such
        b"1764800004.1\t./a:b.txt\0"  # not a Windows name
        b"1764800004.1\t./new\nline\0"  # neither
        b"garbage\0"
    )
    out = sc.parse_find_output(data)
    assert out.remote_ns == 1_764_800_000_123_456_789
    assert out.entries == [
        (1_764_800_001_500_000_000, "src/a.py"),
        (1_764_800_002_000_000_000, "odd 'name' ż.txt"),
    ]
    assert out.skipped == 4


def test_text_before_the_clock_or_a_record_costs_nothing() -> None:
    data = (
        b"wsl: a localhost proxy configuration was detected\r\n"
        b"u3k-clock 1764800000000000000\n"
        b"1764800001.0\t./a\0"
        b"wsl: another warning\n1764800002.0\t./b\0"
    )
    out = sc.parse_find_output(data)
    assert out.remote_ns == 1_764_800_000_000_000_000
    assert [r for _t, r in out.entries] == ["a", "b"] and out.skipped == 0


def test_a_cut_output_drops_its_partial_record() -> None:
    data = b"u3k-clock 1764800000000000000\n1764800001.0\t./a\x001764800001.0\t./b-partial"
    assert [r for _t, r in sc.parse_find_output(data, cut=True).entries] == ["a"]
    assert [r for _t, r in sc.parse_find_output(data).entries] == ["a", "b-partial"]


def test_no_clock_line_means_not_measured() -> None:
    out = sc.parse_find_output(b"u3k-clock \n1764800001.0\t./a\0")
    assert out.remote_ns is None and out.entries == [(1_764_800_001_000_000_000, "a")]
    out = sc.parse_find_output(b"u3k-clock %s%N\n")  # a date without %N
    assert out.remote_ns is None and out.entries == []


def _cp(n: int) -> Checkpoint:
    return Checkpoint(f"cp-{n}-0123456789ab", n, "/p")


def test_scan_incomplete_covers_the_chosen_range() -> None:
    cps = [_cp(3), _cp(2), _cp(1)]  # newest first
    assert scan_incomplete(cps, _cp(1).id, {_cp(2).id})  # inside the range "since 1"
    assert not scan_incomplete(cps, _cp(3).id, {_cp(2).id})  # older than the range
    assert not scan_incomplete(cps, _cp(1).id, set())


def test_the_pane_says_a_cut_scan_may_miss_files() -> None:
    assert SCAN_INCOMPLETE in notes(
        enabled=True,
        has_checkpoint=True,
        truncated=False,
        history_enabled=True,
        scan_incomplete=True,
    )
    m = PaneModel(root="/p", checkpoints=[_cp(1)], loaded=True, scan_incomplete=True)
    assert SCAN_INCOMPLETE in m.wire()["notes"]


def test_repo_find_args_print_folders_holding_a_dot_git() -> None:
    args = sc.repo_find_args(3, ["node_modules"], [".venv"])
    assert args[:6] == [".", "-xdev", "-ignore_readdir_race", "-maxdepth", "4", "-name"]
    # a .git (folder or file) prints its folder and is never entered
    i = args.index(".git")
    assert args[i : i + 5] == [".git", "-prune", "-printf", r"%h\0", "-o"]
    rest = args[i + 5 :]
    assert rest[0] == "(" and rest[-2:] == [")", "-prune"]
    assert "node_modules" in rest and ".venv" in rest and "*/.untitled/local" in rest
    assert "-print" not in args and "-exec" not in args


def test_parse_repo_find() -> None:
    out = b"./parcels\0.\0./util\0./a/b/c\0./parcels\0"
    assert sc.parse_repo_find(out) == (["a/b/c", "parcels", "util"], 0)
    # a warning before the first record costs nothing; unreachable names are skipped
    assert sc.parse_repo_find(b"wsl: warning\n./x\0./bad:name\0./\xff\0") == (["x"], 2)
    # cut short: the partial last record is dropped
    assert sc.parse_repo_find(b"./x\0./par", cut=True) == (["x"], 0)
    assert sc.parse_repo_find(b"./x\0./y") == (["x", "y"], 0)
    assert sc.parse_repo_find(b"") == ([], 0)
