from __future__ import annotations

from untitled3000.core.textoffsets import runs_from_styles, utf8_runs_to_utf16


def test_runs_from_styles() -> None:
    assert runs_from_styles([]) == []
    assert runs_from_styles([5, 5, 5, 0, 0, 7]) == [(0, 3, 5), (3, 2, 0), (5, 1, 7)]
    assert runs_from_styles(bytes([1, 1, 2])) == [(0, 2, 1), (2, 1, 2)]


def test_ascii_is_identity_and_clamped() -> None:
    text = "import os"
    assert utf8_runs_to_utf16(text, [(0, 6, 5), (6, 3, 0)]) == [(0, 6, 5), (6, 3, 0)]
    assert utf8_runs_to_utf16(text, [(7, 10, 1), (20, 2, 3), (0, 0, 4)]) == [(7, 2, 1)]


def test_multibyte_characters() -> None:
    text = "x = 'żółw' # ok"  # ż ó ł are 2 bytes each in UTF-8, 1 UTF-16 unit
    data = text.encode()
    q1 = data.index(b"'")
    q2 = data.index(b"'", q1 + 1)
    runs = [(0, q1, 0), (q1, q2 + 1 - q1, 6), (q2 + 1, len(data) - q2 - 1, 1)]
    assert utf8_runs_to_utf16(text, runs) == [(0, 4, 0), (4, 6, 6), (10, 5, 1)]


def test_astral_characters_count_two_units() -> None:
    text = "a😀b€c"  # 😀: 4 bytes / 2 units; €: 3 bytes / 1 unit
    by_byte = runs_from_styles([1, 2, 2, 2, 2, 3, 4, 4, 4, 5])
    assert utf8_runs_to_utf16(text, by_byte) == [
        (0, 1, 1),
        (1, 2, 2),
        (3, 1, 3),
        (4, 1, 4),
        (5, 1, 5),
    ]
    # a run boundary inside a character rounds down to the character's start
    assert utf8_runs_to_utf16(text, [(0, 3, 7), (3, 7, 8)]) == [(0, 1, 7), (1, 5, 8)]
    # runs past the end are clamped
    assert utf8_runs_to_utf16(text, [(5, 100, 9)]) == [(3, 3, 9)]


def test_round_trip_against_encoders() -> None:
    text = "ż😀 x\U0001f468\u200d\U0001f469 é"
    data = text.encode("utf-8")
    # one run per character, built from the encoders
    runs: list[tuple[int, int, int]] = []
    pos = 0
    for k, ch in enumerate(text):
        n = len(ch.encode("utf-8"))
        runs.append((pos, n, k))
        pos += n
    assert pos == len(data)
    out = utf8_runs_to_utf16(text, runs)
    expected: list[tuple[int, int, int]] = []
    u = 0
    for k, ch in enumerate(text):
        n = len(ch.encode("utf-16-le")) // 2
        expected.append((u, n, k))
        u += n
    assert out == expected
