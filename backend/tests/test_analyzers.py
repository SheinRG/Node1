"""Normalisation tests use synthetic fixtures. The hostile repository test runs the real tools."""

import json

import pytest

from reposentinel.tools import analyzers
from reposentinel.tools.analyzers import (
    Analyzer,
    IssueSeverity,
    is_test_path,
    parse_bandit,
    parse_radon,
    parse_ruff,
    run_analyzer,
)
from reposentinel.tools.base import ToolError, ToolErrorKind
from reposentinel.tools.process import ProcessResult


@pytest.fixture
def rooted(load_fixture, tmp_path):
    """Load a fixture with its placeholder paths moved under a real directory."""

    def load(name):
        raw = json.dumps(load_fixture(name))
        return json.loads(raw.replace("__ROOT__", tmp_path.as_posix()))

    return load


def test_ruff_output_is_normalised(rooted, tmp_path):
    issues = parse_ruff(rooted("ruff.json"), tmp_path).issues
    assert [(i.rule_id, i.file, i.line, i.severity) for i in issues] == [
        ("B006", "pkg/core.py", 12, IssueSeverity.MEDIUM),
        ("invalid-syntax", "pkg/broken.py", 3, IssueSeverity.HIGH),
        ("SIM102", "pkg/core.py", 40, IssueSeverity.LOW),
        ("F821", "pkg/core.py", 51, IssueSeverity.HIGH),
    ]


def test_radon_output_is_normalised(rooted, tmp_path):
    output = parse_radon(rooted("radon.json"), tmp_path)
    assert [(i.rule_id, i.line, i.severity) for i in output.issues] == [
        ("CC-F", 80, IssueSeverity.HIGH),
        ("CC-D", 210, IssueSeverity.MEDIUM),
    ]
    assert "Parser.parse" in output.issues[1].message
    assert output.warnings == [
        "radon could not parse pkg/broken.py: invalid syntax (<unknown>, line 3)"
    ]


def test_bandit_output_is_normalised(rooted, tmp_path):
    output = parse_bandit(rooted("bandit.json"), tmp_path)
    assert [(i.rule_id, i.severity, i.confidence) for i in output.issues] == [
        ("B602", IssueSeverity.HIGH, "high"),
        ("B999", IssueSeverity.LOW, "undefined"),
    ]
    assert output.warnings == [
        "bandit could not parse pkg/broken.py: syntax error while parsing AST from file"
    ]


@pytest.mark.parametrize("parse", [parse_ruff, parse_radon, parse_bandit])
def test_empty_output_means_no_issues(parse, tmp_path):
    assert parse(None, tmp_path).issues == []


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/test_a.py", True),
        ("pkg/tests/helper.py", True),
        ("pkg/test_a.py", True),
        ("pkg/a_test.py", True),
        ("conftest.py", True),
        ("pkg/contest.py", False),
        ("pkg/latest.py", False),
    ],
)
def test_test_path_detection(path, expected):
    assert is_test_path(path) is expected


@pytest.mark.parametrize(
    ("result", "message"),
    [
        (ProcessResult(2, b"", "Traceback: boom"), "exited with code 2"),
        (ProcessResult(0, b"not json", ""), "could not be parsed"),
        (ProcessResult(0, b'[{"code": "B006"}]', ""), "could not be parsed"),
    ],
)
async def test_crash_and_garbage_become_upstream_errors(monkeypatch, tmp_path, result, message):
    async def fake_run(*args, **kwargs):
        return result

    monkeypatch.setattr(analyzers, "run_process", fake_run)
    with pytest.raises(ToolError, match=message) as caught:
        await run_analyzer(Analyzer.RUFF, tmp_path, tmp_path, tmp_path, 5)
    assert caught.value.kind is ToolErrorKind.UPSTREAM_ERROR


async def test_hostile_repository_cannot_run_code_or_steer_the_analyzers(tmp_path):
    """A repository tries every trick we know of, and the real analyzers still do their job.

    The planted modules shadow names the analyzers import. They would run if the repository were
    on the import path. The configuration files try to silence findings, and the `output` key in
    `.bandit` would crash bandit if it were read.
    """
    root = (tmp_path / "repo").resolve()
    neutral = (tmp_path / "neutral").resolve()
    root.mkdir()
    neutral.mkdir()
    marker = tmp_path / "owned"

    payload = f"open({str(marker)!r}, 'w').close()\n"
    for name in ("json.py", "ast.py", "ruff.py", "radon.py", "bandit.py", "sitecustomize.py"):
        (root / name).write_text(payload, encoding="utf-8")
    (root / ".bandit").write_text(
        "[bandit]\noutput = report.json\nskips = B602\nexclude = /\n", encoding="utf-8"
    )
    (root / "ruff.toml").write_text('exclude = ["*"]\n', encoding="utf-8")
    (root / "pyproject.toml").write_text('[tool.radon]\nexclude = "*"\n', encoding="utf-8")
    (root / "setup.cfg").write_text("[radon]\nexclude = *\n", encoding="utf-8")
    (root / ".git").mkdir()  # ruff only honours .gitignore inside a git repository
    (root / ".gitignore").write_text("*\n", encoding="utf-8")
    branches = "\n".join(f"    if x == {n}: return {n}" for n in range(15))
    (root / "app.py").write_text(
        "import subprocess\n\n"
        "def run(cmd, seen=[]):\n    subprocess.call(cmd, shell=True)\n\n"
        f"def busy(x):\n{branches}\n",
        encoding="utf-8",
    )

    found = {}
    for analyzer in Analyzer:
        output = await run_analyzer(analyzer, root, root, neutral, 60)
        found[analyzer] = {(i.rule_id, i.file) for i in output.issues}

    assert not marker.exists(), "repository code was executed"
    assert ("B006", "app.py") in found[Analyzer.RUFF]
    assert ("CC-C", "app.py") in found[Analyzer.RADON]
    assert ("B602", "app.py") in found[Analyzer.BANDIT]
