"""Tests for SQLite FTS5 compilation, prebuilt artifacts, search ranking, filters, and BFS graph."""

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

    # 1. Single file target
    single = tmp_path / "artifact_file"
    out_single = compile_sqlite_index(res.distros, single, built_at=res.loaded_at)
    assert out_single == single and single.is_file()
    s1 = SQLiteQueryStore(single)
    assert s1.distros == ["rolling"]
    s1.close()

    # 2. Existing directory target -> writes index.db inside it
    dir_target = tmp_path / "artifact_dir"
    dir_target.mkdir()
    out_dir = compile_sqlite_index(res.distros, dir_target, built_at=res.loaded_at)
    assert out_dir == dir_target / "index.db" and out_dir.is_file()
    s2 = SQLiteQueryStore(dir_target)
    assert s2.distros == ["rolling"]
    s2.close()


def test_search_packages_ranking_filters_and_deprecation(store: SQLiteQueryStore) -> None:
    # Lidar SLAM -> slam_toolbox #1
    r_slam = store.search_packages(query="lidar slam", limit=5)
    assert r_slam["distro"] == "rolling"
    assert r_slam["results"][0]["name"] == "slam_toolbox"
    assert r_slam["total_matches"] >= 1

    # CamelCase / identifier search
    r_pc = store.search_packages(query="PointCloud2 LaserScan", limit=5)
    assert {r["name"] for r in r_pc["results"][:3]} & {"sensor_msgs", "pointcloud_to_laserscan"}

    # Active tf2_ros beats deprecated legacy_tf_bridge
    r_tf2 = store.search_packages(query="tf2", limit=10)
    names = [r["name"] for r in r_tf2["results"]]
    assert "tf2_ros" in names
    if "legacy_tf_bridge" in names:
        assert names.index("tf2_ros") < names.index("legacy_tf_bridge")

    # Exclude deprecated
    r_no_dep = store.search_packages(query="tf bridge", exclude_deprecated=True)
    assert all(r["name"] != "legacy_tf_bridge" and not r["deprecated"] for r in r_no_dep["results"])

    # Empty query sorted by quality score (ties broken alphabetically)
    r_empty = store.search_packages(query="", limit=50)
    assert r_empty["total_matches"] == 27
    scores = [r["score"] for r in r_empty["results"]]
    assert scores == sorted(scores, reverse=True)

    # All structured filters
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


def test_interfaces_repos_and_compare_errors(store: SQLiteQueryStore) -> None:
    # Split CamelCase interface search
    res_split = store.search_interfaces("navigate to pose", kind="action")
    assert res_split["results"][0]["name"] == "NavigateToPose"
    assert res_split["results"][0]["package"] == "nav2_msgs"

    # Repo search & failed repo lookup
    sr = store.search_repos(query="navigation", released_only=True)
    assert sr["results"][0]["name"] == "navigation2"
    assert sr["results"][0]["packages_count"] == 5

    gr_fail = store.get_repo("broken_upstream_driver", "rolling")
    assert gr_fail["failed_info"]["permanent"] is True

    # Compare across distros
    cmp_res = store.compare_package_distros("legacy_tf_bridge")
    assert cmp_res["distros"]["humble"]["is_deprecated"] is False
    assert cmp_res["distros"]["rolling"]["is_deprecated"] is True
    assert cmp_res["distros"]["noetic"]["present"] is False

    # Validation / NotFound errors
    with pytest.raises(InvalidArgumentError):
        store.search_packages(limit=0)
    with pytest.raises(InvalidArgumentError):
        store.search_packages(limit=101)
    with pytest.raises(InvalidArgumentError):
        store.search_packages(offset=-1)
    with pytest.raises(InvalidArgumentError):
        store.search_repos(limit=0)
    with pytest.raises(InvalidArgumentError):
        store.search_repos(offset=-1)
    with pytest.raises(InvalidArgumentError):
        store.search_interfaces("", limit=101)
    with pytest.raises(InvalidArgumentError):
        store.search_interfaces("", offset=-1)
    with pytest.raises(InvalidArgumentError):
        store.get_package_dependencies("rclcpp", direction="sideways")
    with pytest.raises(InvalidArgumentError):
        store.get_package_dependencies("rclcpp", depth=4)
    with pytest.raises(InvalidArgumentError):
        store.get_package_dependencies("rclcpp", limit=0)
    with pytest.raises(InvalidArgumentError):
        store.get_package_dependencies("rclcpp", limit=501)
    with pytest.raises(InvalidArgumentError):
        store.get_package_dependencies("rclcpp", offset=-1)
    with pytest.raises(InvalidArgumentError):
        store.search_interfaces("LaserScan", kind="topic")
    with pytest.raises(NotFoundError):
        store.get_package("does_not_exist")
    with pytest.raises(NotFoundError):
        store.get_package("rclcpp", distro="unknown_distro")
    with pytest.raises(NotFoundError):
        store.get_repo("does_not_exist")
    with pytest.raises(NotFoundError):
        store.compare_package_distros("does_not_exist")


def test_stateless_offset_pagination_all_four_list_tools(store: SQLiteQueryStore) -> None:
    # 1. search_packages full enumeration with zero duplicates/gaps
    full_pkgs = store.search_packages(query="", distro="rolling", limit=100, offset=0)
    assert full_pkgs["offset"] == 0 and full_pkgs["limit"] == 100
    assert full_pkgs["has_more"] is False and full_pkgs["next_offset"] is None
    paged_pkgs: list[str] = []
    offset: int | None = 0
    while offset is not None:
        page = store.search_packages(query="", distro="rolling", limit=6, offset=offset)
        assert page["offset"] == offset and page["limit"] == 6
        assert page["total_matches"] == full_pkgs["total_matches"]
        paged_pkgs.extend(r["name"] for r in page["results"])
        if page["has_more"]:
            assert page["next_offset"] == offset + len(page["results"])
            offset = page["next_offset"]
        else:
            assert page["next_offset"] is None
            offset = None
    assert paged_pkgs == [r["name"] for r in full_pkgs["results"]]
    assert len(set(paged_pkgs)) == full_pkgs["total_matches"]

    # Non-empty query pagination consistency + out-of-range offset
    nav_all = store.search_packages(query="nav2", distro="rolling", limit=20, offset=0)
    nav_p1 = store.search_packages(query="nav2", distro="rolling", limit=2, offset=0)
    nav_p2 = store.search_packages(query="nav2", distro="rolling", limit=2, offset=2)
    assert [r["name"] for r in nav_p1["results"]] + [r["name"] for r in nav_p2["results"]] == [
        r["name"] for r in nav_all["results"][: len(nav_p1["results"]) + len(nav_p2["results"])]
    ]
    past_pkgs = store.search_packages(query="", distro="rolling", limit=10, offset=999)
    assert past_pkgs["results"] == [] and past_pkgs["has_more"] is False and past_pkgs["next_offset"] is None

    # 2. search_repos full enumeration
    full_repos = store.search_repos(query="", distro="rolling", limit=100, offset=0)
    paged_repos: list[str] = []
    offset = 0
    while offset is not None:
        page = store.search_repos(query="", distro="rolling", limit=5, offset=offset)
        assert page["offset"] == offset and page["limit"] == 5
        assert page["total_matches"] == full_repos["total_matches"]
        paged_repos.extend(r["name"] for r in page["results"])
        offset = page["next_offset"] if page["has_more"] else None
    assert paged_repos == [r["name"] for r in full_repos["results"]]
    past_repos = store.search_repos(query="", distro="rolling", limit=5, offset=999)
    assert past_repos["results"] == [] and past_repos["has_more"] is False and past_repos["next_offset"] is None

    # 3. search_interfaces empty-query enumeration with deterministic (score DESC, package ASC, kind ASC, path ASC)
    full_ifaces = store.search_interfaces(distro="rolling", limit=100, offset=0)
    assert full_ifaces["query"] == "" and full_ifaces["total_matches"] > 5
    paged_ifaces: list[tuple[str, str, str]] = []
    offset = 0
    while offset is not None:
        page = store.search_interfaces(query="", distro="rolling", limit=4, offset=offset)
        assert page["offset"] == offset and page["limit"] == 4
        assert page["total_matches"] == full_ifaces["total_matches"]
        paged_ifaces.extend((r["package"], r["kind"], r["path"]) for r in page["results"])
        offset = page["next_offset"] if page["has_more"] else None
    assert paged_ifaces == [(r["package"], r["kind"], r["path"]) for r in full_ifaces["results"]]
    assert len(set(paged_ifaces)) == full_ifaces["total_matches"]
    past_ifaces = store.search_interfaces(query="", distro="rolling", limit=5, offset=999)
    assert past_ifaces["results"] == [] and past_ifaces["has_more"] is False and past_ifaces["next_offset"] is None

    # 4. get_package_dependencies forward & reverse pagination
    full_fwd = store.get_package_dependencies("desktop_full", "rolling", direction="forward", depth=2, limit=100, offset=0)
    assert full_fwd["offset"] == 0 and full_fwd["limit"] == 100
    assert full_fwd["forward"]["total_ros"] == len(full_fwd["forward"]["ros"])
    paged_fwd: list[str] = []
    offset = 0
    while offset is not None:
        page = store.get_package_dependencies(
            "desktop_full", "rolling", direction="forward", depth=2, limit=3, offset=offset
        )
        assert page["offset"] == offset and page["limit"] == 3
        assert page["forward"]["total_ros"] == full_fwd["forward"]["total_ros"]
        paged_fwd.extend(d["name"] for d in page["forward"]["ros"])
        offset = page["forward"]["next_offset"] if page["forward"]["has_more"] else None
    assert paged_fwd == [d["name"] for d in full_fwd["forward"]["ros"]]

    full_rev = store.get_package_dependencies("std_msgs", "rolling", direction="reverse", depth=2, limit=100, offset=0)
    assert full_rev["reverse"]["total_dependants"] == len(full_rev["reverse"]["dependants"])
    paged_rev: list[str] = []
    offset = 0
    while offset is not None:
        page = store.get_package_dependencies(
            "std_msgs", "rolling", direction="reverse", depth=2, limit=4, offset=offset
        )
        assert page["offset"] == offset and page["limit"] == 4
        assert page["reverse"]["total_dependants"] == full_rev["reverse"]["total_dependants"]
        paged_rev.extend(d["name"] for d in page["reverse"]["dependants"])
        offset = page["reverse"]["next_offset"] if page["reverse"]["has_more"] else None
    assert paged_rev == [d["name"] for d in full_rev["reverse"]["dependants"]]

    past_deps = store.get_package_dependencies("std_msgs", "rolling", direction="both", depth=2, limit=10, offset=999)
    assert past_deps["forward"]["ros"] == [] and past_deps["forward"]["has_more"] is False
    assert past_deps["reverse"]["dependants"] == [] and past_deps["reverse"]["has_more"] is False
