"""No literal U+FEFF (byte order mark) inside the sources: it is invisible, and a tool that
strips it would silently change a string such as ``text.startswith("<BOM>")`` — write the
escape instead (review J-8)."""

from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"


def test_no_literal_byte_order_mark_in_the_sources() -> None:
    bom = chr(0xFEFF)
    found = []
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8").removeprefix(bom)
        for number, line in enumerate(text.splitlines(), 1):
            if bom in line:
                found.append(f"{path.relative_to(SRC)}:{number}")
    assert found == [], "write the escape \ufeff instead of the character: " + ", ".join(found)
