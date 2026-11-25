import pytest

from reposentinel.tools.manifests import (
    is_dependency_manifest,
    parse_manifest,
    pinned_version,
    poetry_to_pep440,
)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("requirements.txt", True),
        ("requirements-dev.txt", True),
        ("dev-requirements.txt", True),
        ("docs/requirements.txt", True),
        ("requirements/base.txt", True),
        ("backend/pyproject.toml", True),
        ("notes.txt", False),
        ("setup.py", False),
        ("requirements.md", False),
    ],
)
def test_manifest_detection(path, expected):
    assert is_dependency_manifest(path) is expected


def test_requirements_file():
    text = """
# a comment
Django==4.2.1  # pinned
requests[socks]>=2.0,<3 ; python_version >= "3.8"
flask
attrs==23.1.0 \\
    --hash=sha256:abc \\
    --hash=sha256:def
-r base.txt
-e .
git+https://github.com/a/b.git#egg=b
private @ https://example.com/private.whl
???
"""
    parsed = parse_manifest("requirements.txt", text)
    assert {d.name: d.specifier for d in parsed.dependencies} == {
        "django": "==4.2.1",
        "requests": "<3,>=2.0",
        "flask": "",
        "attrs": "==23.1.0",
        "private": "",
    }
    sources = {d.name: d.external_source for d in parsed.dependencies}
    assert sources["private"] == "url"
    assert len(parsed.warnings) == 3  # -e, git+https and ???


def test_pyproject_with_standard_tables():
    text = """
[project]
dependencies = ["httpx>=0.27", "Typing_Extensions"]
[project.optional-dependencies]
cli = ["rich==13.0.0"]
[dependency-groups]
dev = ["pytest", {include-group = "lint"}]
lint = ["ruff==0.5.0"]
"""
    parsed = parse_manifest("pyproject.toml", text)
    assert [(d.name, d.group) for d in parsed.dependencies] == [
        ("httpx", "main"),
        ("typing-extensions", "main"),
        ("rich", "extra:cli"),
        ("pytest", "group:dev"),
        ("ruff", "group:lint"),
    ]


def test_pyproject_with_poetry_tables():
    text = """
[tool.poetry.dependencies]
python = "^3.11"
httpx = "^0.27"
rich = {version = "13.0.0", optional = true}
local = {path = "../local"}
odd = [{version = "1.0", python = "<3.12"}]
[tool.poetry.group.dev.dependencies]
pytest = "*"
"""
    parsed = parse_manifest("pyproject.toml", text)
    by_name = {d.name: d for d in parsed.dependencies}
    assert by_name["httpx"].specifier == "<0.28,>=0.27"
    assert by_name["rich"].specifier == "==13.0.0"
    assert by_name["local"].external_source == "path"
    assert by_name["pytest"].group == "group:dev"
    assert "python" not in by_name
    assert len(parsed.warnings) == 1


@pytest.mark.parametrize(
    "text", ["not [valid toml", "project = 3", "[project]\ndependencies = 'x'"]
)
def test_malformed_pyproject_does_not_raise(text):
    assert parse_manifest("pyproject.toml", text).dependencies == []


@pytest.mark.parametrize(
    ("constraint", "expected"),
    [
        ("^1.2.3", "<2,>=1.2.3"),
        ("^0.2.3", "<0.3,>=0.2.3"),
        ("^0.0.3", "<0.0.4,>=0.0.3"),
        ("^0.0", "<0.1,>=0.0"),
        ("~1.2.3", "<1.3,>=1.2.3"),
        ("~1", "<2,>=1"),
        ("1.2.3", "==1.2.3"),
        (">=1,<2", "<2,>=1"),
        ("*", ""),
    ],
)
def test_poetry_constraints(constraint, expected):
    assert poetry_to_pep440(constraint) == expected


@pytest.mark.parametrize(
    ("specifier", "expected"),
    [("==1.2", "1.2"), ("===1.2", "1.2"), ("==1.*", None), (">=1.2", None), ("", None)],
)
def test_pinned_version(specifier, expected):
    assert pinned_version(specifier) == expected
