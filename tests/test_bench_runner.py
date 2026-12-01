"""``bench/run_ci.py``: budgets times a factor, report-only vs gated values, failed benchmarks."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def rc() -> ModuleType:
    spec = importlib.util.spec_from_file_location("u3k_bench_run_ci", ROOT / "bench" / "run_ci.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _run(rc: Any, label: str, rows: list[tuple[str, float, float | None]], code: int | None = 0):
    bench = rc.Bench(label, ("x.py",), 1.0)
    data = [
        {"label": label, "metric": m, "value": v, "budget": b, "unit": "ms"} for m, v, b in rows
    ]
    return rc.Run(bench, code, "", 0.1, data)


def test_budget_is_scaled_and_over_budget_only_reports(rc: Any) -> None:
    runs = [_run(rc, "startup", [("startup_to_idle_ms", 2500.0, 1500.0), ("max_ms", 9.0, None)])]
    lines, failed = rc.evaluate(runs, 2.0, [])
    assert not failed
    assert [(ln.id, ln.budget, ln.verdict) for ln in lines] == [
        ("startup/startup_to_idle_ms", 3000.0, "OK"),
        ("startup/max_ms", None, "-"),
    ]
    lines, failed = rc.evaluate(runs, 1.0, [])
    assert lines[0].verdict == "OVER" and not failed  # report only
    assert rc.annotations(lines, 1.0)[0].startswith("::warning title=Benchmark over budget::")


def test_gates_by_pattern_fail_the_run(rc: Any) -> None:
    runs = [
        _run(
            rc,
            "keystroke-1mb",
            [("keystroke_p95_ms", 20.0, 16.0), ("gui_stall_max_ms", 500.0, 100.0)],
        ),
        _run(rc, "startup", [("startup_to_idle_ms", 2000.0, 1500.0)]),
    ]
    lines, failed = rc.evaluate(runs, 1.0, ["keystroke-*/keystroke_p95_ms"])
    assert failed
    assert [ln.gated for ln in lines] == [True, False, False]
    assert rc.annotations(lines, 1.0)[0].startswith("::error ")
    _, failed = rc.evaluate(runs, 2.0, ["keystroke-*/keystroke_p95_ms"])
    assert not failed  # 20 <= 16 x 2
    _, failed = rc.evaluate(runs, 1.0, ["all"])
    assert failed


def test_a_crashed_benchmark_is_reported_and_fails_only_when_gated(rc: Any) -> None:
    crashed = _run(rc, "keystroke-5mb", [], code=3)
    timed_out = _run(rc, "startup", [], code=None)
    lines, failed = rc.evaluate([crashed, timed_out], 2.0, [])
    assert not failed
    assert [(ln.verdict, ln.note) for ln in lines] == [
        ("FAILED", "exit code 3"),
        ("FAILED", "timed out"),
    ]
    _, failed = rc.evaluate([crashed], 2.0, ["keystroke-*/keystroke_p95_ms"])
    assert failed
    # exit code 2 = over budget: the values still count
    over = _run(rc, "replace-all", [("undo_10000_ms", 1500.0, 1000.0)], code=2)
    lines, failed = rc.evaluate([over], 1.0, [])
    assert lines[0].verdict == "OVER" and not failed
    # a crash after recording (e.g. while tearing wx down): reported, and the values shown
    late = _run(rc, "keystroke-1mb", [("keystroke_p95_ms", 9.0, 16.0)], code=-1073741819)
    lines, failed = rc.evaluate([late], 2.0, [])
    assert [(ln.id, ln.verdict) for ln in lines] == [
        ("keystroke-1mb/*", "FAILED"),
        ("keystroke-1mb/keystroke_p95_ms", "OK"),
    ]
    assert not failed


def test_table_is_markdown(rc: Any) -> None:
    lines, _ = rc.evaluate([_run(rc, "s", [("a_ms", 1234.4, 1500.0)])], 2.0, [])
    md = rc.table(lines, 2.0)
    assert md[0] == "| benchmark / metric | value | budget x2 | result |"
    assert md[2] == "| `s/a_ms` | 1234 ms | 3000 ms | OK |"


def test_every_suite_script_exists_and_records(rc: Any) -> None:
    for bench in rc.SUITE:
        script = ROOT / "bench" / bench.argv[0]
        assert script.is_file(), bench
        assert "record(" in script.read_text(encoding="utf-8"), f"{script.name} records nothing"
