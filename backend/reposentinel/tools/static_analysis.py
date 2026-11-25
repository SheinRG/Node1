"""Tool: clone a repository and run read-only static analyzers on it."""

import asyncio
import os
from collections import Counter
from itertools import zip_longest
from pathlib import Path, PurePosixPath
from typing import ClassVar

from pydantic import BaseModel, Field

from reposentinel.tools.analyzers import (
    Analyzer,
    AnalyzerOutput,
    Issue,
    IssueSeverity,
    is_skipped_path,
    is_test_path,
    run_analyzer,
)
from reposentinel.tools.base import Tool, ToolError, ToolErrorKind, ToolInput, ToolOutput
from reposentinel.tools.github_client import GitHubClient
from reposentinel.tools.repo_ref import RelativePath, RepoRef, RepoUrl
from reposentinel.tools.workspace import Workspace

_SEVERITY_ORDER = {IssueSeverity.HIGH: 0, IssueSeverity.MEDIUM: 1, IssueSeverity.LOW: 2}
_TOP_ISSUES = 20
_MAX_PER_RULE = 3
_MAX_RULES = 15
_MAX_WARNINGS = 5


class StaticAnalysisInput(ToolInput):
    """Arguments for `static_analysis`."""

    repo_url: RepoUrl
    analyzers: list[Analyzer] = Field(
        default_factory=lambda: list(Analyzer),
        min_length=1,
        description="Which analyzers to run. ruff finds likely bugs, radon finds overly complex "
        "functions, bandit finds security issues. Defaults to all three.",
    )
    path: RelativePath | None = Field(
        default=None,
        description="Only analyze this repository-relative directory. Needed when the repository "
        "is too large to analyze whole.",
    )
    include_tests: bool = Field(
        default=False,
        description="Include issues found in test code. Off by default because test code "
        "legitimately uses assert and similar patterns that analyzers flag.",
    )


class AnalyzerRun(BaseModel):
    """What happened to one analyzer, so a partial result is never mistaken for a complete one."""

    analyzer: Analyzer
    ok: bool
    issue_count: int = 0
    error_kind: ToolErrorKind | None = None
    error: str | None = None


class StaticAnalysisOutput(ToolOutput):
    """Normalised issues from every analyzer that succeeded."""

    repo: str
    path: str
    python_file_count: int
    runs: list[AnalyzerRun]
    issues: list[Issue]
    test_issues_excluded: int
    warnings: list[str]


class StaticAnalysisTool(Tool[StaticAnalysisInput, StaticAnalysisOutput]):
    """Runs ruff, radon and bandit on a shallow clone. Repository code is never executed."""

    name: ClassVar[str] = "static_analysis"
    description: ClassVar[str] = (
        "Clone a public Python repository and run static analyzers on its source without "
        "executing it. Returns issues with analyzer, rule, file, line and severity. Fails with "
        "'too_large' when the repository is over the size limit, in which case 'path' can narrow "
        "the analysis to one directory. If one analyzer fails, results from the others are still "
        "returned. The clone is reused by later calls for the same repository."
    )
    input_model = StaticAnalysisInput
    output_model = StaticAnalysisOutput

    def __init__(
        self,
        github: GitHubClient,
        workspace: Workspace,
        *,
        max_repo_size_mb: int,
        analyzer_timeout_s: float,
        clone_timeout_s: float,
    ) -> None:
        self._github = github
        self._workspace = workspace
        self._max_kb = max_repo_size_mb * 1024
        self._analyzer_timeout_s = analyzer_timeout_s
        # The analyzers run side by side, so the whole call needs one clone (up to three git
        # commands when sparse) plus one analyzer timeout, with some room for bookkeeping.
        self.timeout_s = clone_timeout_s + analyzer_timeout_s + 15

    async def run(self, args: StaticAnalysisInput) -> StaticAnalysisOutput:
        """Check the size, clone, then run the requested analyzers concurrently."""
        repo = RepoRef.parse(args.repo_url)
        scope = args.path or ""
        warnings = await self._check_size(repo, scope)
        root = await self._workspace.checkout(repo, scope)
        target = await self._resolve_scope(root, scope)
        python_files, python_kb = await asyncio.to_thread(_measure_python, target)
        if python_kb > self._max_kb:
            raise self._too_large(f"{scope or repo.slug} contains {python_kb // 1024} MB of Python")

        analyzers = list(dict.fromkeys(args.analyzers))
        if python_files == 0:
            runs: list[AnalyzerRun] = []
            issues: list[Issue] = []
        else:
            runs, issues, analyzer_warnings = await self._run_all(analyzers, target, root)
            warnings += analyzer_warnings

        kept = issues if args.include_tests else [i for i in issues if not is_test_path(i.file)]
        return StaticAnalysisOutput(
            repo=repo.slug,
            path=scope or ".",
            python_file_count=python_files,
            runs=runs,
            issues=sorted(kept, key=_issue_order),
            test_issues_excluded=len(issues) - len(kept),
            warnings=warnings,
        )

    async def _check_size(self, repo: RepoRef, scope: str) -> list[str]:
        """Refuse an oversized repository before spending time on a clone.

        A rate-limited GitHub API should not block analysis, because cloning does not use it. In
        that case the check is skipped, and the clone timeout still bounds the cost.
        """
        if scope or self._workspace.cached(repo):
            return []
        try:
            metadata = await self._github.get_metadata(repo)
        except ToolError as exc:
            if exc.kind is not ToolErrorKind.RATE_LIMITED:
                raise
            return ["Repository size was not checked because GitHub is rate limiting requests"]
        if metadata.size_kb > self._max_kb:
            raise self._too_large(f"{repo.slug} is {metadata.size_kb // 1024} MB")
        return []

    async def _resolve_scope(self, root: Path, scope: str) -> Path:
        """Turn the validated scope into a real directory inside the clone."""
        target = await asyncio.to_thread((root / scope).resolve)
        if not target.is_relative_to(root):
            raise ToolError(
                ToolErrorKind.INVALID_INPUT, f"Path {scope!r} is outside the repository"
            )
        if not await asyncio.to_thread(target.exists):
            raise ToolError(
                ToolErrorKind.NOT_FOUND,
                f"Path {scope!r} does not exist in the repository",
                top_level_directories=(await self._workspace.list_directories(root))[:40],
            )
        return target

    def _too_large(self, reason: str) -> ToolError:
        return ToolError(
            ToolErrorKind.TOO_LARGE,
            f"{reason}, which is over the {self._max_kb // 1024} MB limit",
            hint="Pass 'path' to analyze one directory",
        )

    async def _run_all(
        self, analyzers: list[Analyzer], target: Path, root: Path
    ) -> tuple[list[AnalyzerRun], list[Issue], list[str]]:
        results = await asyncio.gather(
            *(
                run_analyzer(
                    analyzer, target, root, self._workspace.neutral_dir, self._analyzer_timeout_s
                )
                for analyzer in analyzers
            ),
            return_exceptions=True,
        )
        runs: list[AnalyzerRun] = []
        issues: list[Issue] = []
        warnings: list[str] = []
        for analyzer, result in zip(analyzers, results, strict=True):
            if isinstance(result, AnalyzerOutput):
                runs.append(AnalyzerRun(analyzer=analyzer, ok=True, issue_count=len(result.issues)))
                issues += result.issues
                warnings += result.warnings
            elif isinstance(result, ToolError):
                runs.append(
                    AnalyzerRun(
                        analyzer=analyzer, ok=False, error_kind=result.kind, error=result.message
                    )
                )
            else:
                raise result
        _raise_if_all_failed(runs)
        return runs, issues, warnings

    def summarize(self, output: StaticAnalysisOutput) -> str:
        """Counts first, then a varied sample of the most severe issues."""
        header = f"{output.repo} path {output.path}: {output.python_file_count} Python files"
        if output.python_file_count == 0:
            return "\n".join([f"{header}. No analyzers were run.", *output.warnings])
        lines = [header, *(_describe_run(run) for run in output.runs)]
        severities = Counter(issue.severity for issue in output.issues)
        lines.append(
            f"Issues kept: {len(output.issues)} "
            f"(high {severities[IssueSeverity.HIGH]}, medium {severities[IssueSeverity.MEDIUM]}, "
            f"low {severities[IssueSeverity.LOW]}). "
            f"Issues in test code left out: {output.test_issues_excluded}"
        )
        rules = Counter(f"{issue.analyzer}:{issue.rule_id}" for issue in output.issues)
        if rules:
            top = ", ".join(f"{rule} x{count}" for rule, count in rules.most_common(_MAX_RULES))
            lines.append(f"Most frequent rules: {top}")
        sample = select_representative(output.issues)
        if sample:
            lines.append(f"Top issues ({len(sample)} of {len(output.issues)}):")
            lines += [_describe_issue(issue) for issue in sample]
        lines += [f"Warning: {text}" for text in output.warnings[:_MAX_WARNINGS]]
        return "\n".join(lines)


def _raise_if_all_failed(runs: list[AnalyzerRun]) -> None:
    """Partial success is a result. Total failure is an error the agent should react to."""
    if any(run.ok for run in runs):
        return
    kinds = {run.error_kind for run in runs}
    kind = ToolErrorKind.TIMEOUT if kinds == {ToolErrorKind.TIMEOUT} else None
    raise ToolError(
        kind or ToolErrorKind.UPSTREAM_ERROR,
        "Every analyzer failed: " + "; ".join(run.error or "" for run in runs),
    )


def select_representative(issues: list[Issue]) -> list[Issue]:
    """Pick a short list that is severe but also varied, because this is all the LLM sees.

    Analyzers take turns contributing their most severe remaining issue, and each rule is capped.
    Sorting by severity alone let dozens of medium lint findings push every low-severity security
    finding out of the summary.
    """
    per_rule: Counter[tuple[str, str]] = Counter()
    queues: dict[Analyzer, list[Issue]] = {}
    for issue in sorted(issues, key=_issue_order):
        key = (issue.analyzer, issue.rule_id)
        if per_rule[key] < _MAX_PER_RULE:
            per_rule[key] += 1
            queues.setdefault(issue.analyzer, []).append(issue)
    rounds = zip_longest(*queues.values())
    interleaved = [issue for turn in rounds for issue in turn if issue is not None]
    return sorted(interleaved[:_TOP_ISSUES], key=_issue_order)


def _issue_order(issue: Issue) -> tuple[int, str, str, int]:
    return (_SEVERITY_ORDER[issue.severity], issue.analyzer, issue.file, issue.line)


def _describe_run(run: AnalyzerRun) -> str:
    if run.ok:
        return f"{run.analyzer}: ok, {run.issue_count} issues"
    return f"{run.analyzer}: FAILED ({run.error_kind}) {run.error}"


def _describe_issue(issue: Issue) -> str:
    confidence = f", confidence {issue.confidence}" if issue.confidence else ""
    return (
        f"[{issue.severity}{confidence}] {issue.analyzer}:{issue.rule_id} "
        f"{issue.file}:{issue.line} {issue.message[:160]}"
    )


def _measure_python(target: Path) -> tuple[int, int]:
    """Count Python files and their total size in KB, skipping vendored directories."""
    if target.is_file():
        return (1, target.stat().st_size // 1024) if target.suffix == ".py" else (0, 0)
    count = size = 0
    for directory, names, files in os.walk(target):
        names[:] = [name for name in names if name != ".git"]
        if is_skipped_path(PurePosixPath(Path(directory).relative_to(target).as_posix()).parts):
            names[:] = []
            continue
        for name in files:
            if name.endswith(".py"):
                count += 1
                size += os.path.getsize(os.path.join(directory, name))
    return count, size // 1024
