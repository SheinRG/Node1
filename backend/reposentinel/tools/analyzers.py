"""Runs ruff, radon and bandit, and normalises their output into one `Issue` model.

The audited repository is untrusted. Analyzers only parse it, but all three also read
configuration from the directory they run in or scan, and `python -m` puts the working directory
on the import path. Three rules close those holes:

1. Every analyzer runs from an empty directory with `python -P`, so nothing is imported from the
   repository.
2. Repository-owned configuration files are ignored. Otherwise a `.bandit` file could silence
   rules, or crash bandit outright with an `output` key, and a ruff or radon config could exclude
   every file.
3. Inline `noqa` and `nosec` comments are still honoured, because they are a visible decision by the
   author about one line and not a blanket setting.
"""

import json
import os
import sys
from collections.abc import Callable, Iterable
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import BaseModel

from reposentinel.tools.base import ToolError, ToolErrorKind
from reposentinel.tools.process import run_process

# Rules that point at likely bugs or poor error handling. Pure formatting rules are left out, since
# they would drown the report. Security rules (S) are left out because bandit covers them.
RUFF_RULES = "E4,E7,E9,F,W6,B,BLE,PLE,PLW,ASYNC,C4,SIM"
# Newest syntax ruff understands, so that modern code is not reported as a syntax error.
RUFF_TARGET = "py314"
RADON_MIN_RANK = "C"

_SKIP_DIRS = ("node_modules", "venv", ".venv", "env", "build", "dist", "site-packages")


class Analyzer(StrEnum):
    """Available static analyzers."""

    RUFF = "ruff"
    RADON = "radon"
    BANDIT = "bandit"


class IssueSeverity(StrEnum):
    """Severity as reported by the analyzer, not a judgement about impact on the project."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Issue(BaseModel):
    """One problem, in the same shape whichever analyzer found it."""

    analyzer: Analyzer
    rule_id: str
    message: str
    file: str
    line: int
    severity: IssueSeverity
    confidence: str | None = None


class AnalyzerOutput(BaseModel):
    """Issues from one analyzer, plus files it could not process."""

    issues: list[Issue]
    warnings: list[str] = []


async def run_analyzer(
    analyzer: Analyzer, target: Path, root: Path, neutral_dir: Path, timeout_s: float
) -> AnalyzerOutput:
    """Run one analyzer on `target` and report paths relative to `root`."""
    command, ok_codes, parse = _SPECS[analyzer]
    arguments = command(target, neutral_dir)
    result = await run_process(
        [sys.executable, "-P", "-m", analyzer.value, *arguments],
        cwd=neutral_dir,
        timeout_s=timeout_s,
        label=analyzer.value,
        env=_clean_env(),
    )
    if result.returncode not in ok_codes:
        raise ToolError(
            ToolErrorKind.UPSTREAM_ERROR,
            f"{analyzer} exited with code {result.returncode}: {result.stderr[-300:]}",
        )
    try:
        return parse(json.loads(result.stdout or b"null"), root)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ToolError(
            ToolErrorKind.UPSTREAM_ERROR, f"{analyzer} produced output that could not be parsed"
        ) from exc


def _clean_env() -> dict[str, str]:
    """Drop variables that would change how the analyzers import or configure themselves."""
    blocked = {"PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME", "RADONCFG", "RUFF_CONFIG"}
    env = {key: value for key, value in os.environ.items() if key.upper() not in blocked}
    # The analyzers must decode source as UTF-8 on Windows too.
    return env | {"PYTHONUTF8": "1"}


def _ruff_arguments(target: Path, neutral_dir: Path) -> list[str]:
    return [
        "check",
        "--isolated",
        "--no-cache",
        "--no-respect-gitignore",
        "--exit-zero",
        "--output-format=json",
        f"--select={RUFF_RULES}",
        f"--target-version={RUFF_TARGET}",
        "--extend-exclude=*.ipynb",
        str(target),
    ]


def _radon_arguments(target: Path, neutral_dir: Path) -> list[str]:
    ignored = ",".join(_SKIP_DIRS)
    return ["cc", "-j", "-s", "-n", RADON_MIN_RANK, "-i", ignored, str(target)]


def _bandit_arguments(target: Path, neutral_dir: Path) -> list[str]:
    ini = neutral_dir / "bandit.ini"
    ini.write_text("[bandit]\n", encoding="utf-8")
    excluded = ",".join(f"*/{name}/*" for name in _SKIP_DIRS)
    return ["-r", "-f", "json", "-q", "--ini", str(ini), "-x", excluded, str(target)]


def parse_ruff(data: list[dict[str, Any]] | None, root: Path) -> AnalyzerOutput:
    """Normalise `ruff check --output-format json`."""
    issues = [
        Issue(
            analyzer=Analyzer.RUFF,
            rule_id=item["code"] or "invalid-syntax",
            message=item["message"],
            file=_relative(item["filename"], root),
            line=item["location"]["row"],
            severity=_ruff_severity(item["code"]),
        )
        for item in data or []
    ]
    return AnalyzerOutput(issues=issues)


def _ruff_severity(code: str | None) -> IssueSeverity:
    """Ruff has no severity levels, so map rule families onto the shared scale."""
    if code is None or code == "invalid-syntax" or code.startswith(("E9", "F82", "PLE")):
        return IssueSeverity.HIGH
    if code.startswith(("F", "B", "PLW", "ASYNC")):
        return IssueSeverity.MEDIUM
    return IssueSeverity.LOW


_RADON_SEVERITY = {
    "C": IssueSeverity.LOW,
    "D": IssueSeverity.MEDIUM,
    "E": IssueSeverity.HIGH,
    "F": IssueSeverity.HIGH,
}


def parse_radon(data: dict[str, Any] | None, root: Path) -> AnalyzerOutput:
    """Normalise `radon cc -j`. Classes are skipped, since radon also lists each method."""
    issues: list[Issue] = []
    warnings: list[str] = []
    for filename, blocks in (data or {}).items():
        path = _relative(filename, root)
        if isinstance(blocks, dict):
            warnings.append(f"radon could not parse {path}: {blocks.get('error', 'unknown error')}")
            continue
        issues += [_radon_issue(block, path) for block in blocks if block["type"] != "class"]
    return AnalyzerOutput(issues=issues, warnings=warnings)


def _radon_issue(block: dict[str, Any], path: str) -> Issue:
    name = f"{block['classname']}.{block['name']}" if block.get("classname") else block["name"]
    return Issue(
        analyzer=Analyzer.RADON,
        rule_id=f"CC-{block['rank']}",
        message=f"{block['type']} {name} has cyclomatic complexity {block['complexity']}",
        file=path,
        line=block["lineno"],
        severity=_RADON_SEVERITY[block["rank"]],
    )


def parse_bandit(data: dict[str, Any] | None, root: Path) -> AnalyzerOutput:
    """Normalise `bandit -f json`."""
    data = data or {}
    issues = [
        Issue(
            analyzer=Analyzer.BANDIT,
            rule_id=item["test_id"],
            message=item["issue_text"],
            file=_relative(item["filename"], root),
            line=item["line_number"],
            severity=_bandit_severity(item["issue_severity"]),
            confidence=item["issue_confidence"].lower(),
        )
        for item in data.get("results", [])
    ]
    warnings = [
        f"bandit could not parse {_relative(error['filename'], root)}: {error['reason']}"
        for error in data.get("errors", [])
    ]
    return AnalyzerOutput(issues=issues, warnings=warnings)


def _bandit_severity(value: str) -> IssueSeverity:
    """Bandit can report UNDEFINED, which is treated as low rather than dropped."""
    lowered = value.lower()
    return IssueSeverity(lowered) if lowered in set(IssueSeverity) else IssueSeverity.LOW


def _relative(filename: str, root: Path) -> str:
    """Make a path repository-relative with forward slashes, whatever the platform."""
    path = Path(filename)
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        # Clones are already resolved, but analyzers may spell the same path differently.
        try:
            return path.resolve().relative_to(root).as_posix()
        except ValueError:
            return path.as_posix()


def is_test_path(path: str) -> bool:
    """Whether a repository-relative path looks like test code."""
    parsed = PurePosixPath(path)
    in_test_directory = any(part in {"test", "tests", "testing"} for part in parsed.parts[:-1])
    by_name = parsed.name.startswith("test_") or parsed.name in {"conftest.py", "tests.py"}
    return in_test_directory or by_name or parsed.stem.endswith("_test")


def is_skipped_path(parts: Iterable[str]) -> bool:
    """Whether a path lies in a directory of vendored or generated code."""
    return any(part in _SKIP_DIRS for part in parts)


_Spec = tuple[
    Callable[[Path, Path], list[str]],
    set[int],
    Callable[[Any, Path], AnalyzerOutput],
]

# Bandit exits with 1 when it finds something, which is a success here.
_SPECS: dict[Analyzer, _Spec] = {
    Analyzer.RUFF: (_ruff_arguments, {0}, parse_ruff),
    Analyzer.RADON: (_radon_arguments, {0}, parse_radon),
    Analyzer.BANDIT: (_bandit_arguments, {0, 1}, parse_bandit),
}
