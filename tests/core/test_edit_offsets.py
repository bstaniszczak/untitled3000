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


def test_random_edits_in_a_long_text_with_many_places() -> None:
    """More places than anchors: anchors are shifted, dropped and evicted, never wrong."""
    rng = random.Random(11)
    for _round in range(100):
        doc = Doc(_random_text(rng, 300))
        offsets = EditOffsets()
        places = [_boundary(doc, rng) for _ in range(12)]
        for _ in range(80):
            k = rng.randrange(len(places))
            at = min(places[k], len(doc.data))
            at = _boundary(doc, rng) if rng.random() < 0.2 else at
            while at < len(doc.data) and doc.data[at] & 0xC0 == 0x80:
                at += 1  # a character boundary
            if rng.random() < 0.6 or at >= len(doc.data):
                text = _random_text(rng, rng.randint(1, 3))
                raw = text.encode()
                doc.data = doc.data[:at] + raw + doc.data[at:]
                pos = offsets.insert(doc.count, at, len(raw), len(text))
                new = at + len(raw)
            else:
                gone = doc.data[at:].decode()[: rng.randint(1, 3)]
                raw = gone.encode()
                doc.data = doc.data[:at] + doc.data[at + len(raw) :]
                pos = offsets.delete(doc.count, at, len(raw), len(gone))
                new = at
            assert pos == doc.chars_before(at)
            for j in range(len(places)):  # the other places move with the edits
                if j != k and places[j] > at:
                    places[j] += new - at if places[j] >= at + len(raw) else 0
            places[k] = new


def test_carets_typing_far_apart_count_nothing_after_the_first_edits() -> None:
    carets = 6
    doc = Doc("x" * 600_000)
    offsets = EditOffsets()
    spots = [i * 100_000 for i in range(carets)]
    warm = -1
    for round_no in range(30):
        for k in range(carets):  # every caret types one character, in order
            at = spots[k]
            doc.data = doc.data[:at] + b"a" + doc.data[at:]
            pos = offsets.insert(doc.count, at, 1, 1)
            assert pos == at  # all ASCII: character offset = byte offset
            for j in range(carets):
                spots[j] += 1 if j >= k else 0
        if round_no == 1:
            warm = doc.counted  # the first edits found their places
    assert doc.counted == warm  # then: no count at all, the gap is never walked
    assert warm <= 2 * 600_000  # and finding the places cost one pass at most (twice)


def test_more_carets_than_anchors_still_correct() -> None:
    doc = Doc("é" * 5_000)
    offsets = EditOffsets()
    spots = [i * 400 for i in range(12)]  # bytes (2 per character)
    for _ in range(5):
        for k in range(12):
            at = spots[k]
            doc.data = doc.data[:at] + b"b" + doc.data[at:]
            assert offsets.insert(doc.count, at, 1, 1) == doc.chars_before(at)
            for j in range(12):
                spots[j] += 1 if j >= k else 0
