"""Run the benchmarks the way CI does and print one table of the results.

    uv run python bench/run_ci.py [--factor F] [--gate IDS] [--only LABELS] [--json FILE]

Every entry of :data:`SUITE` runs in its own process (a fresh ``U3K_HOME`` each: the scripts
make their own) with ``U3K_BENCH_RESULTS`` set, so it records its values
(``bench/_results.py``). Then each value with a budget is compared with ``budget * factor``:

* ``--factor`` (env ``U3K_BENCH_FACTOR``, default 1): shared CI runners are slower and much
  noisier than a desktop, so CI compares against a multiple of the real budgets;
* ``--gate`` (env ``U3K_BENCH_GATE``): comma-separated ids ``label/metric`` (``fnmatch``
  patterns: ``startup/*``, ``keystroke-*/keystroke_p95_ms``; ``all`` = everything) whose
  being over budget fails the run (exit code 1). Every other value over budget is only
  reported: a ``::warning`` annotation on GitHub. A benchmark that crashes, times out or
  records nothing is reported the same way, and fails the run when one of its ids is gated.

The table also goes to ``$GITHUB_STEP_SUMMARY`` (the job's summary page) when that is set.
How the CI job uses this and how to turn the gates on: docs/dev/testing.md.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

BENCH = Path(__file__).resolve().parent
ROOT = BENCH.parent


@dataclass(frozen=True)
class Bench:
    label: str
    argv: tuple[str, ...]  # script (in bench/) + arguments
    timeout: float  # seconds


#: What CI runs, in order. The light startup first (nothing else has warmed the disk cache
#: for it), the heavy GUI ones last.
SUITE: tuple[Bench, ...] = (
    Bench("startup", ("startup.py", "5"), 300),
    Bench("startup-session", ("startup.py", "3", "--session", "30"), 900),
    Bench("lsp-models", ("lsp_models.py",), 180),
    Bench("big-files", ("big_files.py",), 300),
    Bench("goto-anything", ("goto_anything.py",), 300),
    Bench("keystroke-1mb", ("keystroke.py", "1"), 300),
    Bench("keystroke-5mb", ("keystroke.py", "5"), 600),
    Bench("replace-all", ("replace_all.py", "10000"), 300),
    Bench("find-search", ("find_search.py",), 300),
    Bench("project-switch", ("project_switch.py",), 300),
    Bench("hot-paths", ("hot_paths.py",), 300),
)


@dataclass
class Run:
    """One benchmark process: its exit code (None = timed out), output and records."""

    bench: Bench
    code: int | None
    output: str
    seconds: float
    rows: list[dict[str, object]] = field(default_factory=list)


@dataclass(frozen=True)
class Line:
    """One line of the table."""

    id: str  # label/metric
    value: float | None
    unit: str
    budget: float | None  # already multiplied by the factor
    verdict: str  # "OK", "OVER", "-" (no budget), "FAILED" (the benchmark did not finish)
    gated: bool
    note: str = ""


def gated(ident: str, gates: list[str]) -> bool:
    return any(g == "all" or fnmatch.fnmatchcase(ident, g) for g in gates)


def evaluate(runs: list[Run], factor: float, gates: list[str]) -> tuple[list[Line], bool]:
    """The table lines and whether a gated value failed (pure: no printing)."""
    lines: list[Line] = []
    failed = False
    for run in runs:
        label = run.bench.label
        if run.code not in (0, 2) or not run.rows:
            why = (
                "timed out"
                if run.code is None
                else f"exit code {run.code}"
                if run.code not in (0, 2)
                else "recorded nothing"
            )
            # gated when any gate names this benchmark (its label part matches)
            is_gated = any(
                g == "all" or fnmatch.fnmatchcase(label, g.split("/", 1)[0]) for g in gates
            )
            failed = failed or is_gated
            lines.append(Line(f"{label}/*", None, "", None, "FAILED", is_gated, why))
            # values recorded before a crash (e.g. while the process tore wx down) still show
        for row in run.rows:
            ident = f"{label}/{row['metric']}"
            value = float(row["value"])  # type: ignore[arg-type]
            raw_budget = row.get("budget")
            unit = str(row.get("unit") or "")
            if raw_budget is None:
                lines.append(Line(ident, value, unit, None, "-", False))
                continue
            budget = float(raw_budget) * factor  # type: ignore[arg-type]
            over = value > budget
            is_gated = gated(ident, gates)
            failed = failed or (over and is_gated)
            lines.append(Line(ident, value, unit, budget, "OVER" if over else "OK", is_gated))
    return lines, failed


def _fmt(v: float | None, unit: str) -> str:
    if v is None:
        return ""
    return f"{v:.1f} {unit}".strip() if v < 100 else f"{v:.0f} {unit}".strip()


def table(lines: list[Line], factor: float) -> list[str]:
    """A Markdown table (readable as plain text too)."""
    out = [
        f"| benchmark / metric | value | budget x{factor:g} | result |",
        "|---|---:|---:|---|",
    ]
    for ln in lines:
        result = ln.verdict + (" (gated)" if ln.gated else "") + (f": {ln.note}" if ln.note else "")
        out.append(
            f"| `{ln.id}` | {_fmt(ln.value, ln.unit)} | {_fmt(ln.budget, ln.unit)} | {result} |"
        )
    return out


def annotations(lines: list[Line], factor: float) -> list[str]:
    """GitHub workflow commands: an error for a gated failure, a warning otherwise."""
    out = []
    for ln in lines:
        if ln.verdict == "FAILED":
            kind = "error" if ln.gated else "warning"
            out.append(f"::{kind} title=Benchmark did not finish::{ln.id}: {ln.note}")
        elif ln.verdict == "OVER":
            kind = "error" if ln.gated else "warning"
            out.append(
                f"::{kind} title=Benchmark over budget::{ln.id} = {_fmt(ln.value, ln.unit)}, "
                f"budget {_fmt(ln.budget, ln.unit)} (x{factor:g})"
            )
    return out


def run_one(bench: Bench, results: Path) -> Run:
    env = {**os.environ, "U3K_BENCH_RESULTS": str(results), "U3K_BENCH_LABEL": bench.label}
    env.setdefault("PYTHONUNBUFFERED", "1")
    argv = [sys.executable, str(BENCH / bench.argv[0]), *bench.argv[1:]]
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            argv,
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=bench.timeout,
            check=False,
        )
        code: int | None = proc.returncode
        output = proc.stdout + (proc.stderr and "\n--- stderr\n" + proc.stderr)
    except subprocess.TimeoutExpired as e:
        code = None
        out = e.stdout or ""
        output = out.decode("utf-8", "replace") if isinstance(out, bytes) else out
    rows: list[dict[str, object]] = []
    if results.exists():
        for raw in results.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("label") == bench.label:
                rows.append(row)
    return Run(bench, code, output, time.perf_counter() - t0, rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    ap.add_argument(
        "--factor", type=float, default=float(os.environ.get("U3K_BENCH_FACTOR") or 1.0)
    )
    ap.add_argument("--gate", default=os.environ.get("U3K_BENCH_GATE", ""))
    ap.add_argument("--only", default="", help="comma-separated labels (default: all)")
    ap.add_argument("--json", type=Path, help="also write every result to this file")
    ns = ap.parse_args(argv)
    gates = [g.strip() for g in ns.gate.split(",") if g.strip()]
    only = {s.strip() for s in ns.only.split(",") if s.strip()}
    on_github = bool(os.environ.get("GITHUB_ACTIONS"))
    runs: list[Run] = []
    with tempfile.TemporaryDirectory() as tmp:
        for bench in SUITE:
            if only and bench.label not in only:
                continue
            print(f"::group::{bench.label}" if on_github else f"--- {bench.label}", flush=True)
            run = run_one(bench, Path(tmp) / f"{bench.label}.jsonl")
            print(run.output.rstrip())
            status = "timed out" if run.code is None else f"exit code {run.code}"
            print(f"({bench.label}: {status}, {run.seconds:.0f} s)")
            if on_github:
                print("::endgroup::", flush=True)
            runs.append(run)
    lines, failed = evaluate(runs, ns.factor, gates)
    md = table(lines, ns.factor)
    print()
    print("\n".join(md))
    if on_github:
        for a in annotations(lines, ns.factor):
            print(a)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        gate_text = ", ".join(f"`{g}`" for g in gates) or "none (report only)"
        with open(summary, "a", encoding="utf-8") as f:
            f.write(f"### Benchmarks (budgets x{ns.factor:g}; gated: {gate_text})\n\n")
            f.write("\n".join(md) + "\n\n")
    if ns.json is not None:
        data = [
            {**row, "exit_code": run.code, "seconds": round(run.seconds, 1)}
            for run in runs
            for row in run.rows
        ]
        ns.json.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
