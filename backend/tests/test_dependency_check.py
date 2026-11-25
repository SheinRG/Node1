import httpx
import pytest
import respx
from conftest import LocalWorkspace

from reposentinel.tools.base import ToolError, ToolErrorKind
from reposentinel.tools.dependency_check import (
    DependencyCheckInput,
    DependencyCheckTool,
    DependencyFlag,
    PyPIClient,
)

REPO = "https://github.com/acme/widget"
TREE_URL = "https://api.github.com/repos/acme/widget/git/trees/HEAD?recursive=1"
RAW_URL = "https://raw.githubusercontent.com/acme/widget/HEAD/"


def pypi(name, versions, yanked=(), reason=None):
    """Mock one PyPI package. Versions in `yanked` have all of their files yanked."""
    releases = {
        v: [{"yanked": v in yanked, "yanked_reason": reason if v in yanked else None}]
        for v in versions
    }
    body = {"info": {"version": versions[-1]}, "releases": releases}
    return respx.get(f"https://pypi.org/pypi/{name}/json").respond(json=body)


def make_tool(github, http, workspace, max_packages=50):
    return DependencyCheckTool(
        github, workspace, PyPIClient(http, 4), max_packages=max_packages, timeout_s=5
    )


@pytest.fixture
def project(tmp_path):
    return tmp_path


@pytest.fixture
def tool(github, http, project):
    return make_tool(github, http, LocalWorkspace(project, already_cloned=True))


async def check(tool, project, requirements, **kwargs):
    (project / "requirements.txt").write_text(requirements, encoding="utf-8")
    result = await tool.invoke(DependencyCheckInput(repo_url=REPO, **kwargs))
    return {dep.name: dep for dep in result.full.dependencies}, result


@respx.mock
async def test_version_comparison(tool, project):
    pypi("old", ["1.9", "1.10"])
    pypi("current", ["2.0"])
    pypi("ranged", ["1.0", "2.0"])
    pypi("capped", ["1.0", "2.0"])
    pypi("loose", ["1.0"])
    deps, _ = await check(tool, project, "old==1.9\ncurrent==2.0.0\nranged>=1\ncapped<2\nloose\n")
    assert deps["old"].flags == [DependencyFlag.OUTDATED]
    assert deps["old"].latest_version == "1.10"  # numeric, not alphabetical
    assert deps["current"].flags == []  # 2.0.0 and 2.0 are the same version
    assert deps["ranged"].flags == []
    assert deps["capped"].flags == [DependencyFlag.LATEST_EXCLUDED]
    assert deps["loose"].flags == [DependencyFlag.UNPINNED]


@respx.mock
async def test_yanked_pin_is_flagged_with_the_reason(tool, project):
    pypi("bad", ["1.0", "1.1", "1.2"], yanked=["1.1"], reason="CVE in parser")
    deps, result = await check(tool, project, "bad==1.1")
    assert deps["bad"].flags == [DependencyFlag.YANKED, DependencyFlag.OUTDATED]
    assert deps["bad"].note == "CVE in parser"
    assert "CVE in parser" in result.summary


@respx.mock
async def test_latest_ignores_yanked_and_prereleases(tool, project):
    pypi("pkg", ["1.0", "2.0", "3.0rc1"], yanked=["2.0"])
    deps, _ = await check(tool, project, "pkg==1.0")
    assert deps["pkg"].latest_version == "1.0"
    assert deps["pkg"].flags == []


@respx.mock
async def test_missing_package_and_missing_version(tool, project):
    respx.get("https://pypi.org/pypi/ghost/json").respond(404)
    pypi("real", ["1.0"])
    deps, _ = await check(tool, project, "ghost==1.0\nreal==9.9")
    assert deps["ghost"].flags == [DependencyFlag.NOT_FOUND]
    assert deps["real"].flags == [DependencyFlag.VERSION_NOT_FOUND]


@respx.mock
async def test_one_failed_lookup_does_not_hide_the_others(tool, project):
    pypi("good", ["1.0"])
    respx.get("https://pypi.org/pypi/slow/json").mock(side_effect=httpx.ReadTimeout("slow"))
    respx.get("https://pypi.org/pypi/odd/json").respond(json=["unexpected"])
    deps, _ = await check(tool, project, "good==1.0\nslow==1.0\nodd==1.0")
    assert deps["good"].flags == []
    assert deps["slow"].flags == [DependencyFlag.LOOKUP_FAILED]
    assert deps["odd"].flags == [DependencyFlag.LOOKUP_FAILED]


@respx.mock
async def test_total_lookup_failure_is_an_error(tool, project):
    respx.get(url__startswith="https://pypi.org/").respond(503)
    with pytest.raises(ToolError) as caught:
        await check(tool, project, "a==1\nb==2")
    assert caught.value.kind is ToolErrorKind.UPSTREAM_ERROR


@respx.mock
async def test_external_sources_are_not_looked_up(tool, project):
    deps, _ = await check(tool, project, "private @ https://example.com/private.whl")
    assert deps["private"].flags == [DependencyFlag.EXTERNAL_SOURCE]


@respx.mock
async def test_package_limit_is_reported(github, http, project):
    tool = make_tool(github, http, LocalWorkspace(project, already_cloned=True), max_packages=1)
    pypi("a", ["1.0"])
    deps, result = await check(tool, project, "a==1.0\nb==1.0\nc==1.0")
    assert list(deps) == ["a"]
    assert result.full.packages_skipped == 2
    assert "2 packages were not checked" in result.summary


@respx.mock
async def test_each_package_is_looked_up_once(tool, project):
    route = pypi("a", ["1.0"])
    (project / "requirements-dev.txt").write_text("A==1.0", encoding="utf-8")
    _, result = await check(tool, project, "a==1.0")
    assert len(result.full.dependencies) == 2
    assert route.call_count == 1


async def test_no_manifest_is_a_result_and_not_an_error(tool, project):
    (project / "setup.py").write_text("", encoding="utf-8")
    result = await tool.invoke(DependencyCheckInput(repo_url=REPO))
    assert result.full.manifests == []
    assert "no requirements*.txt or pyproject.toml found" in result.summary
    assert "setup.py" in result.summary


@respx.mock
async def test_fixture_and_vendored_manifests_are_left_out(tool, project):
    for directory in ("tests/data", "node_modules/x"):
        (project / directory).mkdir(parents=True)
        (project / directory / "requirements.txt").write_text("junk", encoding="utf-8")
    pypi("a", ["1.0"])
    deps, _ = await check(tool, project, "a==1.0")
    assert list(deps) == ["a"]


async def test_requested_manifest_must_exist_and_be_supported(tool, project):
    (project / "requirements.txt").write_text("", encoding="utf-8")
    for path, kind in [
        ("requirements-x.txt", ToolErrorKind.NOT_FOUND),
        ("setup.py", ToolErrorKind.INVALID_INPUT),
    ]:
        with pytest.raises(ToolError) as caught:
            await tool.invoke(DependencyCheckInput(repo_url=REPO, manifest_paths=[path]))
        assert caught.value.kind is kind


@respx.mock
async def test_without_a_clone_manifests_come_from_github(github, http, project):
    tool = make_tool(github, http, LocalWorkspace(project))
    tree = [{"path": "pyproject.toml", "type": "blob", "size": 1}]
    respx.get(TREE_URL).respond(json={"tree": tree})
    respx.get(RAW_URL + "pyproject.toml").respond(text='[project]\ndependencies = ["a==1.0"]')
    pypi("a", ["1.0", "1.1"])
    result = await tool.invoke(DependencyCheckInput(repo_url=REPO))
    assert result.full.dependencies[0].flags == [DependencyFlag.OUTDATED]
