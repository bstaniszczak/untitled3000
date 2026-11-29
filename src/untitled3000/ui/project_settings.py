"""*Project: Open Project Settings* and *Docker: Configure Project…*: open the project's
``.untitled/project.json``, creating it first with a commented template
(:mod:`untitled3000.core.project_template`) when it is missing.

Everything that touches the disk or docker runs on the AsyncRuntime; an existing file is
never overwritten (it is created with ``open(…, "x")``). Creating it is announced as a
project.json change, so the Docker pane and the other features use it at once.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from untitled3000.core.async_bridge import run_async

if TYPE_CHECKING:
    from untitled3000.core.project_template import DockerTemplate
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

CONFIG_TIMEOUT_S = 20.0  # docker compose config for the template's service list


def _listing(root: Path) -> list[str]:
    try:
        return [e.name for e in os.scandir(root)]
    except OSError:
        return []


def _has_docker_section(path: Path) -> bool:
    from untitled3000.core.project import load_project_config

    cfg, _err = load_project_config(path)
    return isinstance(cfg.get("docker"), dict)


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


def open_project_settings(
    frame: MainFrame, *, docker_section: bool = False, docker: list[str] | None = None
) -> None:
    """Open ``.untitled/project.json`` of the shown project; create it first (commented
    template) when it is missing. ``docker_section``: *Docker: Configure Project…* — ask
    compose for the services and always write the ``"docker"`` section."""
    from untitled3000.core.project import CONFIG_DIR, CONFIG_FILE

    root = frame.project_root
    if root is None:
        frame.set_status_message("Open a project folder first")
        return
    path = root / CONFIG_DIR / CONFIG_FILE
    app = frame.app

    async def work() -> tuple[bool, bool]:
        """(created, has a "docker" section)."""
        from untitled3000.core.project_template import project_template

        if await asyncio.to_thread(path.is_file):
            return False, await asyncio.to_thread(_has_docker_section, path)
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
        return created, template is not None

    def done(result: tuple[bool, bool]) -> None:
        created, has_docker = result
        if not frame:
            return
        frame.open_file(path)
        if created:
            app.project_config_changed(root)
            frame.set_status_message(
                "Created .untitled/project.json — uncomment what you need and save", timeout=10
            )
        elif docker_section and not has_docker:
            frame.set_status_message(
                'project.json has no "docker" section yet: add "docker": {"service": …, '
                '"compose_files": […]} (see the user guide, Project configuration)',
                timeout=15,
            )

    run_async(
        app.runtime,
        app.dispatcher,
        work(),
        on_done=done,
        on_error=lambda e: frame.show_error(f"Cannot create .untitled/project.json: {e}"),
    )
