"""Benchmark: cold start to first idle (budget 1500 ms), optionally with a real project.

Runs ``python -m untitled3000 --bench-startup`` N times with an isolated U3K_HOME.

    uv run python bench/startup.py [runs]
    uv run python bench/startup.py [runs] --project PATH [--tabs N] [--expand DIRS] [--linger MS]

With ``--project`` a first (unmeasured) run opens the project plus ``--tabs`` of its files
(the largest text files found near the top of the tree) and expands ``--expand`` folders
(comma-separated, relative), so the measured runs restore a realistic session: many tabs,
an expanded file tree, the index, git and the language servers. ``--with`` adds files
(comma-separated, relative) opened last — the last one is the active tab, e.g. a Python
file so the language servers start. Every run prints the startup trace (marks, spans, GUI
stalls — ``core/startup_trace.py``) and ``editable_ms`` (the active tab is usable);
``--linger`` keeps the app running that long after the first idle so the asynchronous
phases are recorded; ``--stacks`` samples the thread stacks during GUI stalls.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

BUDGET_MS = 1500
TEXT_EXT = {
    ".py",
    ".md",
    ".ts",
    ".tsx",
    ".js",
    ".json",
    ".toml",
    ".yml",
    ".yaml",
    ".html",
    ".css",
    ".go",
    ".rs",
    ".c",
    ".cpp",
    ".h",
    ".txt",
    ".sql",
    ".sh",
}


def pick_files(root: Path, n: int) -> list[Path]:
    """Up to ``n`` of the larger text files within the top three levels (no hidden dirs)."""
    found: list[tuple[int, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel_depth = len(Path(dirpath).relative_to(root).parts)
        dirnames[:] = [
            d
            for d in dirnames
            if not d.startswith(".") and d not in {"node_modules", "__pycache__", "dist", "build"}
        ]
        if rel_depth >= 3:
            dirnames[:] = []
        for f in filenames:
            p = Path(dirpath) / f
            if p.suffix in TEXT_EXT:
                try:
                    size = p.stat().st_size
                except OSError:
                    continue
                if 2_000 < size < 400_000:
                    found.append((size, p))
        if len(found) > 400:
            break
    found.sort(key=lambda t: -t[0])
    return [p for _, p in found[:n]]


def run_app(args: list[str], env: dict[str, str], timeout: float) -> list[str]:
    out = subprocess.run(
        [sys.executable, "-m", "untitled3000", "--bench-startup", *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=timeout,
    )
    return out.stdout.splitlines()


def expand_in_session(home: Path, dirs: list[str]) -> None:
    """Add expanded folders to every saved project session (the file tree restore path)."""
    for f in home.rglob("session.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        sidebar = data.setdefault("sidebar", {})
        sidebar["expanded"] = sorted(set(sidebar.get("expanded", [])) | set(dirs))
        sidebar["visible"] = True
        f.write_text(json.dumps(data), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="?", type=int, default=5)
    ap.add_argument("--project", type=Path)
    ap.add_argument("--tabs", type=int, default=15)
    ap.add_argument("--expand", default="")
    ap.add_argument("--with", dest="extra", default="")
    ap.add_argument("--linger", type=int, default=0)
    ap.add_argument("--stacks", action="store_true")
    ns = ap.parse_args()
    times: list[float] = []
    editable: list[float] = []
    with tempfile.TemporaryDirectory() as home:
        env = {**os.environ, "U3K_HOME": home}
        if ns.linger:
            env["U3K_BENCH_LINGER_MS"] = str(ns.linger)
        if ns.stacks:
            env["U3K_TRACE_STACKS"] = "1"
        if ns.project is not None:
            files = pick_files(ns.project, ns.tabs)
            files += [ns.project / rel for rel in ns.extra.split(",") if rel]
            print(f"preparing: {ns.project} with {len(files)} tabs", flush=True)
            prep_env = {**env, "U3K_BENCH_LINGER_MS": "4000"}
            run_app([str(ns.project), *map(str, files)], prep_env, timeout=180)
            if ns.expand:
                expand_in_session(Path(home), [d for d in ns.expand.split(",") if d])
            args = [str(ns.project)]
        else:
            args = [os.path.join(os.path.dirname(__file__), "..", "README.md")]
        for i in range(ns.runs):
            lines = run_app(args, env, timeout=120 + ns.linger / 1000)
            run_editable = None
            for line in lines:
                if line.startswith("startup_to_idle_ms"):
                    times.append(float(line.split()[1]))
                if line.startswith("trace mark  active_tab_editable"):
                    run_editable = float(line.split()[3])
                    editable.append(run_editable)
            if ns.project is not None or ns.linger:
                print(f"--- run {i + 1}")
                for line in lines:
                    if line.startswith(("trace", "startup_to_idle_ms")):
                        print("  " + line)
                if run_editable is not None:
                    print(f"  editable_ms {run_editable:.0f}")
    if not times:
        print("no measurements (app failed to start?)")
        return 1
    med = statistics.median(times)
    if editable:
        print(
            f"editable_ms: median {statistics.median(editable):.0f}, min {min(editable):.0f}, "
            f"max {max(editable):.0f} (n={len(editable)})"
        )
    print(
        f"startup_to_idle_ms: median {med:.0f}, min {min(times):.0f}, max {max(times):.0f} "
        f"(n={len(times)}) budget {BUDGET_MS} -> {'OK' if med <= BUDGET_MS else 'OVER'}"
    )
    return 0 if med <= BUDGET_MS else 2


if __name__ == "__main__":
    sys.exit(main())
