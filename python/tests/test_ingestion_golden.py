# Copyright 2026 Intrinsic Innovation LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Exhaustive golden parity and edge-case tests for Format 3 JSON+gzip colocated cache ingestion."""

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
                "last_updated",
                "package_count",
                "repo_count",
                "failed_repo_count",
                "release_failure_count",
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
                    "release_failure",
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
                    "release_failures",
                    "links",
                ):
                    assert actual_r[field] == g_repo[field], (
                        f"{distro_name}/repo/{repo_name}.{field} mismatch: {actual_r[field]!r} != {g_repo[field]!r}"
                    )
                assert [p["name"] for p in actual_r["packages"]] == g_repo["packages"]
    finally:
        store.close()


def test_ingestion_edge_cases_and_plugin_xml(fixtures_dir: Path) -> None:
    """Test colocated Shape A edge cases: ignored repos, :{version}, truncation, moved packages, filenames, failed+metadata coexistence, plugin XML, rosdep filtering."""
    validator = SchemaValidator()
    base = load_and_validate_cache_file(fixtures_dir / "rolling-extended-cache.json", validator)
    data = copy.deepcopy(base)

    data["release_platforms"] = {"ubuntu": ["noble"], "debian": ["bookworm"]}
    data["generated_at"] = "2026-12-10T15:30:00Z"

    data["repositories"]["ignored_repo"] = {
        "distribution": {
            "source": {"type": "git", "url": "https://github.com/org/ignored_repo.git", "version": "main"},
            "status": "maintained",
        },
        "metadata": {
            "ref": "a" * 40,
            "ignored": True,
        },
        "packages": {
            "should_skip_pkg": {
                "source": {
                    "package_path": "",
                    "package.xml": (
                        '<?xml version="1.0"?><package format="2"><name>should_skip_pkg</name>'
                        "<version>0.1.0</version><description>Ignored</description>"
                        '<maintainer email="dev@example.org">Dev</maintainer><license>MIT</license></package>'
                    ),
                }
            }
        },
    }
    data["repositories"]["version_placeholder_repo"] = {
        "distribution": {
            "source": {"type": "git", "url": "https://github.com/org/vph.git", "version": "HEAD"},
            "release": {
                "tags": {"release": "release/rolling/{package}/{version}"},
                "url": "https://github.com/org/vph-release.git",
                "version": "2.3.4-1",
            },
        },
        "metadata": {
            "ref": "b" * 40,
            "readme": "# Markdown text with no rst markers",
            "readme_filename": "README.rst",
            "contributing": "# Contributing md text",
            "contributing_filename": "CONTRIBUTING.rst",
        },
        "packages": {
            "vph_pkg": {
                "source": {
                    "package_path": "",
                    "package.xml": (
                        '<?xml version="1.0"?><package format="2"><name>vph_pkg</name>'
                        "<version>:{version}</version><description>Placeholder version</description>"
                        '<maintainer email="dev@example.org">Dev</maintainer><license>MIT</license></package>'
                    ),
                    # Legacy sentinel text MUST NOT be treated as truncated without truncation metadata!
                    "README.md": "# Title\nTruncated content at 10 of 99 lines",
                }
            }
        },
        # Coexistence of cached metadata + transient source_failure
        "source_failure": {
            "url": "https://github.com/org/vph.git",
            "version": "HEAD",
            "failed_at": "2026-12-10T15:00:00Z",
            "permanent": False,
            "error": "Transient timeout",
        },
    }
    data["repositories"]["only_in_failed_repo"] = {
        "packages": {},
        "source_failure": {
            "url": "https://github.com/org/only_failed.git",
            "version": "main",
            "failed_at": "2026-12-01T00:00:00Z",
            "permanent": True,
            "error": "Repository moved",
        },
    }
    # Cross-repo moved package: source lives in alphabetically-earlier `a_new_repo`,
    # release still lives in alphabetically-later `z_old_repo`. Must NOT clobber source!
    moved_xml = (
        '<?xml version="1.0"?><package format="2"><name>moved_pkg</name>'
        "<version>3.1.0</version><description>Package moved between repos</description>"
        '<maintainer email="dev@example.org">Dev</maintainer><license>Apache-2.0</license></package>'
    )
    data["repositories"]["a_new_repo"] = {
        "distribution": {
            "source": {"type": "git", "url": "https://github.com/org/a_new_repo.git", "version": "main"},
            "status": "maintained",
        },
        "metadata": {
            "ref": "c" * 40,
            "stars": 123,
            "readme": "# Repo root readme",
            "readme_filename": "README.rst",
        },
        "packages": {
            "moved_pkg": {
                "source": {
                    "package_path": "",
                    "package.xml": moved_xml,
                    "msg_files": ["msg/Moved.msg"],
                    "msg_definitions": {"msg/Moved.msg": "bool ok"},
                }
            }
        },
    }
    data["repositories"]["z_old_repo"] = {
        "distribution": {
            "release": {
                "packages": ["moved_pkg"],
                "tags": {"release": "release/rolling/{package}/{version}"},
                "url": "https://github.com/org/z_old_repo-release.git",
                "version": "3.0.0-1",
            },
            "status": "maintained",
        },
        "packages": {
            "moved_pkg": {
                "release": {
                    "version": "3.0.0-1",
                    "package.xml": moved_xml,
                    "CHANGELOG.rst": "3.0.0\n* Initial release\n",
                    # Legacy release-side interface path lists are ignored under Format 3 Shape A
                    "srv_files": ["srv/ShouldBeIgnoredFromRelease.srv"],
                }
            }
        },
    }
    data["repositories"]["legacy_underscore_ignore_repo"] = {
        "distribution": {
            "source": {"type": "git", "url": "https://github.com/org/legacy_underscore_ignore.git", "version": "main"},
            "status": "maintained",
        },
        "metadata": {
            "ref": "d" * 40,
            "_ignored": True,
            "_rosindex_ignore": True,
        },
        "packages": {
            "legacy_underscore_kept_pkg": {
                "source": {
                    "package_path": "",
                    "package.xml": (
                        '<?xml version="1.0"?><package format="2"><name>legacy_underscore_kept_pkg</name>'
                        "<version>0.2.0</version><description>Underscore ignore flags are no longer honored</description>"
                        '<maintainer email="dev@example.org">Dev</maintainer><license>MIT</license></package>'
                    ),
                }
            }
        },
    }

    # Release-failure-only repository (no distribution or source_failure) + omitted optional fields
    data["repositories"]["only_release_failure_repo"] = {
        "release_failures": {
            "orphan_release_pkg": {
                "url": "https://github.com/org/orphan-release.git",
                "tag": "release/rolling/orphan_release_pkg/0.1.0-1",
                "failed_at": "2026-12-11T01:02:03Z",
            }
        }
    }
    # Cross-repo moved package whose release failed in z_old_repo
    data["repositories"]["z_old_repo"]["release_failures"] = {
        "moved_pkg": {
            "url": "https://github.com/org/z_old_repo-release.git",
            "version": "3.0.0-1",
            "failed_at": "2026-12-11T02:00:00Z",
            "permanent": True,
            "error": "invalid package.xml in release tag",
        }
    }

    validator.validate(data, "edge_cases")
    ingested = ingest_distro_cache(
        "rolling",
        data,
        meta=DistroMetadata(name="rolling", distribution_type="ros2", distribution_status="rolling", python_version=3),
    )

    assert ingested.last_updated == "2026-12-10T15:30:00Z"
    assert "should_skip_pkg" not in ingested.packages
    assert "legacy_underscore_kept_pkg" in ingested.packages
    assert "vph_pkg" in ingested.packages
    assert ingested.packages["vph_pkg"].version == "2.3.4"
    assert ingested.packages["vph_pkg"].readme_truncated is False
    assert ingested.packages["vph_pkg"].readme_kept_lines is None
    assert (ingested.packages["vph_pkg"].contributing_raw_uri or "").endswith("/CONTRIBUTING.rst")
    assert ingested.repos["version_placeholder_repo"].version == "b" * 40
    assert ingested.repos["version_placeholder_repo"].failed_info is not None
    assert ingested.repos["version_placeholder_repo"].ref == "b" * 40
    assert "only_in_failed_repo" in ingested.repos
    assert ingested.repos["only_in_failed_repo"].failed_info is not None
    assert "only_release_failure_repo" in ingested.repos
    rel_only_repo = ingested.repos["only_release_failure_repo"]
    assert rel_only_repo.uri == "https://github.com/org/orphan-release.git"
    assert rel_only_repo.version == "release/rolling/orphan_release_pkg/0.1.0-1"
    assert rel_only_repo.released is False
    assert rel_only_repo.failed_info is None
    assert rel_only_repo.release_failures == {
        "orphan_release_pkg": {
            "url": "https://github.com/org/orphan-release.git",
            "version": None,
            "tag": "release/rolling/orphan_release_pkg/0.1.0-1",
            "failed_at": "2026-12-11T01:02:03Z",
            "permanent": None,
            "error": None,
        }
    }
    assert ingested.release_platforms["debian"] == ["bookworm"]

    # Moved package preserves source repo `a_new_repo`, interfaces, repo_root README.rst filename,
    # merges cross-repo release metadata/changelog from `z_old_repo`, AND links cross-repo release_failure!
    moved = ingested.packages["moved_pkg"]
    assert moved.repo == "a_new_repo"
    assert moved.released is True
    assert moved.release_version == "3.0.0-1"
    assert moved.release_failure is not None
    assert moved.release_failure["url"] == "https://github.com/org/z_old_repo-release.git"
    assert moved.release_failure["tag"] is None
    assert moved.release_failure["permanent"] is True
    assert moved.changelog == "3.0.0\n* Initial release\n"
    assert len(moved.interfaces["msg_files"]) == 1
    assert moved.interfaces["msg_files"][0].path == "msg/Moved.msg"
    assert moved.interfaces["srv_files"] == []
    assert (moved.readme_raw_uri or "").endswith("/README.rst")

    # Missing/empty generated_at fails fast without falling back to repo last_update_time
    import pytest

    empty_gen = copy.deepcopy(data)
    empty_gen["generated_at"] = "   "
    with pytest.raises(ValueError, match="generated_at"):
        ingest_distro_cache("rolling", empty_gen)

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


def test_release_only_failure_coexistence_and_defensive_scanner_fields(
    fixtures_dir: Path, tmp_path: Path
) -> None:
    """Verify release-only cached package.xml + release_failures coexistence (4b0219fd) and defensive ingestion of simplified-schema scanner fields."""
    validator = SchemaValidator()
    data = copy.deepcopy(load_and_validate_cache_file(fixtures_dir / "rolling-extended-cache.json", validator))

    # 1. Release-only package with BOTH cached release["package.xml"] AND release_failures[pkg]
    # (e.g., optional README.md or CHANGELOG.rst fetch failed on a release-only package).
    rel_coexist_xml = (
        '<?xml version="1.0"?><package format="2"><name>rel_partial_pkg</name>'
        "<version>1.2.3</version><description>Release-only package with optional doc fetch failure</description>"
        '<maintainer email="dev@example.org">Dev</maintainer><license>Apache-2.0</license></package>'
    )
    data["repositories"]["rel_partial_repo"] = {
        "distribution": {
            "release": {
                "packages": ["rel_partial_pkg"],
                "tags": {"release": "release/rolling/{package}/{version}"},
                "url": "https://github.com/org/rel_partial-release.git",
                "version": "1.2.3-1",
            },
            "status": "maintained",
        },
        "packages": {
            "rel_partial_pkg": {
                "release": {
                    "version": "1.2.3-1",
                    "package.xml": rel_coexist_xml,
                    "README.md": None,
                }
            }
        },
        "release_failures": {
            "rel_partial_pkg": {
                "url": "https://github.com/org/rel_partial-release.git",
                "version": "1.2.3-1",
                "tag": "release/rolling/rel_partial_pkg/1.2.3-1",
                "failed_at": "2026-12-16T08:00:00Z",
                "permanent": False,
                "error": "Failed to fetch optional README.md (HTTP 503)",
            }
        },
    }

    # 2. Custom third-party scanner keys + unexpected/partial shapes on scanner-owned fields
    # (valid under the simplified static schema where scanner keys use additionalProperties).
    defensive_xml = (
        '<?xml version="1.0"?><package format="2"><name>defensive_scan_pkg</name>'
        "<version>0.5.0</version><description>Tests defensive scanner field parsing</description>"
        '<maintainer email="dev@example.org">Dev</maintainer><license>MIT</license></package>'
    )
    data["repositories"]["defensive_scan_repo"] = {
        "distribution": {
            "source": {"type": "git", "url": "https://github.com/org/defensive_scan.git", "version": "main"},
            "status": "developed",
        },
        "metadata": {
            "ref": "e" * 40,
            "readme": 42,  # wrong type allowed by repository_metadata additionalProperties: true
            "readme_filename": ["README.md"],
            "contributing": {"not": "a string"},
            "contributing_filename": 99,
            "custom_ci_badge": {"status": "passing"},
        },
        "packages": {
            "defensive_scan_pkg": {
                "source": {
                    "package_path": "",
                    "package.xml": defensive_xml,
                    "README.md": ["unexpected", "list"],
                    "CHANGELOG.rst": {"unexpected": "dict"},
                    "msg_files": "not-a-list",
                    "srv_files": ["srv/Good.srv", 123, None],
                    "msg_definitions": "not-a-dict",
                    "srv_definitions": {"srv/Good.srv": {"nested": "not-a-str"}},
                    "plugin_definitions": ["not-a-dict"],
                    "launch_files": ["launch/partial_launch.py"],
                    "launch_summaries": {
                        "launch/partial_launch.py": {
                            "description": "Summary missing format and with non-list args",
                            "args": "not-a-list",
                            "nodes": 7,
                            "includes": {"bad": True},
                        }
                    },
                    "custom_urdf_files": ["urdf/bot.urdf"],
                }
            }
        },
    }

    validator.validate(data, "coexistence_and_defensive_scanners")
    ingested = ingest_distro_cache(
        "rolling",
        data,
        meta=DistroMetadata(name="rolling", distribution_type="ros2", distribution_status="rolling", python_version=3),
    )

    # Compile into SQLite + FTS5 to ensure indexing/querying also handles all shapes cleanly
    db_path = compile_sqlite_index([ingested], tmp_path / "coexist.db", built_at="2026-12-16T08:05:00Z")
    store = SQLiteQueryStore(db_path)
    try:
        pkg = store.get_package("rel_partial_pkg", "rolling")
        assert pkg["released"] is True
        assert pkg["release_version"] == "1.2.3-1"
        assert pkg["version"] == "1.2.3"
        assert pkg["release_failure"] is not None
        assert pkg["release_failure"]["tag"] == "release/rolling/rel_partial_pkg/1.2.3-1"
        assert pkg["release_failure"]["permanent"] is False
        assert "README.md" in (pkg["release_failure"]["error"] or "")

        repo = store.get_repo("rel_partial_repo", "rolling")
        assert [p["name"] for p in repo["packages"]] == ["rel_partial_pkg"]
        assert "rel_partial_pkg" in repo["release_failures"]

        d_pkg = store.get_package("defensive_scan_pkg", "rolling")
        assert d_pkg["docs"]["has_readme"] is False
        assert d_pkg["docs"]["has_changelog"] is False
        assert d_pkg["docs"]["has_contributing"] is False
        assert d_pkg["interfaces"]["msg_files"] == []
        assert [s["path"] for s in d_pkg["interfaces"]["srv_files"]] == ["srv/Good.srv"]
        assert d_pkg["interfaces"]["srv_files"][0]["has_definition"] is False
        assert len(d_pkg["interfaces"]["launch_files"]) == 1
        lf = d_pkg["interfaces"]["launch_files"][0]
        assert lf["has_summary"] is True
        assert lf["format"] is None
        assert lf["arg_count"] == 0
        assert lf["node_count"] == 0
        assert lf["include_count"] == 0

        d_repo = store.get_repo("defensive_scan_repo", "rolling")
        assert d_repo["has_readme"] is False
        assert d_repo["has_contributing"] is False
    finally:
        store.close()
