from __future__ import annotations

from untitled3000.core.syntax import detect_syntax, get_syntax


def test_detect_by_extension_and_name() -> None:
    assert detect_syntax("a/b/main.py") == "python"
    assert detect_syntax("C:\\x\\README.MD") == "markdown"
    assert detect_syntax("settings.jsonc") == "json"
    assert detect_syntax("Makefile") == "makefile"
    assert detect_syntax(".gitignore") == "gitignore"
    assert detect_syntax("noext") == "plain"
    assert detect_syntax(None) == "plain"
    assert detect_syntax("x.unknownext") == "plain"


def test_associations_override() -> None:
    assert detect_syntax("boot.mpy.txt", {"*.mpy.txt": "python"}) == "python"
    assert detect_syntax("x.py", {"*.py": "nonexistent"}) == "python"


def test_comment_tokens() -> None:
    assert get_syntax("python").line_comment == "#"
    assert get_syntax("json").block_comment == ("/*", "*/")
    assert get_syntax("bogus").id == "plain"
