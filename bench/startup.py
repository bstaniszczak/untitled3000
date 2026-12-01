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

``--session N`` is the heavier profile without a project of your own: a generated project
(packages of Python modules, Markdown, JSON; a git repository when ``git`` is on PATH) is
opened with ``N`` tabs and two expanded folders, and the measured runs restore that session
— ``editable_ms`` is then the time until the restored active tab can be typed in.

    uv run python bench/startup.py 3 --session 30

Budgets: ``startup_to_idle_ms`` and ``editable_ms`` (when measured), median of the runs,
:data:`BUDGET_MS` each; exit code 2 when one is over.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

from _results import record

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


MODULE = '''"""Module {pkg}.mod_{i}: generated for the startup benchmark."""

from __future__ import annotations

import dataclasses


@dataclasses.dataclass
class Record{i}:
    name: str
    value: int = {i}

    def describe(self) -> str:
        return f"{{self.name}} = {{self.value}}"


def compute_{i}(items: list[int]) -> int:
    total = 0
    for n, item in enumerate(items):
        if item % 3 == 0:
            total += item * n
    return total
'''


def make_project(root: Path) -> list[str]:
    """A generated project under ``root`` (~100 files, 2-40 kB); returns the folders to expand.

    Six packages of fifteen modules, Markdown docs, a JSON file; committed to a git
    repository when ``git`` is available (the gutter and the git pane have work to do)."""
    for p in range(6):
        pkg = root / "src" / f"pkg_{p}"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text(f'"""Package {p}."""\n', encoding="utf-8")
        for i in range(15):
            body = MODULE.format(pkg=f"pkg_{p}", i=i) * (2 + (i * 7 + p) % 9)
            (pkg / f"mod_{i}.py").write_text(body, encoding="utf-8")
    docs = root / "docs"
    docs.mkdir()
    for i in range(8):
        text = f"# Chapter {i}\n\n" + "Some text with `code` and a [link](x.md).\n\n" * 80
        (docs / f"chapter_{i}.md").write_text(text, encoding="utf-8")
    rows = ",\n".join(f'  {{"id": {i}, "name": "item {i}", "tags": []}}' for i in range(400))
    (root / "data.json").write_text("[\n" + rows + "\n]\n", encoding="utf-8")
    (root / "README.md").write_text("# Generated project\n", encoding="utf-8")
    git = shutil.which("git")
    if git:
        ident = ["-c", "user.name=bench", "-c", "user.email=bench@example.invalid"]
        for args in (["init", "-q"], ["add", "-A"], [*ident, "commit", "-q", "-m", "init"]):
            subprocess.run([git, *args], cwd=root, check=False, capture_output=True)
    return ["src", "src/pkg_0", "docs"]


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
        except OSError, ValueError:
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
    ap.add_argument("--session", type=int, default=0, metavar="N")
    ns = ap.parse_args()
    times: list[float] = []
    editable: list[float] = []
    with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as gen:
        env = {**os.environ, "U3K_HOME": home}
        if ns.session:
            ns.project = Path(gen) / "project"
            ns.project.mkdir()
            expand = make_project(ns.project)
            ns.tabs = ns.session
            ns.expand = ns.expand or ",".join(expand)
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
    ok = med <= BUDGET_MS
    if editable:
        ed_med = statistics.median(editable)
        ok = ok and ed_med <= BUDGET_MS
        print(
            f"editable_ms: median {ed_med:.0f}, min {min(editable):.0f}, "
            f"max {max(editable):.0f} (n={len(editable)}) budget {BUDGET_MS} -> "
            f"{'OK' if ed_med <= BUDGET_MS else 'OVER'}"
        )
        record("editable_ms", ed_med, budget=BUDGET_MS)
    print(
        f"startup_to_idle_ms: median {med:.0f}, min {min(times):.0f}, max {max(times):.0f} "
        f"(n={len(times)}) budget {BUDGET_MS} -> {'OK' if med <= BUDGET_MS else 'OVER'}"
    )
    record("startup_to_idle_ms", med, budget=BUDGET_MS)
    record("startup_to_idle_max_ms", max(times))
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
