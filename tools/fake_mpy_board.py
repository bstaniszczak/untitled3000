"""Serve a fake MicroPython board over TCP, to try the editor without hardware.

    uv run python tools/fake_mpy_board.py --port 7777 --seed path/to/files

then set ``"micropython.port": "socket://127.0.0.1:7777"``. A thin entry for
``tests/fake_micropython.py`` (the fake is a test double, not part of the application);
run it from a source checkout. Options: ``--host``, ``--port``, ``--seed``, ``--platform``,
``--machine``, ``--no-hashlib``, ``--no-raw-paste``.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.fake_micropython import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
