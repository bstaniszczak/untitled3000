from __future__ import annotations

from pathlib import Path

from untitled3000.core import mpy_paths
from untitled3000.core.mpy_paths import DevicePathMapper
from untitled3000.core.mpy_traceback import (
    map_traceback,
    parse_frame_line,
    parse_traceback,
    parse_tracebacks,
)

TB = (
    "Traceback (most recent call last):\r\n"
    '  File "main.py", line 12, in <module>\r\n'
    '  File "/lib/sensor.py", line 4, in read\r\n'
    "OSError: [Errno 19] ENODEV\r\n"
)


def test_parse_basic_crlf() -> None:
    tb = parse_traceback(TB)
    assert tb is not None
    assert [(f.file, f.line, f.function) for f in tb.frames] == [
        ("main.py", 12, "<module>"),
        ("/lib/sensor.py", 4, "read"),
    ]
    assert tb.exc_type == "OSError"
    assert tb.message == "[Errno 19] ENODEV"
    assert tb.summary == "OSError: [Errno 19] ENODEV"
    assert tb.innermost is not None and tb.innermost.file == "/lib/sensor.py"
    assert (tb.first_line, tb.last_line) == (0, 3)
    assert tb.frames[0].text_line == 1


H = "Traceback (most recent call last):\n"


def test_variants_without_function_and_message() -> None:
    syntax = H + '  File "<stdin>", line 3\nSyntaxError: invalid syntax\n'
    tb = parse_traceback(syntax)
    assert tb is not None and tb.frames[0].function is None and tb.exc_type == "SyntaxError"
    kb = H + '  File "<stdin>", line 1, in <module>\nKeyboardInterrupt: \n'
    tb = parse_traceback(kb)
    assert tb is not None and tb.exc_type == "KeyboardInterrupt" and tb.message == ""
    assert tb.summary == "KeyboardInterrupt"
    bare = H + '  File "a.py", line 1, in f\nValueError\n'
    tb = parse_traceback(bare)
    assert tb is not None and tb.exc_type == "ValueError" and tb.message == ""
    imp = H + '  File "main.py", line 1, in <module>\n' + "ImportError: no module named 'foo'\n"
    tb = parse_traceback(imp)
    assert tb is not None and tb.message == "no module named 'foo'"


def test_several_in_repl_output_and_unfinished_tail() -> None:
    text = (
        ">>> import a\r\n"
        + TB
        + ">>> f()\r\nhello\r\n"
        + "Traceback (most recent call last):\r\n"
        + '  File "<stdin>", line 1, in <module>\r\n'
        + "NameError: name 'f' isn't defined\r\n"
        + ">>> g()\r\nTraceback (most recent call last):\r\n"
        + '  File "<stdin>", line 1, in <module>\r\n'
    )
    found = parse_tracebacks(text)
    assert [t.exc_type for t in found] == ["OSError", "NameError"]
    assert found[0].first_line == 1
    partial = parse_tracebacks(text, partial=True)
    assert len(partial) == 3 and not partial[-1].complete
    assert parse_traceback("no errors here\n") is None


def test_header_interrupted_by_new_traceback() -> None:
    text = 'Traceback (most recent call last):\n  File "a.py", line 1, in x\n' + TB
    found = parse_tracebacks(text)
    assert [t.complete for t in found] == [False, True]


def test_parse_frame_line() -> None:
    assert parse_frame_line('  File "lib/x.py", line 7, in go\r\n') == ("lib/x.py", 7, "go")
    assert parse_frame_line('  File "<stdin>", line 3') == ("<stdin>", 3, None)
    assert parse_frame_line("print('File')") is None


def test_map_traceback_to_local_files(tmp_path: Path) -> None:
    (tmp_path / "lib").mkdir()
    (tmp_path / "main.py").write_text("x")
    (tmp_path / "lib" / "sensor.py").write_text("x")
    current = tmp_path / "scratch.py"
    tb = parse_traceback(
        "Traceback (most recent call last):\n"
        '  File "<stdin>", line 2, in <module>\n'
        '  File "main.py", line 12, in <module>\n'
        '  File "/lib/sensor.py", line 4, in read\n'
        '  File "<frozen>", line 1, in x\n'
        '  File "/flash/other.py", line 1, in y\n'
        "OSError: 5\n"
    )
    assert tb is not None
    m = DevicePathMapper(tmp_path, "/", stdin_path=current)
    mapped = map_traceback(tb, m)
    locs = [f.local_path for f in mapped.frames]
    assert locs[0] == current
    assert locs[1] == tmp_path / "main.py"
    assert locs[2] == tmp_path / "lib" / "sensor.py"
    assert locs[3] is None
    assert locs[4] == tmp_path / "flash" / "other.py"
    assert mapped.location is not None and mapped.location.file == "/flash/other.py"
    strict = map_traceback(tb, m, must_exist=True)
    assert [f.local_path is not None for f in strict.frames] == [False, True, True, False, False]


def test_mapper_with_device_root(tmp_path: Path) -> None:
    m = DevicePathMapper(tmp_path / "fw", "/app")
    assert m.to_local("/app/lib/x.py") == tmp_path / "fw" / "lib" / "x.py"
    assert m.to_local("/lib/x.py") is None  # outside the mirrored folder
    assert m.to_local("x.py") is None  # cwd "/" → /x.py, outside /app
    assert (
        DevicePathMapper(tmp_path, "/app", device_cwd="/app").to_local("x.py") == tmp_path / "x.py"
    )
    assert m.to_device(tmp_path / "fw" / "lib" / "x.py") == "/app/lib/x.py"
    assert m.to_device(tmp_path / "elsewhere.py") is None
    assert DevicePathMapper().to_local("main.py") is None
    assert DevicePathMapper().to_local("<stdin>") is None


def test_device_path_helpers() -> None:
    assert mpy_paths.normpath("lib//a/../b.py") == "/lib/b.py"
    assert mpy_paths.normpath("x.py", "/app") == "/app/x.py"
    assert mpy_paths.normpath("\\lib\\x.py") == "/lib/x.py"
    assert mpy_paths.join("/", "lib", "x.py") == "/lib/x.py"
    assert mpy_paths.join("/app/", "/abs") == "/abs"
    assert mpy_paths.relative_to("/lib/x.py", "/") == "lib/x.py"
    assert mpy_paths.relative_to("/app", "/app") == ""
    assert mpy_paths.relative_to("/apple/x", "/app") is None
    assert mpy_paths.parent("/lib/x.py") == "/lib"
    assert mpy_paths.parent("/x.py") == "/"
