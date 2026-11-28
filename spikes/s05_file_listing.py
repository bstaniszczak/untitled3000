"""Spike 5: file listing — ripgrep (`rg --files`) vs pure-Python os.scandir walk.

Run: uv run python spikes/s05_file_listing.py <root> [rg_path]
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time

SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", ".mypy_cache", ".ruff_cache"}


def walk(root: str) -> list[str]:
    out: list[str] = []
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        if e.name not in SKIP_DIRS:
                            stack.append(e.path)
                    else:
                        out.append(e.path)
        except OSError:
            pass
    return out


def main() -> None:
    root = sys.argv[1]
    rg = sys.argv[2] if len(sys.argv) > 2 else shutil.which("rg")
    print("rg on PATH:", shutil.which("rg"))
    t0 = time.perf_counter()
    files = walk(root)
    print(f"scandir walk : {len(files):>7} files in {(time.perf_counter() - t0) * 1000:7.0f} ms")
    if rg:
        t0 = time.perf_counter()
        # --no-ignore: compare like-for-like raw listing speed; real index will respect .gitignore
        p = subprocess.run([rg, "--files", "--no-ignore", "--hidden", "-g", "!.git", root],
                           capture_output=True, check=False)
        n = p.stdout.count(b"\n")
        print(f"rg --files   : {n:>7} files in {(time.perf_counter() - t0) * 1000:7.0f} ms")
        ver = subprocess.run([rg, "--version"], capture_output=True, text=True, check=False)
        print("rg version   :", ver.stdout.splitlines()[0])

    from rapidfuzz import fuzz, process, utils

    rel = [os.path.relpath(f, root) for f in files]
    for q in ("wxstc", "init", "minimap_py"):
        t0 = time.perf_counter()
        res = process.extract(q, rel, scorer=fuzz.WRatio, processor=utils.default_process,
                              limit=20)
        dt = (time.perf_counter() - t0) * 1000
        print(f"rapidfuzz '{q}' over {len(rel)}: {dt:.1f} ms -> {res[0][0] if res else None}")


if __name__ == "__main__":
    main()
