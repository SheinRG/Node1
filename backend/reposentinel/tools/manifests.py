"""Parsing of dependency manifests. Pure functions with no I/O, so they are easy to test."""

import re
import tomllib
from pathlib import PurePosixPath
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel

_REQUIREMENTS_NAME = re.compile(r"(?:.*[-_.])?requirements(?:[-_.].*)?\.txt")
_COMMENT = re.compile(r"(^|\s)#.*$")
_INLINE_OPTION = re.compile(r"\s--?[a-zA-Z][\w-]*(?:[= ]\S+)?")


class DeclaredDependency(BaseModel):
    """One dependency as written in a manifest."""

    name: str
    specifier: str
    manifest: str
    group: str
    external_source: str | None = None


class ParsedManifest(BaseModel):
    """Dependencies found in one file, plus anything that could not be understood."""

    path: str
    dependencies: list[DeclaredDependency]
    warnings: list[str] = []


def is_dependency_manifest(path: str) -> bool:
    """Whether a repository path is a manifest this module can parse."""
    parsed = PurePosixPath(path)
    name = parsed.name.lower()
    if name == "pyproject.toml" or _REQUIREMENTS_NAME.fullmatch(name):
        return True
    return name.endswith(".txt") and parsed.parent.name.lower() == "requirements"


def parse_manifest(path: str, text: str) -> ParsedManifest:
    """Parse a manifest, choosing the format from the file name."""
    if PurePosixPath(path).name.lower() == "pyproject.toml":
        return _parse_pyproject(path, text)
    return _parse_requirements(path, text)


def pinned_version(specifier: str) -> str | None:
    """Return the exact version a specifier pins to, or None if it allows a range."""
    for spec in SpecifierSet(specifier):
        if spec.operator in {"==", "==="} and not spec.version.endswith(".*"):
            return spec.version
    return None


def _parse_requirements(path: str, text: str) -> ParsedManifest:
    result = ParsedManifest(path=path, dependencies=[])
    for line in re.sub(r"\\\r?\n", " ", text).splitlines():
        stripped = _COMMENT.sub("", line).strip()
        if not stripped:
            continue
        if stripped.startswith("-") or "://" in stripped.split("@")[0]:
            # Includes such as `-r base.txt` need no handling, because those files match the
            # manifest name pattern and are parsed on their own. Everything else is not on PyPI.
            if not stripped.startswith(("-r", "--requirement", "-c", "--constraint")):
                result.warnings.append(f"{path}: skipped {stripped[:100]!r}")
            continue
        _add_requirement(result, _INLINE_OPTION.sub("", stripped).strip(), group="main")
    return result


def _parse_pyproject(path: str, text: str) -> ParsedManifest:
    result = ParsedManifest(path=path, dependencies=[])
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        result.warnings.append(f"{path}: invalid TOML: {exc}")
        return result
    project = _table(data.get("project"))
    for group, requirements in _standard_groups(project, data):
        for requirement in requirements:
            # PEP 735 groups may hold {include-group = ...} tables, whose targets are parsed anyway.
            if isinstance(requirement, str):
                _add_requirement(result, requirement, group)
    _parse_poetry(result, _table(_table(data.get("tool")).get("poetry")))
    return result


def _standard_groups(project: dict[str, Any], data: dict[str, Any]) -> list[tuple[str, list[Any]]]:
    groups: list[tuple[str, list[Any]]] = [("main", _array(project.get("dependencies")))]
    for name, values in _table(project.get("optional-dependencies")).items():
        groups.append((f"extra:{name}", _array(values)))
    for name, values in _table(data.get("dependency-groups")).items():
        groups.append((f"group:{name}", _array(values)))
    return groups


def _parse_poetry(result: ParsedManifest, poetry: dict[str, Any]) -> None:
    tables = [("main", poetry.get("dependencies")), ("group:dev", poetry.get("dev-dependencies"))]
    for name, group in _table(poetry.get("group")).items():
        tables.append((f"group:{name}", _table(group).get("dependencies")))
    for group_name, table in tables:
        for name, constraint in _table(table).items():
            if name.lower() != "python":
                _add_poetry(result, name, constraint, group_name)


def _add_poetry(result: ParsedManifest, name: str, constraint: object, group: str) -> None:
    source = None
    if isinstance(constraint, dict):
        source = next((key for key in ("git", "path", "url") if key in constraint), None)
        constraint = constraint.get("version", "*")
    if not isinstance(constraint, str):
        result.warnings.append(f"{result.path}: skipped {name!r}, unsupported constraint form")
        return
    try:
        specifier = poetry_to_pep440(constraint)
    except (InvalidSpecifier, InvalidVersion):
        result.warnings.append(f"{result.path}: skipped {name!r}, constraint {constraint!r}")
        return
    result.dependencies.append(
        DeclaredDependency(
            name=canonicalize_name(name),
            specifier=specifier,
            manifest=result.path,
            group=group,
            external_source=source,
        )
    )


def _add_requirement(result: ParsedManifest, text: str, group: str) -> None:
    try:
        requirement = Requirement(text)
    except InvalidRequirement:
        result.warnings.append(f"{result.path}: could not parse {text[:100]!r}")
        return
    result.dependencies.append(
        DeclaredDependency(
            name=canonicalize_name(requirement.name),
            specifier=str(requirement.specifier),
            manifest=result.path,
            group=group,
            external_source="url" if requirement.url else None,
        )
    )


def poetry_to_pep440(constraint: str) -> str:
    """Translate Poetry's caret and tilde operators into standard specifiers."""
    parts = [part.strip() for part in constraint.split(",") if part.strip()]
    return str(SpecifierSet(",".join(filter(None, map(_poetry_part, parts)))))


def _poetry_part(part: str) -> str:
    if part == "*":
        return ""
    if part.startswith("^"):
        base = Version(part[1:].strip())
        return f">={base},<{_caret_upper(base)}"
    if part.startswith("~") and not part.startswith("~="):
        base = Version(part[1:].strip())
        release = base.release
        upper = f"{release[0]}.{release[1] + 1}" if len(release) > 1 else f"{release[0] + 1}"
        return f">={base},<{upper}"
    if part[0].isdigit():
        # A bare version is an exact pin in Poetry, and `1.2.*` is a wildcard.
        return f"=={part}"
    return part


def _caret_upper(base: Version) -> str:
    """Caret allows changes that keep the leftmost non-zero number."""
    release = base.release
    for index, number in enumerate(release):
        if number != 0:
            return ".".join(map(str, (*release[:index], number + 1)))
    return ".".join(map(str, (*release[:-1], release[-1] + 1)))


def _table(value: object) -> dict[str, Any]:
    """Return a TOML table, or an empty one if a hand-edited file has the wrong type here."""
    return value if isinstance(value, dict) else {}


def _array(value: object) -> list[Any]:
    return value if isinstance(value, list) else []
