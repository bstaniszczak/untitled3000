"""Generate ``data/preview/pygments.css`` (code colours of the Markdown preview).

uv run python tools/gen_preview_css.py          # (re)write the stylesheet
uv run python tools/gen_preview_css.py --check  # exit 1 if it is stale (used by tests)
"""

from __future__ import annotations

import sys

from untitled3000.core.markdown.assets import preview_dir
from untitled3000.core.markdown.highlight import pygments_css


def main(argv: list[str]) -> int:
    target = preview_dir() / "pygments.css"
    css = pygments_css()
    if "--check" in argv:
        current = target.read_text(encoding="utf-8") if target.exists() else ""
        if current != css:
            print(f"{target} is stale: run uv run python tools/gen_preview_css.py")
            return 1
        return 0
    target.write_bytes(css.encode("utf-8"))
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
