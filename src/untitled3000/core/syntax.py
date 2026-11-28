"""Syntax definitions known to the editor (id, file patterns, comment tokens).

The ui maps a syntax id to a Scintilla lexer and style mapping; core only needs ids for
per-syntax settings, comment toggling and later LSP server selection.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePath


@dataclass(frozen=True, slots=True)
class SyntaxDef:
    id: str
    name: str
    extensions: tuple[str, ...] = ()
    filenames: tuple[str, ...] = ()
    line_comment: str | None = None
    block_comment: tuple[str, str] | None = None
    #: lower-case globs for names that neither ``filenames`` nor a known extension match
    #: (``dockerfile.*`` → ``Dockerfile.dev``); matched case-insensitively
    patterns: tuple[str, ...] = ()


SYNTAXES: tuple[SyntaxDef, ...] = (
    SyntaxDef("plain", "Plain Text", ("txt", "log")),
    SyntaxDef("python", "Python", ("py", "pyw", "pyi"), ("SConstruct", "SConscript"), "#"),
    SyntaxDef(
        "json",
        "JSON",
        ("json", "jsonc", "sublime-settings", "sublime-keymap", "code-workspace"),
        (".babelrc",),
        "//",
        ("/*", "*/"),
    ),
    SyntaxDef("markdown", "Markdown", ("md", "markdown", "mdown"), (), None, ("<!--", "-->")),
    SyntaxDef("toml", "TOML", ("toml",), ("Pipfile",), "#"),
    SyntaxDef("yaml", "YAML", ("yaml", "yml"), (), "#"),
    SyntaxDef(
        "ini",
        "INI",
        ("ini", "cfg", "conf", "properties", "editorconfig"),
        (".editorconfig", ".gitconfig"),
        ";",
    ),
    SyntaxDef("html", "HTML", ("html", "htm", "xhtml", "jinja", "j2"), (), None, ("<!--", "-->")),
    SyntaxDef("xml", "XML", ("xml", "xsd", "xsl", "svg", "csproj"), (), None, ("<!--", "-->")),
    SyntaxDef("css", "CSS", ("css", "scss", "less"), (), None, ("/*", "*/")),
    SyntaxDef(
        "javascript", "JavaScript", ("js", "mjs", "cjs", "jsx", "ts", "tsx"), (), "//", ("/*", "*/")
    ),
    SyntaxDef(
        "cpp",
        "C++",
        ("c", "cc", "cpp", "cxx", "h", "hh", "hpp", "hxx", "ino"),
        (),
        "//",
        ("/*", "*/"),
    ),
    SyntaxDef("shell", "Shell", ("sh", "bash", "zsh"), (".bashrc", ".profile"), "#"),
    SyntaxDef("batch", "Batch", ("bat", "cmd"), (), "REM"),
    SyntaxDef("powershell", "PowerShell", ("ps1", "psm1", "psd1"), (), "#", ("<#", "#>")),
    SyntaxDef("sql", "SQL", ("sql",), (), "--", ("/*", "*/")),
    SyntaxDef("makefile", "Makefile", ("mk", "mak"), ("Makefile", "makefile", "GNUmakefile"), "#"),
    SyntaxDef("diff", "Diff", ("diff", "patch"), ()),
    SyntaxDef(
        "dockerfile",
        "Dockerfile",
        ("dockerfile", "containerfile"),
        ("Dockerfile", "Containerfile", "dockerfile", "containerfile"),
        "#",
        patterns=("dockerfile.*", "containerfile.*"),
    ),
    SyntaxDef(
        "gitignore", "Git Ignore", (), (".gitignore", ".gitattributes", ".dockerignore"), "#"
    ),
)

_BY_ID = {s.id: s for s in SYNTAXES}
_BY_EXT = {ext: s.id for s in SYNTAXES for ext in s.extensions}
_BY_NAME = {name: s.id for s in SYNTAXES for name in s.filenames}


def get_syntax(syntax_id: str) -> SyntaxDef:
    return _BY_ID.get(syntax_id, _BY_ID["plain"])


def all_syntaxes() -> tuple[SyntaxDef, ...]:
    return SYNTAXES


def detect_syntax(
    path: str | PurePath | None, associations: Mapping[str, str] | None = None
) -> str:
    """Syntax id for a file name: ``associations`` (glob → syntax id) wins, then exact
    file names, known extensions, and the syntaxes' ``patterns``."""
    if path is None:
        return "plain"
    name = PurePath(path).name
    if associations:
        for pattern, sid in associations.items():
            if fnmatch.fnmatch(name, pattern) and sid in _BY_ID:
                return sid
    if name in _BY_NAME:
        return _BY_NAME[name]
    if "." in name:
        ext = name.rsplit(".", 1)[1].lower()
        if ext in _BY_EXT:
            return _BY_EXT[ext]
    lower = name.lower()
    for s in SYNTAXES:
        if any(fnmatch.fnmatchcase(lower, p) for p in s.patterns):
            return s.id
    return "plain"
