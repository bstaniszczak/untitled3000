"""core/project_template: the commented project.json the editor creates."""

from __future__ import annotations

from untitled3000.core import jsonc
from untitled3000.core.docker import PROJECT_DOCKER_KEYS, ProjectDocker, project_docker
from untitled3000.core.project_template import (
    DockerTemplate,
    guess_test_command,
    project_template,
)

TOP_KEYS = ("name", "exclude", "python", "settings", "syntax", "terminal", "micropython")


def test_without_docker_everything_is_commented_out() -> None:
    text = project_template()
    assert jsonc.loads(text) == {}
    for key in (*TOP_KEYS, "docker"):
        assert f'"{key}"' in text
    assert text.endswith("}\n") and "\r" not in text


def test_docker_section_from_the_compose_services() -> None:
    t = DockerTemplate(("web", "worker"), "web", "pytest", ("compose.yaml",))
    text = project_template(docker=t)
    data = jsonc.loads(text)
    assert project_docker(data) == ProjectDocker(service="web", test_command="pytest")
    assert "services in the compose file: web, worker" in text
    for key in PROJECT_DOCKER_KEYS:  # every key is documented in the file
        assert f'"{key}"' in text
    assert '"compose_files": ["compose.yaml"]' in text  # found, commented out


def test_docker_section_for_a_compose_file_elsewhere() -> None:
    text = project_template(docker=DockerTemplate(test_command="python manage.py test"))
    data = jsonc.loads(text)
    assert data == {"docker": {"test_command": "python manage.py test"}}
    assert "../deploy/docker-compose.yml" in text and "another folder or repository" in text


def test_docker_problem_is_mentioned() -> None:
    text = project_template(docker=DockerTemplate(compose_files=("compose.yaml",), problem="x"))
    assert "could not be read (x)" in text
    assert jsonc.loads(text) == {"docker": {"test_command": "pytest"}}


def test_guess_test_command() -> None:
    assert guess_test_command(["manage.py"]) == "python manage.py test"
    assert guess_test_command(["manage.py", "pytest.ini"]) == "pytest"
    assert guess_test_command(["manage.py", "pyproject.toml"]) == "pytest"
    assert guess_test_command([]) == "pytest"
