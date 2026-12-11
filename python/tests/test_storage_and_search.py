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

"""Tests for SQLite FTS5 compilation, prebuilt artifacts, search ranking, filters, plugins, rosdep, and pagination."""

from __future__ import annotations

from pathlib import Path

import pytest

from rosdistro_mcp.config import ServerConfig
from rosdistro_mcp.loader import CacheSourceLoader
from rosdistro_mcp.storage import (
    InvalidArgumentError,
    NotFoundError,
    SQLiteQueryStore,
    compile_sqlite_index,
)
from rosdistro_mcp.validation import SchemaValidator


@pytest.fixture(scope="module")
def store(tmp_path_factory: pytest.TempPathFactory, fixtures_dir: Path) -> SQLiteQueryStore:
    cfg = ServerConfig(cache_dir=fixtures_dir)
    loader = CacheSourceLoader(cfg, SchemaValidator())
    res = loader.load_all(force=True)
    db_file = tmp_path_factory.mktemp("idx") / "index.db"
    compile_sqlite_index(res.distros, db_file, built_at=res.loaded_at)
    st = SQLiteQueryStore(db_file)
    yield st
    st.close()


def test_prebuilt_supports_both_file_and_directory(fixtures_dir: Path, tmp_path: Path) -> None:
    cfg = ServerConfig(cache_dir=fixtures_dir, distros="rolling")
    loader = CacheSourceLoader(cfg, SchemaValidator())
    res = loader.load_all(force=True)

    single = tmp_path / "artifact_file"
    out_single = compile_sqlite_index(res.distros, single, built_at=res.loaded_at)
    assert out_single == single and single.is_file()
    s1 = SQLiteQueryStore(single)
    assert s1.distros == ["rolling"]
    s1.close()

    dir_target = tmp_path / "artifact_dir"
    dir_target.mkdir()
    out_dir = compile_sqlite_index(res.distros, dir_target, built_at=res.loaded_at)
    assert out_dir == dir_target / "index.db" and out_dir.is_file()
    s2 = SQLiteQueryStore(dir_target)
    assert s2.distros == ["rolling"]
    s2.close()


def test_search_packages_ranking_filters_and_enriched_fts(store: SQLiteQueryStore) -> None:
    r_slam = store.search_packages(query="lidar slam", limit=5)
    assert r_slam["distro"] == "rolling"
    assert r_slam["results"][0]["name"] == "slam_toolbox"
    assert r_slam["results"][0]["plugin_count"] == 0
    assert r_slam["total_matches"] >= 1

    r_pc = store.search_packages(query="PointCloud2 LaserScan", limit=5)
    assert {r["name"] for r in r_pc["results"][:3]} & {"sensor_msgs", "pointcloud_to_laserscan"}

    # Enriched BM25 finds packages via interface fields, launch summary args/nodes, and plugin descriptions
    assert any(r["name"] == "sensor_msgs" for r in store.search_packages(query="angle_increment intensities")["results"][:3])
    assert any(r["name"] == "nav2_bringup" for r in store.search_packages(query="turtlebot3_world amcl")["results"][:3])
    assert any(r["name"] == "nav2_planner" for r in store.search_packages(query="NavfnPlanner GlobalPlanner")["results"][:3])

    # Active tf2_ros beats deprecated legacy_tf_bridge
    r_tf2 = store.search_packages(query="tf2", limit=10)
    names = [r["name"] for r in r_tf2["results"]]
    assert "tf2_ros" in names
    if "legacy_tf_bridge" in names:
        assert names.index("tf2_ros") < names.index("legacy_tf_bridge")

    # Exclude deprecated
    r_no_dep = store.search_packages(query="tf bridge", exclude_deprecated=True)
    assert all(r["name"] != "legacy_tf_bridge" and not r["deprecated"] for r in r_no_dep["results"])

    # Empty query sorted by quality score
    r_empty = store.search_packages(query="", limit=50)
    assert r_empty["total_matches"] == 27
    scores = [r["score"] for r in r_empty["results"]]
    assert scores == sorted(scores, reverse=True)

    # All structured filters including has_plugins
    assert {r["name"] for r in store.search_packages(has_plugins=True, limit=20)["results"]} == {
        "diff_drive_controller",
        "image_proc",
        "mppi_experimental_controller",
        "nav2_planner",
    }
    assert all(r["plugin_count"] == 0 for r in store.search_packages(has_plugins=False, limit=50)["results"])
    assert all(r["released"] for r in store.search_packages(released_only=True, limit=50)["results"])
    assert all(r["build_type"] == "ament_python" for r in store.search_packages(build_type="ament_python")["results"])
    assert any(r["name"] == "apriltag_ros" for r in store.search_packages(license_filter="mit")["results"])
    assert {"nav2_planner", "slam_toolbox"}.issubset(
        {r["name"] for r in store.search_packages(maintainer="macenski", limit=20)["results"]}
    )
    assert any(r["name"] == "apriltag_ros" for r in store.search_packages(tag="FIDUCIAL")["results"])
    assert {r["name"] for r in store.search_packages(core_tier="ros_core", limit=20)["results"]} == {
        "rclcpp",
        "rclpy",
        "ros_core",
        "std_msgs",
    }
    assert {r["name"] for r in store.search_packages(has_actions=True, limit=20)["results"]} == {"nav2_msgs"}
    assert all(r["msg_count"] > 0 for r in store.search_packages(has_msgs=True, limit=20)["results"])
    assert all(r["msg_count"] == 0 for r in store.search_packages(has_msgs=False, limit=20)["results"])
    assert all(r["srv_count"] > 0 for r in store.search_packages(has_srvs=True, limit=20)["results"])
    assert all(r["launch_count"] > 0 for r in store.search_packages(has_launch=True, limit=20)["results"])

    # OR fallback when AND matches nothing
    r_or = store.search_packages(query="apriltag slam", limit=5)
    assert r_or["total_matches"] >= 2


def test_dependencies_bfs_depth_1_to_3(store: SQLiteQueryStore) -> None:
    d1 = store.get_package_dependencies("desktop_full", "rolling", direction="forward", depth=1)
    assert d1["reverse"] is None
    assert {x["name"] for x in d1["forward"]["ros"]} == {"desktop", "nav2_bringup", "slam_toolbox"}

    d3 = store.get_package_dependencies("desktop_full", "rolling", direction="forward", depth=3)
    by_name = {x["name"]: x["depth"] for x in d3["forward"]["ros"]}
    assert by_name["desktop"] == 1
    assert by_name["ros_base"] == 2
    assert by_name["ros_core"] == 3

    rev2 = store.get_package_dependencies("std_msgs", "rolling", direction="reverse", depth=2)
    assert rev2["forward"] is None
    rev_map = {x["name"]: x["depth"] for x in rev2["reverse"]["dependants"]}
    assert rev_map["rclcpp"] == 1
    assert rev_map["desktop"] == 2


def test_new_tools_interfaces_plugins_and_system_deps(store: SQLiteQueryStore) -> None:
    # Interface content search + include_content toggle + get_interface_details
    res_split = store.search_interfaces("navigate to pose", kind="action")
    assert res_split["results"][0]["name"] == "NavigateToPose"
    assert res_split["results"][0]["has_definition"] is True
    assert res_split["results"][0]["definition"] is None

    res_def = store.search_interfaces("angle_increment intensities", kind="msg", include_content=True)
    hit = next(r for r in res_def["results"] if r["name"] == "LaserScan")
    assert "angle_increment" in (hit["definition"] or "")
    assert hit["launch_summary"] is None

    res_launch = store.search_interfaces("autostart", kind="launch", include_content=True)
    lhit = next(r for r in res_launch["results"] if r["name"] == "navigation_launch")
    assert lhit["has_summary"] is True and lhit["launch_summary"]["format"] == "python"

    det = store.get_interface_details("sensor_msgs", "msg/LaserScan.msg", "rolling")
    assert det["kind"] == "msg" and "angle_increment" in (det["definition"] or "")
    assert det["launch_summary"] is None

    # search_plugins
    pl_all = store.search_plugins(distro="rolling", limit=20)
    assert pl_all["total_matches"] == 4
    pl_base = store.search_plugins(base_class_type="nav2_core", distro="rolling")
    assert {r["package"] for r in pl_base["results"]} == {"mppi_experimental_controller", "nav2_planner"}
    pl_q = store.search_plugins(query="Dijkstra costmaps", distro="rolling")
    assert pl_q["results"][0]["package"] == "nav2_planner"
    pl_pkg = store.search_plugins(package="diff_drive_controller", distro="rolling")
    assert len(pl_pkg["results"]) == 1
    assert pl_pkg["results"][0]["name"] == "diff_drive_controller::DiffDriveController"

    # search_system_dependencies & get_system_dependency
    sd_all = store.search_system_dependencies(distro="rolling", limit=20)
    assert sd_all["has_rosdep"] is True and sd_all["total_matches"] == 8
    sd_used = store.search_system_dependencies(used_only=True, distro="rolling", limit=20)
    assert all(r["dependants_count"] > 0 for r in sd_used["results"])
    sd_pip = store.search_system_dependencies(installer="pip", distro="rolling")
    assert {r["key"] for r in sd_pip["results"]} == {"python3-numpy", "wildcard_only_dep"}
    sd_jammy = store.search_system_dependencies(os_name="ubuntu", os_version="jammy", distro="rolling")
    assert any(r["key"] == "behaviortree_cpp_v3" for r in sd_jammy["results"])
    sd_noble = store.search_system_dependencies(os_name="ubuntu", os_version="noble", distro="rolling")
    assert all(r["key"] != "behaviortree_cpp_v3" for r in sd_noble["results"])

    sd_iron = store.search_system_dependencies(query="eigen", distro="iron")
    assert sd_iron["has_rosdep"] is False and sd_iron["total_matches"] == 0 and sd_iron["results"] == []

    g_bt_noble = store.get_system_dependency("behaviortree_cpp_v3", os_name="ubuntu", os_version="noble", distro="rolling")
    assert g_bt_noble["resolved"] == {"ubuntu": {"noble": None}}
    g_wild = store.get_system_dependency("wildcard_only_dep", os_name="ubuntu", os_version="noble", distro="rolling")
    assert "some-py-pkg" in str(g_wild["resolved"])

    # Repo search & failed repo / release_failures lookup & compare
    sr = store.search_repos(query="navigation", released_only=True)
    assert sr["results"][0]["name"] == "navigation2"
    assert sr["results"][0]["packages_count"] == 5
    assert sr["results"][0]["release_failure_count"] == 0
    sr_tf = store.search_repos(query="tf_tools", distro="rolling")
    assert any(r["name"] == "tf_tools" and r["failed"] is False and r["release_failure_count"] == 1 for r in sr_tf["results"])
    gr_fail = store.get_repo("broken_upstream_driver", "rolling")
    assert gr_fail["failed_info"]["permanent"] is True
    assert gr_fail["release_failures"] == {}
    gr_rel = store.get_repo("broken_release_repo", "rolling")
    assert gr_rel["failed_info"] is None
    assert gr_rel["release_failures"]["broken_release_pkg"]["tag"] is None
    assert gr_rel["release_failures"]["broken_release_pkg"]["permanent"] is False
    pkg_ltb = store.get_package("legacy_tf_bridge", "rolling")
    assert pkg_ltb["release_failure"] is not None
    assert pkg_ltb["release_failure"]["permanent"] is True
    cmp_res = store.compare_package_distros("legacy_tf_bridge")
    assert cmp_res["distros"]["humble"]["is_deprecated"] is False
    assert cmp_res["distros"]["rolling"]["is_deprecated"] is True
    assert cmp_res["distros"]["noetic"]["present"] is False

    # Validation / NotFound errors
    for fn in (
        lambda: store.search_packages(limit=0),
        lambda: store.search_packages(limit=101),
        lambda: store.search_packages(offset=-1),
        lambda: store.search_repos(limit=0),
        lambda: store.search_repos(offset=-1),
        lambda: store.search_interfaces("", limit=101),
        lambda: store.search_interfaces("", offset=-1),
        lambda: store.search_interfaces("LaserScan", kind="topic"),
        lambda: store.search_plugins(limit=0),
        lambda: store.search_plugins(offset=-1),
        lambda: store.search_system_dependencies(limit=101),
        lambda: store.search_system_dependencies(offset=-1),
        lambda: store.get_package_dependencies("rclcpp", direction="sideways"),
        lambda: store.get_package_dependencies("rclcpp", depth=4),
        lambda: store.get_package_dependencies("rclcpp", limit=0),
        lambda: store.get_package_dependencies("rclcpp", limit=501),
        lambda: store.get_package_dependencies("rclcpp", offset=-1),
        lambda: store.get_system_dependency("eigen", distro="rolling", dependants_limit=0),
        lambda: store.get_system_dependency("eigen", distro="rolling", dependants_limit=501),
        lambda: store.get_system_dependency("eigen", distro="rolling", dependants_offset=-1),
    ):
        with pytest.raises(InvalidArgumentError):
            fn()

    for fn in (
        lambda: store.get_package("does_not_exist"),
        lambda: store.get_package("rclcpp", distro="unknown_distro"),
        lambda: store.get_repo("does_not_exist"),
        lambda: store.compare_package_distros("does_not_exist"),
        lambda: store.get_interface_details("sensor_msgs", "msg/NoSuch.msg"),
        lambda: store.get_system_dependency("nonexistent_key", distro="rolling"),
        lambda: store.get_system_dependency("eigen", distro="iron"),
    ):
        with pytest.raises(NotFoundError):
            fn()


def test_stateless_offset_pagination_all_paginated_tools(store: SQLiteQueryStore) -> None:
    # 1. search_packages
    full_pkgs = store.search_packages(query="", distro="rolling", limit=100, offset=0)
    paged_pkgs: list[str] = []
    offset: int | None = 0
    while offset is not None:
        page = store.search_packages(query="", distro="rolling", limit=6, offset=offset)
        assert page["offset"] == offset and page["limit"] == 6
        assert page["total_matches"] == full_pkgs["total_matches"]
        paged_pkgs.extend(r["name"] for r in page["results"])
        offset = page["next_offset"] if page["has_more"] else None
    assert paged_pkgs == [r["name"] for r in full_pkgs["results"]]

    # 2. search_repos
    full_repos = store.search_repos(query="", distro="rolling", limit=100, offset=0)
    paged_repos: list[str] = []
    offset = 0
    while offset is not None:
        page = store.search_repos(query="", distro="rolling", limit=5, offset=offset)
        paged_repos.extend(r["name"] for r in page["results"])
        offset = page["next_offset"] if page["has_more"] else None
    assert paged_repos == [r["name"] for r in full_repos["results"]]

    # 3. search_interfaces
    full_ifaces = store.search_interfaces(distro="rolling", limit=100, offset=0)
    paged_ifaces: list[tuple[str, str, str]] = []
    offset = 0
    while offset is not None:
        page = store.search_interfaces(query="", distro="rolling", limit=5, offset=offset)
        paged_ifaces.extend((r["package"], r["kind"], r["path"]) for r in page["results"])
        offset = page["next_offset"] if page["has_more"] else None
    assert paged_ifaces == [(r["package"], r["kind"], r["path"]) for r in full_ifaces["results"]]

    # 4. search_plugins
    full_plugs = store.search_plugins(distro="rolling", limit=100, offset=0)
    paged_plugs: list[tuple[str, str, str, str]] = []
    offset = 0
    while offset is not None:
        page = store.search_plugins(distro="rolling", limit=2, offset=offset)
        paged_plugs.extend((r["package"], r["xml_path"], r["name"], r["type"]) for r in page["results"])
        offset = page["next_offset"] if page["has_more"] else None
    assert paged_plugs == [(r["package"], r["xml_path"], r["name"], r["type"]) for r in full_plugs["results"]]

    # 5. search_system_dependencies
    full_sd = store.search_system_dependencies(distro="rolling", limit=100, offset=0)
    paged_sd: list[str] = []
    offset = 0
    while offset is not None:
        page = store.search_system_dependencies(distro="rolling", limit=3, offset=offset)
        paged_sd.extend(r["key"] for r in page["results"])
        offset = page["next_offset"] if page["has_more"] else None
    assert paged_sd == [r["key"] for r in full_sd["results"]]

    # 6. get_package_dependencies forward & reverse
    full_fwd = store.get_package_dependencies("desktop_full", "rolling", direction="forward", depth=2, limit=100, offset=0)
    paged_fwd: list[str] = []
    offset = 0
    while offset is not None:
        page = store.get_package_dependencies("desktop_full", "rolling", direction="forward", depth=2, limit=3, offset=offset)
        paged_fwd.extend(d["name"] for d in page["forward"]["ros"])
        offset = page["forward"]["next_offset"] if page["forward"]["has_more"] else None
    assert paged_fwd == [d["name"] for d in full_fwd["forward"]["ros"]]

    full_rev = store.get_package_dependencies("std_msgs", "rolling", direction="reverse", depth=2, limit=100, offset=0)
    paged_rev: list[str] = []
    offset = 0
    while offset is not None:
        page = store.get_package_dependencies("std_msgs", "rolling", direction="reverse", depth=2, limit=4, offset=offset)
        paged_rev.extend(d["name"] for d in page["reverse"]["dependants"])
        offset = page["reverse"]["next_offset"] if page["reverse"]["has_more"] else None
    assert paged_rev == [d["name"] for d in full_rev["reverse"]["dependants"]]

    # 7. get_system_dependency dependants pagination
    dep_page = store.get_system_dependency("libopencv-dev", distro="rolling", dependants_limit=1, dependants_offset=0)
    assert dep_page["dependants"]["total_dependants"] == 1
    assert dep_page["dependants"]["packages"] == ["image_proc"]
    dep_past = store.get_system_dependency("libopencv-dev", distro="rolling", dependants_limit=10, dependants_offset=50)
    assert dep_past["dependants"]["packages"] == [] and dep_past["dependants"]["has_more"] is False
