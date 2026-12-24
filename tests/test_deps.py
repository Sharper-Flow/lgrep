"""Tests for packaged dependencies and version metadata."""

import pytest


@pytest.fixture(autouse=True)
def _restore_tool_registry():
    """Dependency checks must run even when the server cannot import its SDK."""


def test_tree_sitter_language_pack_importable():
    """tree-sitter-language-pack must be importable after adding to deps."""
    import tree_sitter_language_pack  # noqa: F401

    # Verify the key API is available
    assert hasattr(tree_sitter_language_pack, "get_parser")
    assert hasattr(tree_sitter_language_pack, "get_language")


def test_pathspec_importable():
    """pathspec must be importable after adding to deps."""
    import pathspec  # noqa: F401

    # Verify the key API is available
    assert hasattr(pathspec, "PathSpec")
    assert hasattr(pathspec, "patterns")


def test_version_is_dynamic():
    """Version must be derived from VCS tags, not a static pyproject field."""
    import tomllib
    from pathlib import Path

    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    with pyproject.open("rb") as f:
        data = tomllib.load(f)

    assert "version" not in data["project"], (
        "pyproject.toml still declares a static project.version"
    )
    assert "version" in data["project"].get("dynamic", []), (
        "pyproject.toml does not list version in project.dynamic"
    )
    assert any("hatch-vcs" in req for req in data["build-system"]["requires"]), (
        "hatch-vcs must be a build-system requirement for tag-derived versions"
    )
    assert data["tool"]["hatch"]["version"]["source"] == "vcs", "hatch version source is not VCS"


def _declared_requirement(name: str):
    """Return the parsed pyproject requirement for ``name``."""
    import tomllib
    from pathlib import Path

    from packaging.requirements import Requirement

    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    with pyproject.open("rb") as f:
        data = tomllib.load(f)

    matches = [
        Requirement(raw) for raw in data["project"]["dependencies"] if Requirement(raw).name == name
    ]
    assert len(matches) == 1, f"Expected exactly one {name!r} dependency, found {len(matches)}"
    return matches[0]


def test_mcp_dependency_excludes_unmigrated_major():
    """Registry requirements must exclude MCP 2.x until the server is migrated."""
    requirement = _declared_requirement("mcp")
    if requirement.url is not None:
        pytest.skip("A direct MCP reference is checked against its installed Git provenance")

    incompatible = [
        version
        for version in ("2.0.0", "2.0.0rc1", "2.1.0", "2.99.0", "3.0.0", "10.0.0")
        if requirement.specifier.contains(version, prereleases=True)
    ]
    assert not incompatible, (
        f"pyproject.toml dependency {str(requirement)!r} admits unmigrated "
        f"mcp release(s) {incompatible}. lgrep.server imports mcp.server.fastmcp, "
        "which mcp 2.x removed."
    )


def test_mcp_dependency_still_admits_supported_release():
    """A registry requirement must admit the installed, tested SDK version."""
    from importlib.metadata import version

    requirement = _declared_requirement("mcp")
    if requirement.url is not None:
        pytest.skip("A direct MCP reference has no registry version range to check")

    installed_version = version("mcp")
    assert requirement.specifier.contains(installed_version, prereleases=True), (
        f"pyproject.toml dependency {str(requirement)!r} excludes installed mcp {installed_version}."
    )


def test_mcp_installed_version_and_direct_reference():
    """The installed v1 SDK provides FastMCP and matches any declared Git pin."""
    import json
    import re
    from importlib.metadata import distribution

    from packaging.version import Version

    requirement = _declared_requirement("mcp")
    installed = distribution("mcp")
    assert Version(installed.version).major == 1, (
        f"MCP requirement {requirement!s} resolved to unsupported installed version "
        f"{installed.version}; FastMCP requires MCP v1."
    )
    from mcp.server.fastmcp import FastMCP

    assert FastMCP is not None
    if requirement.url is None:
        return

    upstream = "https://github.com/modelcontextprotocol/python-sdk.git"
    prefix = f"git+{upstream}@"
    assert requirement.url.startswith(prefix), (
        f"MCP requirement {requirement!s} is not official Git"
    )
    commit = requirement.url[len(prefix) :]
    assert re.fullmatch(r"[0-9a-f]{40}", commit), (
        f"MCP requirement {requirement!s} must pin a full Git commit"
    )
    direct_url = installed.read_text("direct_url.json")
    assert direct_url is not None, f"Installed MCP lacks Git provenance for {requirement!s}"
    provenance = json.loads(direct_url)
    assert provenance.get("url") == upstream, f"Unexpected MCP source: {provenance!r}"
    vcs_info = provenance.get("vcs_info", {})
    assert vcs_info.get("vcs") == "git", f"Unexpected MCP VCS: {provenance!r}"
    assert vcs_info.get("commit_id") == commit, (
        f"Installed MCP provenance {provenance!r} does not match {requirement!s}"
    )


def test_mcp_incompatible_installed_major_reports_requirement(monkeypatch):
    """Report the requirement and installed major before importing the v1 API."""
    import builtins
    import importlib.metadata
    from types import SimpleNamespace

    original_import = builtins.__import__

    def import_without_fastmcp(name, *args, **kwargs):
        if name == "mcp.server.fastmcp":
            raise ModuleNotFoundError("mcp.server.fastmcp")
        return original_import(name, *args, **kwargs)

    requirement = _declared_requirement("mcp")
    monkeypatch.setattr(
        importlib.metadata, "distribution", lambda name: SimpleNamespace(version="2.0.0")
    )
    monkeypatch.setattr(builtins, "__import__", import_without_fastmcp)
    with pytest.raises(AssertionError) as excinfo:
        test_mcp_installed_version_and_direct_reference()
    assert str(requirement) in str(excinfo.value)
    assert "2.0.0" in str(excinfo.value)


def test_tree_sitter_language_pack_python_parser():
    """tree-sitter-language-pack must provide a working Python parser."""
    from tree_sitter_language_pack import get_parser

    parser = get_parser("python")
    assert parser is not None

    # Parse a trivial Python snippet
    tree = parser.parse(b"def hello(): pass")
    assert tree is not None
    assert tree.root_node is not None
    assert tree.root_node.type == "module"


def test_pathspec_gitignore_pattern():
    """pathspec must correctly match gitignore-style patterns."""
    import pathspec

    spec = pathspec.GitIgnoreSpec.from_lines(
        ["*.pyc", "!keep.pyc", "node_modules/", "__pycache__/"]
    )
    assert spec.match_file("foo.pyc")
    assert spec.match_file("node_modules/lodash/index.js")
    assert spec.match_file("node_modules/")
    assert not spec.match_file("keep.pyc")
    assert not spec.match_file("src/main.py")


def test_ignore_dependency_uses_pathspec_without_gitignorefile():
    import tomllib
    from pathlib import Path

    from packaging.requirements import Requirement

    root = Path(__file__).resolve().parent.parent
    metadata = tomllib.loads((root / "pyproject.toml").read_text())
    names = {Requirement(raw).name for raw in metadata["project"]["dependencies"]}
    assert "pathspec" in names
    assert "gitignorefile" not in names


def test_default_dev_group_reuses_published_extra():
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    metadata = tomllib.loads((root / "pyproject.toml").read_text())
    assert metadata["dependency-groups"]["dev"] == ["lgrep[dev]"]
    assert metadata["project"]["optional-dependencies"]["dev"]


def test_locked_dependencies_include_default_dev_tools():
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    lock = tomllib.loads((root / "uv.lock").read_text())
    packages = {package["name"]: package for package in lock["package"]}
    assert "gitignorefile" not in packages
    assert {"pathspec", "pytest", "ruff"} <= packages.keys()
    assert packages["lgrep"]["dev-dependencies"]["dev"] == [{"name": "lgrep", "extra": ["dev"]}]


def test_ci_checks_lock_freshness():
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parent.parent
    workflow = yaml.safe_load((root / ".github/workflows/ci.yml").read_text())
    commands = [
        step["run"] for job in workflow["jobs"].values() for step in job["steps"] if "run" in step
    ]
    assert any("uv lock --check" in command for command in commands)
