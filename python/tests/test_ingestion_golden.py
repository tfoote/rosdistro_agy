"""Exhaustive golden parity and edge-case tests for Format 3 JSON+zstd cache ingestion."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from rosdistro_mcp.config import ServerConfig
from rosdistro_mcp.ingestion import (
    DistroMetadata,
    filter_rosdep_resolved,
    ingest_distro_cache,
    matches_rosdep_os_filter,
    parse_plugin_definitions,
)
from rosdistro_mcp.loader import CacheSourceLoader
from rosdistro_mcp.storage import SQLiteQueryStore, compile_sqlite_index
from rosdistro_mcp.validation import SchemaValidator, load_and_validate_cache_file

GOLDEN_PATH = Path(__file__).resolve().parents[2] / "shared" / "fixtures" / "golden_expected.json"


def test_full_golden_parity_all_five_distros(fixtures_dir: Path, tmp_path: Path) -> None:
    """Verify 100% field-by-field parity with golden_expected.json across ALL 5 distros, packages, repos, interfaces, plugins, and rosdep."""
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
            for d_field in (
                "distribution_type",
                "distribution_status",
                "python_version",
                "package_count",
                "repo_count",
                "failed_repo_count",
                "has_rosdep",
                "rosdep_key_count",
                "plugin_count",
                "interface_definition_count",
                "launch_summary_count",
            ):
                assert by_name[distro_name][d_field] == expected_d[d_field], (
                    f"{distro_name}.{d_field}: {by_name[distro_name][d_field]!r} != {expected_d[d_field]!r}"
                )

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
                    "plugin_classes",
                    "dependencies",
                    "dependants_count",
                    "interfaces",
                    "docs",
                    "links",
                ):
                    assert actual[field] == g_pkg[field], (
                        f"{distro_name}/{pkg_name}.{field} mismatch: {actual[field]!r} != {g_pkg[field]!r}"
                    )

                rev = store.get_package_dependencies(pkg_name, distro_name, direction="reverse", depth=1)
                assert [d["name"] for d in rev["reverse"]["dependants"]] == g_pkg["dependants"]

            # Check EVERY interface_details entry in this distro
            for key, g_det in expected_d["interface_details"].items():
                pkg_name, rel_path = key.split("::", 1)
                actual_det = store.get_interface_details(pkg_name, rel_path, distro_name)
                assert actual_det == g_det, f"{distro_name}/{key} interface_details mismatch"

            # Check EVERY rosdep entry in this distro
            for r_key, g_rd in expected_d["rosdep"].items():
                actual_rd = store.get_system_dependency(r_key, distro=distro_name)
                assert actual_rd["key"] == g_rd["key"]
                assert actual_rd["description"] == g_rd["description"]
                assert actual_rd["platforms"] == g_rd["platforms"]
                assert actual_rd["installers"] == g_rd["installers"]
                assert actual_rd["raw"] == g_rd["raw"]
                assert actual_rd["resolved"] == g_rd["resolved"]
                assert actual_rd["dependants"]["packages"] == g_rd["dependants"]
                assert actual_rd["dependants"]["total_dependants"] == g_rd["dependants_count"]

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


def test_ingestion_edge_cases_and_plugin_xml(fixtures_dir: Path) -> None:
    """Test array distribution_file, _ignored repos, :{version}, structured _truncation, plugin XML forms, rosdep filtering."""
    validator = SchemaValidator()
    base = load_and_validate_cache_file(fixtures_dir / "rolling-extended-cache.json", validator)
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
        "vph_pkg": {
            "package_path": "",
            "package.xml": (
                '<?xml version="1.0"?><package format="2"><name>vph_pkg</name>'
                "<version>:{version}</version><description>Placeholder version</description>"
                '<maintainer email="dev@example.org">Dev</maintainer><license>MIT</license></package>'
            ),
            # Legacy sentinel text MUST NOT be treated as truncated without _truncation metadata!
            "README.md": "# Title\nTruncated content at 10 of 99 lines",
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
    assert ingested.packages["vph_pkg"].readme_truncated is False
    assert ingested.packages["vph_pkg"].readme_kept_lines is None
    assert ingested.repos["version_placeholder_repo"].version == "b" * 40
    assert "only_in_failed_repo" in ingested.repos
    assert ingested.repos["only_in_failed_repo"].failed_info is not None
    assert ingested.release_platforms["debian"] == ["bookworm"]

    # Plugin XML parsing: <class_libraries>, missing name defaults to type, malformed XML skipped gracefully
    parsed_plugins = parse_plugin_definitions(
        {
            "a.xml": (
                '<class_libraries><library path="lib_a">'
                '<class type="ns::Foo" base_class_type="base::Bar">'
                "<description>  Multi\n  line   desc  </description></class>"
                "</library></class_libraries>"
            ),
            "bad.xml": "<library><unclosed>",
        },
        pkg_browse_uri="https://github.com/o/r/tree/main",
        pkg_raw_uri="https://raw.githubusercontent.com/o/r/abc",
        is_standard_host=True,
    )
    assert len(parsed_plugins) == 1
    assert parsed_plugins[0].name == "ns::Foo"
    assert parsed_plugins[0].description == "Multi line desc"
    assert parsed_plugins[0].library_path == "lib_a"

    # Rosdep wildcard fallback helpers
    resolved = {
        "ubuntu": {"jammy": {"apt": {"packages": {"foo": {}}}}, "noble": None},
        "*": {"*": {"pip": {"packages": {"py-foo": {}}}}},
    }
    assert filter_rosdep_resolved(resolved, "ubuntu", "noble") == {"ubuntu": {"noble": None}}
    assert matches_rosdep_os_filter(resolved, "ubuntu", "noble") is False
    assert matches_rosdep_os_filter(resolved, "ubuntu", "jammy") is True
    assert matches_rosdep_os_filter(resolved, "fedora", "40") is True
