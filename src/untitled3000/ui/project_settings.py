"""*Project: Open Project Settings* and *Docker: Configure Project…*: open the project's
``.untitled/project.json``, creating it first with a commented template
(:mod:`untitled3000.core.project_template`) when it is missing.

*Docker: Configure Project…* also adds the ``"docker"`` section to an existing file that has
none (``project_template.add_docker_section`` through ``core/jsonc_edit``: the user's
comments and layout stay as they are). A file open in the editor is edited in its tab as
one undo step (saving it applies it); a closed one is rewritten atomically on disk with its
encoding and line endings. A file with a syntax error is only opened, at the error.

Everything that touches the disk or docker runs on the AsyncRuntime; a missing file is
created with ``open(…, "x")`` so a file that appeared meanwhile is never overwritten.
Creating or rewriting it on disk is announced as a project.json change, so the Docker pane
and the other features use it at once.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from untitled3000.core.async_bridge import run_async
from untitled3000.core.textpos import Pos

if TYPE_CHECKING:
    from untitled3000.core.jsonc import JsoncError
    from untitled3000.core.project_template import DockerTemplate
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

CONFIG_TIMEOUT_S = 20.0  # docker compose config for the template's service list


def _listing(root: Path) -> list[str]:
    try:
        return [e.name for e in os.scandir(root)]
    except OSError:
        return []


async def _docker_template(root: Path, docker: list[str] | None, ask_docker: bool) -> Any:
    """What the ``"docker"`` section says: compose's own files in the project, the services
    (``docker compose config``, only when ``ask_docker``) and guesses for the service and
    the test command. ``None`` without any compose file and without ``ask_docker``."""
    from untitled3000.core.docker import default_compose_files
    from untitled3000.core.docker_packages import pick_service
    from untitled3000.core.project_template import DockerTemplate, guess_test_command

    names = await asyncio.to_thread(_listing, root)
    files = tuple(await asyncio.to_thread(default_compose_files, root))
    test = guess_test_command(names)
    if not ask_docker:
        return DockerTemplate(test_command=test, compose_files=files) if files else None
    services: tuple[str, ...] = ()
    service = ""
    problem = ""
    if files:
        from untitled3000.services.docker.cli import project_cli

        try:
            cli = await project_cli(root, docker=docker)
            project = await asyncio.wait_for(cli.config(), CONFIG_TIMEOUT_S)
            services = tuple(project.service_names)
            pick = pick_service(project)
            service = pick.service or (pick.candidates[0] if pick.candidates else "")
        except Exception as e:  # docker missing / engine down: the template still helps
            problem = str(e) or type(e).__name__
            log.info("project.json template: compose config failed: %s", problem)
    return DockerTemplate(services, service, test, files, problem)


@dataclass
class _Outcome:
    """What happened to project.json; ``text`` + ``offset`` (characters) = where the caret
    goes."""

    kind: str  # created | opened | exists | added (on disk) | in_view (to add there) | error
    text: str = ""
    offset: int = 0
    template: DockerTemplate | None = None
    error: JsoncError | None = None


def _docker_state(text: str) -> _Outcome | None:
    """``exists`` (at the section) / ``error`` (at the syntax error), ``None`` = add it."""
    from untitled3000.core.jsonc import JsoncError
    from untitled3000.core.jsonc_edit import member_at

    try:
        at = member_at(text, "docker")
    except JsoncError as e:
        return _Outcome("error", text, _offset_of(text, e.line, e.col), error=e)
    return None if at is None else _Outcome("exists", text, at)


def _offset_of(text: str, line: int, col: int) -> int:
    """Character offset of a 1-based line / column."""
    start = 0
    for _ in range(max(0, line - 1)):
        nl = text.find("\n", start)
        if nl < 0:
            return len(text)
        start = nl + 1
    return min(start + max(0, col - 1), len(text))


def _pos(text: str, offset: int) -> Pos:
    """Line / UTF-8 byte column of a character offset."""
    line_start = text.rfind("\n", 0, offset) + 1
    return Pos(text.count("\n", 0, offset), len(text[line_start:offset].encode("utf-8")))


def _add_on_disk(path: Path, template: DockerTemplate, fallback_encoding: str) -> _Outcome:
    """Add the section to the closed file (atomic write, its encoding and line endings kept).
    Blocking."""
    from untitled3000.core.project_template import add_docker_section
    from untitled3000.core.textfile import read_text_file, write_text_file

    loaded = read_text_file(path, fallback_encoding=fallback_encoding)
    state = _docker_state(loaded.text)  # again: it may have changed while docker answered
    if state is not None:
        return state
    new, at = add_docker_section(loaded.text, template)
    write_text_file(path, new, loaded.fmt, atomic=True)
    return _Outcome("added", new, at)


def _replace_text(view: EditorView, new: str) -> None:
    """Make the view's text ``new`` with one replacement of the part that differs (one undo
    step; the caret, folds and markers elsewhere stay)."""
    old = view.GetText()
    p = 0
    limit = min(len(old), len(new))
    while p < limit and old[p] == new[p]:
        p += 1
    s = 0
    while s < limit - p and old[len(old) - 1 - s] == new[len(new) - 1 - s]:
        s += 1
    start = len(old[:p].encode("utf-8"))
    end = len(old[: len(old) - s].encode("utf-8"))
    with view.undo_group():
        view.SetTargetRange(start, end)
        view.ReplaceTarget(new[p : len(new) - s])


def open_project_settings(
    frame: MainFrame, *, docker_section: bool = False, docker: list[str] | None = None
) -> None:
    """Open ``.untitled/project.json`` of the shown project; create it first (commented
    template) when it is missing. ``docker_section``: *Docker: Configure Project…* — ask
    compose for the services and write the ``"docker"`` section: into a new file, or added
    to an existing one without it; with one, the file opens at it."""
    from untitled3000.core.paths import normalize_path
    from untitled3000.core.project import CONFIG_DIR, CONFIG_FILE

    root = frame.project_root
    if root is None:
        frame.set_status_message("Open a project folder first")
        return
    path = normalize_path(root / CONFIG_DIR / CONFIG_FILE)
    app = frame.app
    open_view = frame.find_view(path) if docker_section else None
    snapshot = open_view.GetText() if open_view is not None else None  # may be unsaved
    fallback = str(app.settings.get("files.fallback_encoding", "system"))

    async def work() -> _Outcome:
        from untitled3000.core.project_template import project_template
        from untitled3000.core.textfile import read_text_file

        if snapshot is None and await asyncio.to_thread(path.is_file):
            if not docker_section:
                return _Outcome("opened")
            loaded = await asyncio.to_thread(read_text_file, path, fallback_encoding=fallback)
            text = loaded.text
        elif snapshot is not None:
            text = snapshot
        else:
            template: DockerTemplate | None = await _docker_template(root, docker, docker_section)
            text = project_template(docker=template)

            def write() -> bool:
                path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    with open(path, "x", encoding="utf-8", newline="\n") as f:
                        f.write(text)
                except FileExistsError:  # created meanwhile: never overwrite
                    return False
                return True

            created = await asyncio.to_thread(write)
            return _Outcome("created" if created else "opened")
        state = _docker_state(text)
        if state is not None:
            return state
        section: DockerTemplate = await _docker_template(root, docker, True)
        if snapshot is not None:
            return _Outcome("in_view", template=section)
        return await asyncio.to_thread(_add_on_disk, path, section, fallback)

    def open_at(outcome: _Outcome, message: str, *, error: bool = False) -> None:
        """Open the file with the caret at the outcome's offset, then say ``message`` (after
        the tab has loaded: opening it sets the status bar too)."""
        pos = _pos(outcome.text, outcome.offset)

        def arrived(view: EditorView) -> None:
            at = view.offset_of(pos)
            view.EnsureVisibleEnforcePolicy(view.LineFromPosition(at))
            view.set_selections([(at, at)])
            view.VerticalCentreCaret()
            if error:
                frame.show_error(message)
            else:
                frame.set_status_message(message, timeout=10)

        frame.open_file(path, then=arrived)

    def done(outcome: _Outcome) -> None:
        if not frame:
            return
        kind = outcome.kind
        if kind == "in_view":
            assert outcome.template is not None
            view = frame.find_view(path)
            if view is None:  # closed meanwhile: on disk then
                run_async(
                    app.runtime,
                    app.dispatcher,
                    asyncio.to_thread(_add_on_disk, path, outcome.template, fallback),
                    on_done=done,
                    on_error=failed,
                )
                return
            from untitled3000.core.project_template import add_docker_section

            text = view.GetText()
            state = _docker_state(text)  # edited meanwhile?
            if state is not None:
                done(state)
                return
            new, at = add_docker_section(text, outcome.template)
            _replace_text(view, new)
            open_at(
                _Outcome("added", new, at),
                'Added the "docker" section to project.json — check it and save to apply',
            )
        elif kind == "added":
            app.project_config_changed(root)
            open_at(outcome, 'Added the "docker" section to .untitled/project.json')
        elif kind == "exists":
            open_at(outcome, 'project.json already has a "docker" section')
        elif kind == "error":
            open_at(
                outcome,
                f"project.json was not changed — fix its syntax error first ({outcome.error})",
                error=True,
            )
        else:
            frame.open_file(path)
            if kind == "created":
                app.project_config_changed(root)
                frame.set_status_message(
                    "Created .untitled/project.json — uncomment what you need and save",
                    timeout=10,
                )

    def failed(e: BaseException) -> None:
        frame.show_error(f"Cannot write .untitled/project.json: {e}")

    run_async(app.runtime, app.dispatcher, work(), on_done=done, on_error=failed)
