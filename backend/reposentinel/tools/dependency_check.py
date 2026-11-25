"""Tool: compare declared dependencies with what is published on PyPI."""

import asyncio
import os
from collections import Counter
from enum import StrEnum
from pathlib import Path
from typing import Any, ClassVar

import httpx
from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, Field

from reposentinel.tools.analyzers import is_skipped_path, is_test_path
from reposentinel.tools.base import Tool, ToolError, ToolErrorKind, ToolInput, ToolOutput
from reposentinel.tools.github_client import GitHubClient
from reposentinel.tools.manifests import (
    DeclaredDependency,
    is_dependency_manifest,
    parse_manifest,
    pinned_version,
)
from reposentinel.tools.repo_ref import RelativePath, RepoRef, RepoUrl
from reposentinel.tools.workspace import Workspace

PYPI_ROOT = "https://pypi.org/pypi"
_MAX_MANIFESTS = 10
_MAX_MANIFEST_BYTES = 512 * 1024
_MAX_LISTED = 40
_UNSUPPORTED = {"setup.py", "setup.cfg", "Pipfile", "environment.yml"}


class DependencyFlag(StrEnum):
    """A fact about a dependency. Whether it is a problem is for the agent to judge."""

    UNPINNED = "unpinned"
    OUTDATED = "outdated"
    LATEST_EXCLUDED = "latest_excluded"
    YANKED = "yanked"
    VERSION_NOT_FOUND = "version_not_found"
    NOT_FOUND = "not_found_on_pypi"
    EXTERNAL_SOURCE = "external_source"
    LOOKUP_FAILED = "lookup_failed"


class DependencyCheckInput(ToolInput):
    """Arguments for `dependency_check`."""

    repo_url: RepoUrl
    manifest_paths: list[RelativePath] | None = Field(
        default=None,
        description="Specific requirements*.txt or pyproject.toml files to check. By default all "
        "manifests in the repository are discovered.",
    )


class DependencyStatus(BaseModel):
    """A declared dependency next to the state of PyPI."""

    name: str
    specifier: str
    manifest: str
    group: str
    pinned_version: str | None
    latest_version: str | None
    flags: list[DependencyFlag]
    note: str | None = None


class DependencyCheckOutput(ToolOutput):
    """Result of checking every declared dependency."""

    repo: str
    manifests: list[str]
    unsupported_manifests: list[str]
    dependencies: list[DependencyStatus]
    packages_checked: int
    packages_skipped: int
    warnings: list[str]


class PackageInfo(BaseModel):
    """The parts of a PyPI response that matter here. Versions map to whether they are yanked."""

    latest: str | None
    yanked_by_version: dict[str, bool]
    yanked_reasons: dict[str, str] = {}


class LookupFailure(BaseModel):
    """A package PyPI could not answer for, and why."""

    flag: DependencyFlag
    reason: str


class PyPIClient:
    """Looks up packages on PyPI with bounded concurrency."""

    def __init__(self, http: httpx.AsyncClient, concurrency: int) -> None:
        self._http = http
        self._semaphore = asyncio.Semaphore(concurrency)

    async def lookup(self, name: str) -> PackageInfo | LookupFailure:
        """Fetch one package. Failures are values, so one bad package cannot sink the others."""
        try:
            async with self._semaphore:
                response = await self._http.get(f"{PYPI_ROOT}/{name}/json", follow_redirects=True)
            if response.status_code == 404:
                return LookupFailure(flag=DependencyFlag.NOT_FOUND, reason="no such package")
            response.raise_for_status()
            return _parse_package(response.json())
        except httpx.TimeoutException:
            return LookupFailure(flag=DependencyFlag.LOOKUP_FAILED, reason="PyPI timed out")
        except httpx.HTTPError as exc:
            return LookupFailure(flag=DependencyFlag.LOOKUP_FAILED, reason=str(exc)[:200])
        except (ValueError, KeyError, TypeError, AttributeError):
            return LookupFailure(flag=DependencyFlag.LOOKUP_FAILED, reason="unexpected response")


class DependencyCheckTool(Tool[DependencyCheckInput, DependencyCheckOutput]):
    """Finds manifests, parses them, and compares each dependency with PyPI."""

    name: ClassVar[str] = "dependency_check"
    description: ClassVar[str] = (
        "Find requirements*.txt and pyproject.toml files in a public repository and compare every "
        "declared dependency with PyPI. Reports pinned versions that are outdated or yanked, "
        "dependencies without any version constraint, constraints that exclude the latest "
        "release, and packages that do not exist on PyPI. Does not need a clone, but reuses one "
        "if static_analysis already made it."
    )
    input_model = DependencyCheckInput
    output_model = DependencyCheckOutput

    def __init__(
        self,
        github: GitHubClient,
        workspace: Workspace,
        pypi: PyPIClient,
        *,
        max_packages: int,
        timeout_s: float,
    ) -> None:
        self._github = github
        self._workspace = workspace
        self._pypi = pypi
        self._max_packages = max_packages
        self.timeout_s = timeout_s

    async def run(self, args: DependencyCheckInput) -> DependencyCheckOutput:
        """Load manifests, then look up each distinct package once."""
        repo = RepoRef.parse(args.repo_url)
        source = self._source(repo)
        available = await source.list_paths()
        wanted, warnings = _choose_manifests(available, args.manifest_paths)
        manifests = [parse_manifest(path, await source.read(path)) for path in wanted]
        declared = [dep for manifest in manifests for dep in manifest.dependencies]
        warnings += [text for manifest in manifests for text in manifest.warnings]

        names = list(dict.fromkeys(d.name for d in declared if d.external_source is None))
        checked, skipped = names[: self._max_packages], names[self._max_packages :]
        lookups = await self._lookup_all(checked)
        if skipped:
            warnings.append(f"{len(skipped)} packages were not checked because of the lookup limit")

        not_checked = set(skipped)
        return DependencyCheckOutput(
            repo=repo.slug,
            manifests=[manifest.path for manifest in manifests],
            unsupported_manifests=sorted(p for p in available if p in _UNSUPPORTED),
            dependencies=[
                assess(dep, lookups.get(dep.name))
                for dep in declared
                if dep.name not in not_checked
            ],
            packages_checked=len(checked),
            packages_skipped=len(skipped),
            warnings=warnings,
        )

    def _source(self, repo: RepoRef) -> "_ManifestSource":
        clone = self._workspace.cached(repo)
        return _CloneSource(clone) if clone else _GitHubSource(self._github, repo)

    async def _lookup_all(self, names: list[str]) -> dict[str, PackageInfo | LookupFailure]:
        results = await asyncio.gather(*(self._pypi.lookup(name) for name in names))
        failures = [r for r in results if _is_failed_lookup(r)]
        if names and len(failures) == len(names):
            assert isinstance(failures[0], LookupFailure)
            raise ToolError(
                ToolErrorKind.UPSTREAM_ERROR,
                f"No PyPI lookup succeeded ({len(names)} tried). First error: {failures[0].reason}",
            )
        return dict(zip(names, results, strict=True))

    def summarize(self, output: DependencyCheckOutput) -> str:
        """Counts by flag, then the flagged dependencies."""
        if not output.manifests:
            lines = [f"{output.repo}: no requirements*.txt or pyproject.toml found"]
        else:
            lines = [
                f"{output.repo}: {len(output.dependencies)} declared dependencies in "
                + ", ".join(output.manifests),
                f"Packages looked up on PyPI: {output.packages_checked}, "
                f"skipped: {output.packages_skipped}",
            ]
        if output.unsupported_manifests:
            lines.append(
                "Present but not parsed by this tool: " + ", ".join(output.unsupported_manifests)
            )
        counts = Counter(flag for dep in output.dependencies for flag in dep.flags)
        if output.dependencies:
            # Zeroes are listed too. Left out, "nothing is yanked" reads like "not checked".
            lines.append(
                "Counts: " + ", ".join(f"{flag} {counts[flag]}" for flag in DependencyFlag)
            )
        flagged = sorted((d for d in output.dependencies if d.flags), key=_attention_order)
        lines += [_describe(dep) for dep in flagged[:_MAX_LISTED]]
        if output.dependencies and not flagged:
            lines.append("No dependency was flagged.")
        lines += [f"Warning: {text}" for text in output.warnings[:5]]
        return "\n".join(lines)


def assess(dep: DeclaredDependency, info: PackageInfo | LookupFailure | None) -> DependencyStatus:
    """Compare one declaration with PyPI and record every flag that applies."""
    pinned = pinned_version(dep.specifier)
    flags: list[DependencyFlag] = []
    latest = note = None
    if dep.external_source:
        flags.append(DependencyFlag.EXTERNAL_SOURCE)
        note = f"installed from {dep.external_source}, not checked against PyPI"
    elif not dep.specifier:
        flags.append(DependencyFlag.UNPINNED)

    if isinstance(info, LookupFailure):
        flags.append(info.flag)
        note = info.reason
    elif isinstance(info, PackageInfo):
        latest = info.latest
        if pinned is not None:
            pin_flags, note = _check_pin(pinned, info)
            flags += pin_flags
        elif latest and dep.specifier and not _allows(dep.specifier, latest):
            flags.append(DependencyFlag.LATEST_EXCLUDED)
    return DependencyStatus(
        name=dep.name,
        specifier=dep.specifier,
        manifest=dep.manifest,
        group=dep.group,
        pinned_version=pinned,
        latest_version=latest,
        flags=flags,
        note=note,
    )


def _allows(specifier: str, version: str) -> bool:
    return SpecifierSet(specifier).contains(version, prereleases=True)


def _check_pin(pinned: str, info: PackageInfo) -> tuple[list[DependencyFlag], str | None]:
    flags: list[DependencyFlag] = []
    note = None
    version = _version(pinned)
    published = {_version(text): text for text in info.yanked_by_version}
    match = published.get(version) if version else None
    if match is None:
        flags.append(DependencyFlag.VERSION_NOT_FOUND)
    elif info.yanked_by_version[match]:
        flags.append(DependencyFlag.YANKED)
        note = info.yanked_reasons.get(match)
    latest = _version(info.latest) if info.latest else None
    if version and latest and version < latest:
        flags.append(DependencyFlag.OUTDATED)
    return flags, note


def _parse_package(data: dict[str, Any]) -> PackageInfo:
    """Read the release list.

    A version counts as yanked when all of its files are, which is how pip treats it. Latest means
    the newest version that is not yanked and not a pre-release, if there is one.
    """
    yanked: dict[str, bool] = {}
    reasons: dict[str, str] = {}
    for version, files in data["releases"].items():
        if not files:
            continue
        yanked[version] = all(file.get("yanked", False) for file in files)
        reason = next((file["yanked_reason"] for file in files if file.get("yanked_reason")), None)
        if yanked[version] and reason:
            reasons[version] = reason[:200]
    usable = [v for text, is_yanked in yanked.items() if not is_yanked and (v := _version(text))]
    stable = [version for version in usable if not version.is_prerelease]
    candidates = stable or usable
    latest = str(max(candidates)) if candidates else data["info"].get("version")
    return PackageInfo(latest=latest, yanked_by_version=yanked, yanked_reasons=reasons)


def _version(text: str) -> Version | None:
    try:
        return Version(text)
    except InvalidVersion:
        return None


def _is_failed_lookup(result: PackageInfo | LookupFailure) -> bool:
    """A missing package is a real answer. Only a lookup that could not complete is a failure."""
    return isinstance(result, LookupFailure) and result.flag is DependencyFlag.LOOKUP_FAILED


def _choose_manifests(
    available: list[str], requested: list[str] | None
) -> tuple[list[str], list[str]]:
    if requested:
        unsupported = [path for path in requested if not is_dependency_manifest(path)]
        if unsupported:
            raise ToolError(
                ToolErrorKind.INVALID_INPUT,
                f"Not a supported manifest: {', '.join(unsupported)}. Supported files are "
                "requirements*.txt and pyproject.toml",
            )
        missing = [path for path in requested if path not in available]
        if missing:
            raise ToolError(
                ToolErrorKind.NOT_FOUND,
                f"Manifest not found in the repository: {', '.join(missing)}",
                available=[path for path in available if is_dependency_manifest(path)][:20],
            )
        return requested, []
    found = [path for path in available if is_dependency_manifest(path) and _is_project_file(path)]
    found.sort(key=lambda path: (path.count("/"), path))
    extra = len(found) - _MAX_MANIFESTS
    warnings = [f"{extra} more manifests were not checked"] if extra > 0 else []
    return found[:_MAX_MANIFESTS], warnings


def _is_project_file(path: str) -> bool:
    """Leave out vendored manifests and those under a test directory, which are often fixtures."""
    return not is_skipped_path(path.split("/")[:-1]) and not is_test_path(path)


class _ManifestSource:
    """Where manifests are read from."""

    async def list_paths(self) -> list[str]:
        raise NotImplementedError

    async def read(self, path: str) -> str:
        raise NotImplementedError


class _GitHubSource(_ManifestSource):
    """Reads over HTTP, so that a dependency check alone does not need a clone."""

    def __init__(self, github: GitHubClient, repo: RepoRef) -> None:
        self._github = github
        self._repo = repo

    async def list_paths(self) -> list[str]:
        tree = await self._github.get_tree(self._repo)
        return [entry.path for entry in tree.entries]

    async def read(self, path: str) -> str:
        raw = await self._github.read_raw(self._repo, path, _MAX_MANIFEST_BYTES)
        return raw.decode("utf-8", errors="replace")


class _CloneSource(_ManifestSource):
    """Reads from a clone, which costs no GitHub API calls."""

    def __init__(self, root: Path) -> None:
        self._root = root

    async def list_paths(self) -> list[str]:
        return await asyncio.to_thread(self._walk)

    async def read(self, path: str) -> str:
        return await asyncio.to_thread(self._read, path)

    def _walk(self) -> list[str]:
        paths: list[str] = []
        for directory, names, files in os.walk(self._root):
            names[:] = [name for name in names if name != ".git"]
            base = Path(directory).relative_to(self._root)
            paths += [(base / name).as_posix() for name in files]
        return paths

    def _read(self, path: str) -> str:
        raw = (self._root / path).read_bytes()
        if len(raw) > _MAX_MANIFEST_BYTES:
            raise ToolError(ToolErrorKind.TOO_LARGE, f"Manifest {path!r} is too large to parse")
        return raw.decode("utf-8", errors="replace")


_ATTENTION = [
    DependencyFlag.YANKED,
    DependencyFlag.NOT_FOUND,
    DependencyFlag.VERSION_NOT_FOUND,
    DependencyFlag.OUTDATED,
    DependencyFlag.LATEST_EXCLUDED,
    DependencyFlag.EXTERNAL_SOURCE,
    DependencyFlag.UNPINNED,
    DependencyFlag.LOOKUP_FAILED,
]


def _attention_order(dep: DependencyStatus) -> int:
    return min(_ATTENTION.index(flag) for flag in dep.flags)


def _describe(dep: DependencyStatus) -> str:
    note = f" ({dep.note})" if dep.note else ""
    return (
        f"{dep.name} {dep.specifier or '(no constraint)'} [{', '.join(dep.flags)}] "
        f"latest {dep.latest_version or 'unknown'}, {dep.manifest} {dep.group}{note}"
    )
