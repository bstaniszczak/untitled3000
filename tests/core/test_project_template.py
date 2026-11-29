"""core/project_template: the commented project.json the editor creates."""

from __future__ import annotations

from untitled3000.core import jsonc
from untitled3000.core.docker import PROJECT_DOCKER_KEYS, ProjectDocker, project_docker
from untitled3000.core.project_template import (
    DockerTemplate,
    add_docker_section,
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


def test_add_docker_section_to_the_template_without_one() -> None:
    """A project.json made by Open Project Settings: the section takes the place of its
    commented-out "docker" line - the same file as a new one with the section."""
    t = DockerTemplate(("web", "worker"), "web", "pytest", ("compose.yaml",))
    out, at = add_docker_section(project_template(), t)
    assert out == project_template(docker=t)
    assert out[at:].startswith('"docker": {')


def test_add_docker_section_keeps_the_users_file() -> None:
    text = (
        '// shop\r\n{\r\n\t"name": "shop", // the title\r\n'
        '\t"exclude": ["dist"] /* built */\r\n}\r\n'
    )
    t = DockerTemplate(("web",), "web", "python manage.py test", ())
    out, at = add_docker_section(text, t)
    assert out.startswith('// shop\r\n{\r\n\t"name": "shop", // the title\r\n')
    assert '"exclude": ["dist"], /* built */' in out
    assert "\n" not in out.replace("\r\n", "")  # CRLF kept
    assert '\r\n\t"docker": {\r\n\t\t// services in the compose file: web\r\n' in out
    assert out[at:].startswith('"docker": {')
    data = jsonc.loads(out)
    assert data["name"] == "shop" and data["exclude"] == ["dist"]
    expected = ProjectDocker(service="web", test_command="python manage.py test")
    assert project_docker(data) == expected
    for key in PROJECT_DOCKER_KEYS:  # every key explained, as in a new file
        assert f'"{key}"' in out
