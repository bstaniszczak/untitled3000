"""core/edit_offsets: character offsets of edits, kept incrementally (no wx)."""

from __future__ import annotations

import random

from untitled3000.core.edit_offsets import EditOffsets


class Doc:
    """A UTF-8 document with Scintilla's byte offsets; counts the work done by ``count``."""

    def __init__(self, text: str) -> None:
        self.data = text.encode()
        self.counted = 0

    def count(self, a: int, b: int) -> int:
        assert 0 <= a <= b <= len(self.data)
        self.counted += b - a
        return len(self.data[a:b].decode())

    def chars_before(self, byte: int) -> int:
        return len(self.data[:byte].decode())


ALPHABET = "abc ąę\n€𝄞"


def _random_text(rng: random.Random, n: int) -> str:
    return "".join(rng.choice(ALPHABET) for _ in range(n))


def _boundary(doc: Doc, rng: random.Random) -> int:
    text = doc.data.decode()
    return len(text[: rng.randint(0, len(text))].encode())


def test_random_edits_match_a_full_count() -> None:
    rng = random.Random(7)
    for _round in range(200):
        doc = Doc(_random_text(rng, rng.randint(0, 40)))
        offsets = EditOffsets()
        for _ in range(30):
            at = _boundary(doc, rng)
            if rng.random() < 0.5 or not doc.data:
                text = _random_text(rng, rng.randint(1, 4))
                raw = text.encode()
                doc.data = doc.data[:at] + raw + doc.data[at:]
                pos = offsets.insert(doc.count, at, len(raw), len(text))
            else:
                end_text = doc.data[at:].decode()
                n = rng.randint(1, max(len(end_text), 1))
                gone = end_text[:n]
                if not gone:
                    continue
                raw = gone.encode()
                doc.data = doc.data[:at] + doc.data[at + len(raw) :]
                known = rng.random() < 0.8
                pos = offsets.delete(doc.count, at, len(raw), len(gone) if known else None)
            assert pos == doc.chars_before(at)
            if rng.random() < 0.05:
                offsets.reset()


def test_typing_and_backspace_cost_nothing_after_the_first_edit() -> None:
    doc = Doc("x" * 10_000)
    offsets = EditOffsets()
    at = 5_000
    doc.data = doc.data[:at] + b"a" + doc.data[at:]
    assert offsets.insert(doc.count, at, 1, 1) == 5_000
    first = doc.counted
    assert first == 5_000  # once: from the start
    for i in range(1, 50):  # typing on
        at += 1
        doc.data = doc.data[:at] + b"b" + doc.data[at:]
        assert offsets.insert(doc.count, at, 1, 1) == 5_000 + i
    at += 1  # the caret is after the last character typed
    for _ in range(20):  # backspace
        at -= 1
        doc.data = doc.data[:at] + doc.data[at + 1 :]
        assert offsets.delete(doc.count, at, 1, 1) == at
    assert doc.counted == first


def test_a_reset_counts_from_the_start_again() -> None:
    doc = Doc("é" * 100)
    offsets = EditOffsets()
    assert offsets.insert(doc.count, 100, 0 + 1, 1) == 50
    offsets.reset()
    doc.counted = 0
    assert offsets.delete(doc.count, 100, 1, 1) == 50
    assert doc.counted == 100
