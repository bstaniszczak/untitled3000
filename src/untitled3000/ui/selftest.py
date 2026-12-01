"""``untitled3000 --self-test``: a scripted smoke test of a build, run inside the real app.

Meant for installed builds (Windows installer, AppImage, macOS .app) where no test suite is
available: start the app with a throw-away ``U3K_HOME`` and ``--self-test``; it walks through
the features that depend on bundled files or on the platform, prints one line per check and
exits with 0 (all passed) or 1::

    SELFTEST docs ok — documentation tab rendered, 2345 characters (…/docs)
    SELFTEST preview ok — Markdown preview rendered, 30 characters
    SELFTEST edit_save ok — edited and saved
    SELFTEST git ok — gutter shows the modified line (git: …)
    SELFTEST bundled ok — ruff 0.17.6, v24.19.0, python 3.12.14, ripgrep 16.0.0, uv 0.13.10, git …
    SELFTEST lsp ok — basedpyright running (bundled), ruff running (bundled); …
    SELFTEST RESULT ok

Checks (each with a timeout; never blocks the GUI thread — polled with timers):

* **docs** — Help: Documentation opens the bundled ``docs/README.md`` and its WebView loads
  the preview page (bundled ``data/preview``, WebView2 / WebKitGTK / WKWebView);
* **preview** — a Markdown file's preview renders;
* **edit_save** — a file is edited and saved (encoding round trip on disk);
* **git** — in a fresh repository (skipped when the editor finds no git: ``git.path``,
  PATH, the bundled MinGit) the gutter marks a modified line;
* **bundled** — installed builds with bundled tools (:mod:`untitled3000.core.bundled`):
  each bundled program runs (``--version``; Python imports ssl / sqlite3 / venv / pip);
* **lsp** — a Python file in a fresh folder without a virtual environment: basedpyright and
  ruff reach "running", both report a diagnostic and basedpyright answers a hover; the line
  says for each server whether the bundled copy was used (``packaging/smoke_windows.ps1``
  runs the self-test once more with a PATH without any tools and requires "bundled");
* **redirection_guard** — Windows: the editor does not run with RedirectionGuard (inherited
  from the process that started it, e.g. an Inno Setup installer; see
  :func:`untitled3000.platform.redirection_guard`) — ``packaging/smoke_windows.ps1`` also
  runs the self-test *from the installer* to check that;
* **lsp_venv** — a trusted project (the self-test opens its own temporary folder as the
  project and trusts it; a project's programs run only in trusted folders, and the check is
  about a project's own servers, not those of an outside file) whose own ``.venv`` (made by
  ``uv``; on Windows its
  base Python reached through a junction, like uv's own Pythons) holds the Python language server
  (:mod:`untitled3000.services.selftest_venv`): uv's launcher ``.exe`` starts and the server
  answers ``initialize`` (skipped without ``uv`` on PATH);
* **child_env** — installed Linux builds only: programs we start do not inherit the
  bundle's ``LD_LIBRARY_PATH``.

Temporary files go to a fresh temporary directory, removed at the end.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from untitled3000.core import programs
from untitled3000.core.paths import normalize_path
from untitled3000.services.process import popen_kwargs

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame

POLL_MS = 100
STEP_TIMEOUT = 30.0
LSP_TIMEOUT = 90.0  # first start of basedpyright (Node) on a cold disk / slow machine

#: A step yields predicates (``lambda: bool``) to wait for and finally returns its message.
type Step = Callable[[], Iterator[Callable[[], bool]]]


def _say(text: str) -> None:
    out = sys.stdout
    if out is not None:  # a windowed build without redirected output has no stdout
        print(text, flush=True)


class SelfTest:
    def __init__(self, frame: MainFrame) -> None:
        self.frame = frame
        self.tmp = Path(tempfile.mkdtemp(prefix="u3k-selftest-"))
        self.failed = False
        self.exit_code = 0
        self._steps: list[tuple[str, Step]] = [
            ("docs", self.step_docs),
            ("preview", self.step_preview),
            ("edit_save", self.step_edit_save),
            ("git", self.step_git),
            ("bundled", self.step_bundled),
            ("lsp", self.step_lsp),
            ("redirection_guard", self.step_redirection_guard),
            ("lsp_venv", self.step_lsp_venv),
            ("child_env", self.step_child_env),
        ]
        self._current: tuple[str, Iterator[Callable[[], bool]], float] | None = None
        self._timeouts = {"lsp": LSP_TIMEOUT, "lsp_venv": LSP_TIMEOUT}
        self._message = ""

    # -- driver ---------------------------------------------------------------------------
    def _later(self, ms: int, fn: Callable[..., None], *args: object) -> None:
        self.frame.app.dispatcher.call_later(ms / 1000, lambda: fn(*args))

    def start(self) -> None:
        self._later(500, self._next_step)

    def _next_step(self) -> None:
        if not self._steps:
            self._finish()
            return
        name, step = self._steps.pop(0)
        self._message = ""
        self._current = (name, step(), time.monotonic())
        self._advance(None)

    def _advance(self, wait: Callable[[], bool] | None) -> None:
        assert self._current is not None
        name, it, started = self._current
        try:
            if wait is not None and not wait():
                limit = self._timeouts.get(name, STEP_TIMEOUT)
                if time.monotonic() - started > limit:
                    waiting = f" ({self._message})" if self._message else ""
                    raise TimeoutError(f"timed out after {limit:g} s{waiting}")
                self._later(POLL_MS, self._advance, wait)
                return
            nxt = next(it)
        except StopIteration as done:
            self._report(name, "ok", str(done.value or ""))
            self._later(POLL_MS, self._next_step)
            return
        except _Skip as e:
            self._report(name, "skipped", str(e))
            self._later(POLL_MS, self._next_step)
            return
        except Exception as e:
            self.failed = True
            self._report(name, "FAIL", f"{type(e).__name__}: {e}")
            self._later(POLL_MS, self._next_step)
            return
        self._later(POLL_MS, self._advance, nxt)

    def _report(self, name: str, status: str, detail: str) -> None:
        _say(f"SELFTEST {name} {status}" + (f" — {detail}" if detail else ""))

    def _finish(self) -> None:
        self.exit_code = 1 if self.failed else 0
        _say(f"SELFTEST RESULT {'FAIL' if self.failed else 'ok'}")
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.frame.Close(force=True)

    # -- steps ----------------------------------------------------------------------------
    def step_docs(self) -> Iterator[Callable[[], bool]]:
        from untitled3000.core.paths import docs_dir
        from untitled3000.ui.docs_viewer import DocsPage

        readme = docs_dir() / "README.md"
        if not readme.is_file():
            raise FileNotFoundError(readme)
        nb = self.frame.notebook
        if not self.frame.run_command("help.open_docs"):
            raise RuntimeError("help.open_docs did not run")
        page = nb.GetPage(nb.GetSelection())
        if not isinstance(page, DocsPage):
            raise RuntimeError("no documentation tab")
        yield lambda: page.preview.ready and page.preview.rendered_chars > 0
        chars = page.preview.rendered_chars
        nb.DeletePage(nb.GetPageIndex(page))
        return f"documentation tab rendered, {chars} characters ({readme.parent})"

    def _open(self, path: Path) -> Iterator[Callable[[], bool]]:
        self.frame.open_file(path)
        yield lambda: self.frame.find_view(normalize_path(path)) is not None

    def _open_project(self, root: Path) -> Iterator[Callable[[], bool]]:
        """Switch to folder ``root`` as the project (the current one is parked), like
        Open Folder, and wait until it is prepared."""
        self.frame.open_folder(root)
        key = normalize_path(root)
        yield lambda: self.frame.project_root == key and not self.frame.opener.pending

    def step_preview(self) -> Iterator[Callable[[], bool]]:
        p = self.tmp / "self-test.md"
        p.write_text("# Self-test\n\nZażółć **gęślą** jaźń.\n", encoding="utf-8")
        yield from self._open(p)
        view = self.frame.find_view(normalize_path(p))
        assert view is not None
        view.SetFocus()
        if not self.frame.run_command("view.toggle_preview"):
            raise RuntimeError("view.toggle_preview did not run")
        page: Any = view.page
        yield lambda: page.preview is not None and page.preview.rendered_chars > 0
        return f"Markdown preview rendered, {page.preview.rendered_chars} characters"

    def step_edit_save(self) -> Iterator[Callable[[], bool]]:
        p = self.tmp / "self-test.txt"
        p.write_text("line 1\n", encoding="utf-8")
        yield from self._open(p)
        view = self.frame.find_view(normalize_path(p))
        assert view is not None
        view.SetFocus()
        view.DocumentEnd()
        view.AddText("zażółć\n")
        if not self.frame.run_command("file.save"):
            raise RuntimeError("file.save did not run")
        yield lambda: p.read_text(encoding="utf-8") == "line 1\nzażółć\n"
        return "edited and saved"

    def step_git(self) -> Iterator[Callable[[], bool]]:
        from untitled3000.core import bundled
        from untitled3000.services.git import GitNotFound
        from untitled3000.ui.editor import git_decor

        try:  # the editor's own lookup: git.path, PATH, the bundled MinGit
            git = self.frame.app.git.runner.executable()
        except GitNotFound:
            raise _Skip("no git (git.path, PATH, bundled)") from None
        origin = "bundled" if bundled.is_bundled(git) else git
        repo = self.tmp / "repo"
        repo.mkdir()
        target = repo / "a.txt"
        target.write_text("".join(f"line {i}\n" for i in range(1, 11)), encoding="utf-8")
        env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": str(self.tmp / "empty-gitconfig"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Self Test",
            "GIT_AUTHOR_EMAIL": "self-test@example.invalid",
            "GIT_COMMITTER_NAME": "Self Test",
            "GIT_COMMITTER_EMAIL": "self-test@example.invalid",
        }
        (self.tmp / "empty-gitconfig").write_text("", encoding="utf-8")
        no_console: Any = popen_kwargs()
        for args in (["init", "-q"], ["add", "a.txt"], ["commit", "-q", "-m", "init"]):
            # a few ms each: acceptable on the GUI thread in a self-test run
            subprocess.run(
                [git, *args], cwd=repo, env=env, check=True, capture_output=True, **no_console
            )
        self.frame.workspace.load(repo)
        yield from self._open(target)
        view = self.frame.find_view(normalize_path(target))
        assert view is not None
        pos = view.PositionFromLine(4)
        view.SetTargetRange(pos, view.GetLineEndPosition(4))
        view.ReplaceTarget("changed by the self-test")
        modified = 1 << git_decor.MARKERS[git_decor.MODIFIED]
        yield lambda: bool(view.MarkerGet(4) & modified)
        return f"gutter shows the modified line (git: {origin})"

    def step_bundled(self) -> Iterator[Callable[[], bool]]:
        """Every program of the bundle runs (installed builds that have one)."""
        from untitled3000.core import bundled

        tools = bundled.tools_dir()
        if tools is None:
            raise _Skip("no bundled tools (running from source, or a build without them)")
        probes = {
            "ruff": ["--version"],
            "node": ["--version"],
            "python": [
                "-c",
                "import sys, ssl, sqlite3, venv, pip; print('python', sys.version.split()[0])",
            ],
            "rg": ["--version"],
            "uv": ["--version"],
            "git": ["--version"],
        }
        no_console: Any = popen_kwargs()
        found: list[str] = []
        for name, args in probes.items():
            if name not in bundled.layout():
                continue
            argv = bundled.program(name, tools)
            if argv is None:
                raise RuntimeError(f"bundled {name} missing in {tools}")
            # a few hundred ms each: acceptable on the GUI thread in a self-test run
            out = subprocess.run(
                [*argv, *args], capture_output=True, text=True, timeout=60, **no_console
            )
            if out.returncode != 0:
                raise RuntimeError(f"bundled {name} failed: {out.stderr.strip() or out.stdout}")
            lines = out.stdout.strip().splitlines()
            found.append(lines[0] if lines else f"{name} (no output)")
        return f"{', '.join(found)} ({tools})"
        yield  # a generator like the other steps

    def step_lsp(self) -> Iterator[Callable[[], bool]]:
        """basedpyright + ruff on a Python file in a folder without a virtual environment."""
        from untitled3000.core import bundled

        hub = self.frame.app.lsp
        names = hub.servers_for("python") if hub.enabled() else []
        if not names:
            raise _Skip("no Python language server configured")
        folder = self.tmp / "lsp-project"
        folder.mkdir()
        p = folder / "self_test.py"
        # expected: an unused import (from ruff), str assigned to an int (from basedpyright)
        p.write_text(
            'import os\n\n\ndef greet(name: str) -> str:\n    return "Hello " + name\n\n\n'
            'count: int = greet("x")\n',
            encoding="utf-8",
        )
        yield from self._open(p)
        view = self.frame.find_view(normalize_path(p))
        assert view is not None
        view.SetFocus()
        self._message = "the document never reached the language servers"
        yield lambda: view.lsp_doc is not None
        doc: Any = view.lsp_doc
        proj = doc.project

        def settled() -> bool:
            states = [proj.states.get(n) for n in names]
            self._message = ", ".join(
                f"{n} {st.state if st else 'stopped'}" for n, st in zip(names, states, strict=True)
            )
            return all(
                st is not None
                and (
                    st.state in ("running", "missing")
                    or (st.state == "crashed" and not st.will_restart)
                )
                for st in states
            )

        yield settled
        bad = {n: proj.states[n] for n in names if proj.states[n].state != "running"}
        if bad and len(bad) == len(names) and bundled.tools_dir() is None:
            raise _Skip(
                "language servers not installed: "
                + "; ".join(f"{n} {st.state}" for n, st in bad.items())
            )
        if bad:
            raise RuntimeError("; ".join(f"{n} {st.state}: {st.message}" for n, st in bad.items()))

        def diagnosed() -> bool:
            have = {d.server for d in proj.store.get(doc.uri)}
            self._message = f"diagnostics from {sorted(have)}, want {names}"
            return all(n in have for n in names)

        yield diagnosed
        hover = proj.manager.hover(doc.uri, {"line": 7, "character": 15})  # on "greet("
        self._message = "no hover answer"
        yield hover.done
        result = hover.result()
        contents = result.get("contents") if result else None
        text = str(contents.get("value", "") if isinstance(contents, dict) else contents or "")
        if "greet" not in text:
            raise RuntimeError(f"unexpected hover answer: {text!r}")
        details = proj.manager.describe()
        self._message = "no server details"
        yield details.done
        parts = [
            f"{d.name} {d.state} ({'bundled' if d.bundled else d.command[0]})"
            for d in details.result()
            if d.name in names
        ]
        n_diag = len(proj.store.get(doc.uri))
        return f"{', '.join(parts)}; {n_diag} diagnostics, hover ok"

    def step_redirection_guard(self) -> Iterator[Callable[[], bool]]:
        """Windows: the editor must not run with RedirectionGuard — everything it starts
        would inherit it and could not follow the user's junctions (uv's Pythons …)."""
        from untitled3000 import platform

        if sys.platform != "win32":
            raise _Skip("Windows only")
        if platform.redirection_guard():
            raise RuntimeError(
                "started with RedirectionGuard (inherited from the parent process, e.g. an "
                "Inno Setup installer): programs it starts cannot follow the user's junctions"
            )
        return "not inherited"
        yield  # a generator like the other steps

    def step_lsp_venv(self) -> Iterator[Callable[[], bool]]:
        """A project's own ``.venv`` (made by uv) provides the Python language server: its
        console script — uv's launcher ``.exe`` on Windows — starts and answers
        ``initialize``."""
        from untitled3000.core import bundled
        from untitled3000.core.paths import is_frozen
        from untitled3000.services import selftest_venv
        from untitled3000.services.lsp.servers import path_python

        uv = programs.which("uv")
        if uv is None:
            raise _Skip("no uv on PATH")
        hub = self.frame.app.lsp
        if not hub.enabled() or "basedpyright" not in hub.servers_for("python"):
            raise _Skip("basedpyright is not a configured Python language server")
        shipped = bundled.program("python")
        python = shipped[0] if shipped else (path_python() if is_frozen() else sys.executable)
        if python is None:
            raise _Skip("no Python for the virtual environment")
        folder = self.tmp / "venv-project"
        # a few seconds (offline, a private cache): acceptable on the GUI thread here.
        # Windows: the base Python through a junction, like uv's own Pythons.
        try:
            script = selftest_venv.make_project(
                folder, uv, python, via_link=sys.platform == "win32"
            )
        except subprocess.CalledProcessError as e:
            err = (e.stderr or b"").decode(errors="replace").strip()
            raise RuntimeError(f"uv failed: {' '.join(map(str, e.cmd))}: {err}") from None
        # a project's own programs (its .venv) run only in a trusted folder; this throw-away
        # folder lives in the self-test's temporary home, so trusting it changes nothing else.
        # Trusted before it is shown: no trust question.
        self.frame.app.trust.trust(folder)
        # the folder is opened as the project: its file then talks to the project's servers
        # at once (as an outside file of the git step's repository, the folder's .venv would
        # give it the folder's servers too, but only after a look for the project markers)
        self._message = "the folder never became the project"
        yield from self._open_project(folder)
        p = folder / "self_test.py"
        p.write_text("x = 1\n", encoding="utf-8")
        yield from self._open(p)
        view = self.frame.find_view(normalize_path(p))
        assert view is not None
        view.SetFocus()
        self._message = "the document never reached the language servers"
        yield lambda: view.lsp_doc is not None
        proj: Any = view.lsp_doc.project
        if normalize_path(proj.root) != normalize_path(folder):
            raise RuntimeError(f"the file talks to the servers of {proj.root}, not {folder}")

        def settled() -> bool:
            st = proj.states.get("basedpyright")
            self._message = f"basedpyright {st.state if st else 'stopped'}"
            return st is not None and (
                st.state in ("running", "missing")
                or (st.state == "crashed" and not st.will_restart)
            )

        yield settled
        details = proj.manager.describe()
        self._message = "no server details"
        yield details.done
        d = next(x for x in details.result() if x.name == "basedpyright")
        used = d.command[0] if d.command else "?"
        if d.state != "running":
            tail = " | ".join(d.stderr) or proj.states["basedpyright"].message
            tail = " | ".join(tail.splitlines())
            raise RuntimeError(f"{script.name} from the project's .venv {d.state}: {tail}")
        if normalize_path(Path(used)) != normalize_path(script):
            raise RuntimeError(f"started {used}, not the project's {script}")
        if d.server_info.get("name") != selftest_venv.SERVER_NAME:
            raise RuntimeError(f"unexpected server: {d.server_info}")
        return f"{script.name} from the project's .venv answered initialize ({python})"

    def step_child_env(self) -> Iterator[Callable[[], bool]]:
        """Programs we start must not see the bundle's libraries (Linux builds)."""
        from untitled3000.core.paths import is_frozen

        if not sys.platform.startswith("linux") or not is_frozen():
            raise _Skip("only for installed Linux builds")
        bundle = str(vars(sys)["_MEIPASS"])
        out = subprocess.run(
            ["sh", "-c", 'printf %s "$LD_LIBRARY_PATH"'], capture_output=True, check=True
        ).stdout.decode()
        if bundle in out:
            raise RuntimeError(f"child processes inherit LD_LIBRARY_PATH={out}")
        return f"LD_LIBRARY_PATH of child processes: {out or '(unset)'}"
        yield  # a generator like the other steps


class _Skip(Exception):
    pass
