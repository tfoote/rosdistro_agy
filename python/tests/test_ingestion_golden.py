"""Exhaustive golden parity and edge-case tests for V3 cache ingestion."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from rosdistro_mcp.config import ServerConfig
from rosdistro_mcp.ingestion import DistroMetadata, ingest_distro_cache
from rosdistro_mcp.loader import CacheSourceLoader
from rosdistro_mcp.storage import SQLiteQueryStore, compile_sqlite_index
from rosdistro_mcp.validation import SchemaValidator, load_and_validate_cache_file

GOLDEN_PATH = Path(__file__).resolve().parents[2] / "shared" / "fixtures" / "golden_expected.json"


def test_full_golden_parity_all_five_distros(fixtures_dir: Path, tmp_path: Path) -> None:
    """Verify 100% field-by-field parity with golden_expected.json across ALL 5 distros and ALL packages/repos."""
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))

    cfg = ServerConfig(
        index_url=str(fixtures_dir / "index-v4.yaml"),
        distros="all",
    )
    loader = CacheSourceLoader(cfg, SchemaValidator())
    res = loader.load_all(force=True)
    db_path = compile_sqlite_index(res.distros, tmp_path / "golden.db", built_at=res.loaded_at)
    store = SQLiteQueryStore(db_path)
    try:
        distros_info = store.list_distros()
        assert distros_info["default_distro"] == golden["default_distro"]
        by_name = {d["name"]: d for d in distros_info["distros"]}
        assert sorted(by_name.keys()) == golden["all_distros"]

        for distro_name, expected_d in golden["distros"].items():
            assert by_name[distro_name]["package_count"] == expected_d["package_count"]
            assert by_name[distro_name]["repo_count"] == expected_d["repo_count"]
            assert by_name[distro_name]["failed_repo_count"] == expected_d["failed_repo_count"]

            # Check EVERY package in this distro
            for pkg_name, g_pkg in expected_d["packages"].items():
                actual = store.get_package(pkg_name, distro_name)
                for field in (
                    "distro",
                    "name",
                    "version",
                    "repo",
                    "package_path",
                    "description",
                    "build_type",
                    "licenses",
                    "maintainers",
                    "authors",
                    "urls",
                    "deprecated",
                    "is_deprecated",
                    "released",
                    "release_version",
                    "core_tier",
                    "plugins",
                    "dependencies",
                    "dependants_count",
                    "interfaces",
                    "docs",
                    "links",
                ):
                    assert actual[field] == g_pkg[field], (
                        f"{distro_name}/{pkg_name}.{field} mismatch: {actual[field]!r} != {g_pkg[field]!r}"
                    )

                # Also verify reverse dependants list via get_package_dependencies
                rev = store.get_package_dependencies(pkg_name, distro_name, direction="reverse", depth=1)
                assert [d["name"] for d in rev["reverse"]["dependants"]] == g_pkg["dependants"]

            # Check EVERY repo in this distro
            for repo_name, g_repo in expected_d["repos"].items():
                actual_r = store.get_repo(repo_name, distro_name)
                for field in (
                    "name",
                    "uri",
                    "vcs_type",
                    "version",
                    "ref",
                    "released",
                    "status",
                    "stars",
                    "tags",
                    "description",
                    "last_commit_time",
                    "last_update_time",
                    "has_readme",
                    "has_contributing",
                    "failed_info",
                    "links",
                ):
                    assert actual_r[field] == g_repo[field], (
                        f"{distro_name}/repo/{repo_name}.{field} mismatch: {actual_r[field]!r} != {g_repo[field]!r}"
                    )
                assert [p["name"] for p in actual_r["packages"]] == g_repo["packages"]
    finally:
        store.close()


def test_ingestion_edge_cases(fixtures_dir: Path) -> None:
    """Test array distribution_file, _ignored repos, :{version} substitution, empty dict key, and failed-only repo."""
    validator = SchemaValidator()
    base = load_and_validate_cache_file(fixtures_dir / "rolling-extended-cache.yaml", validator)
    data = copy.deepcopy(base)

    # Convert distribution_file into a 2-element array
    df1 = copy.deepcopy(data["distribution_file"])
    df2 = {
        "type": "distribution",
        "version": 2,
        "release_platforms": {"ubuntu": ["noble"], "debian": ["bookworm"]},
        "repositories": {
            "ignored_repo": {
                "source": {"type": "git", "url": "https://github.com/org/ignored_repo.git", "version": "main"},
                "status": "maintained",
            },
            "version_placeholder_repo": {
                "source": {"type": "git", "url": "https://github.com/org/vph.git", "version": "HEAD"},
                "release": {
                    "tags": {"release": "release/rolling/{package}/{version}"},
                    "url": "https://github.com/org/vph-release.git",
                    "version": "2.3.4-1",
                },
            },
        },
    }
    data["distribution_file"] = [df1, df2]

    data["source_repo_resources"]["ignored_repo"] = {
        "_ref": "a" * 40,
        "_ignored": True,
        "should_skip_pkg": {
            "package_path": "",
            "package.xml": (
                '<?xml version="1.0"?><package format="2"><name>should_skip_pkg</name>'
                "<version>0.1.0</version><description>Ignored</description>"
                '<maintainer email="dev@example.org">Dev</maintainer><license>MIT</license></package>'
            ),
        },
    }
    data["source_repo_resources"]["version_placeholder_repo"] = {
        "_ref": "b" * 40,
        "": {
            "package.xml": (
                '<?xml version="1.0"?><package format="2"><name>vph_pkg</name>'
                "<version>:{version}</version><description>Placeholder version</description>"
                '<maintainer email="dev@example.org">Dev</maintainer><license>MIT</license></package>'
            ),
        },
    }
    data["failed_source_repos"]["only_in_failed_repo"] = {
        "url": "https://github.com/org/only_failed.git",
        "version": "main",
        "failed_at": "2026-12-01T00:00:00Z",
        "permanent": True,
        "error": "Repository moved",
    }

    validator.validate(data, "edge_cases")
    ingested = ingest_distro_cache(
        "rolling",
        data,
        meta=DistroMetadata(name="rolling", distribution_type="ros2", distribution_status="rolling", python_version=3),
        loaded_at="2026-12-01T00:00:00Z",
    )

    assert "should_skip_pkg" not in ingested.packages
    assert "vph_pkg" in ingested.packages
    assert ingested.packages["vph_pkg"].version == "2.3.4"
    # HEAD version falls back to _ref
    assert ingested.repos["version_placeholder_repo"].version == "b" * 40
    assert "only_in_failed_repo" in ingested.repos
    assert ingested.repos["only_in_failed_repo"].failed_info is not None
    assert ingested.release_platforms["debian"] == ["bookworm"]
