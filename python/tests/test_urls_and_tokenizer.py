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

"""Tests for deterministic URL synthesis, index URL derivation, and ROS identifier tokenization."""

from __future__ import annotations

from rosdistro_mcp.config import (
    derive_extended_cache_url,
    infer_distribution_type,
    is_format3_json_path,
    resolve_default_distro,
    resolve_relative_url,
)
from rosdistro_mcp.tokenizer import build_fts_queries, expand_word, tokenize_for_index
from rosdistro_mcp.urls import (
    clean_repo_uri,
    infer_doc_filename,
    make_file_urls,
    short_iface_name,
    synthesize_urls,
)


def test_clean_repo_uri_variants() -> None:
    assert clean_repo_uri("https://github.com/ros2/rclcpp.git") == "https://github.com/ros2/rclcpp"
    assert clean_repo_uri("https://github.com/ros2/rclcpp/") == "https://github.com/ros2/rclcpp"
    assert clean_repo_uri("git@github.com:ros2/rclcpp.git") == "https://github.com/ros2/rclcpp"
    assert clean_repo_uri("ssh://git@gitlab.com/org/sub/repo.git") == "https://gitlab.com/org/sub/repo"
    assert clean_repo_uri("git://bitbucket.org/team/pkg.git") == "https://bitbucket.org/team/pkg"


def test_synthesize_urls_hosts_and_ros_versions() -> None:
    gh = synthesize_urls(
        "https://github.com/ros-navigation/navigation2.git",
        "git",
        "main",
        "abc123",
        "nav2_planner",
        "rolling",
        "nav2_planner",
        "ros2",
    )
    assert gh.repo_browse_uri == "https://github.com/ros-navigation/navigation2/tree/main"
    assert gh.repo_raw_uri == "https://raw.githubusercontent.com/ros-navigation/navigation2/abc123"
    assert gh.pkg_browse_uri == "https://github.com/ros-navigation/navigation2/tree/main/nav2_planner"
    assert gh.pkg_raw_uri == "https://raw.githubusercontent.com/ros-navigation/navigation2/abc123/nav2_planner"
    assert gh.docs_uri == "https://docs.ros.org/en/rolling/p/nav2_planner/"

    gl = synthesize_urls(
        "https://gitlab.com/ros-perception/apriltag_ros.git",
        "git",
        "humble",
        "deadbeef",
        "",
        "humble",
        "apriltag_ros",
        "ros2",
    )
    assert gl.pkg_browse_uri == "https://gitlab.com/ros-perception/apriltag_ros/-/tree/humble"
    assert gl.pkg_raw_uri == "https://gitlab.com/ros-perception/apriltag_ros/-/raw/deadbeef"

    bb = synthesize_urls(
        "https://bitbucket.org/ros-utils/fmt1_bridge_utils.git",
        "git",
        "main",
        "cafebabe",
        "",
        "noetic",
        "fmt1_bridge_utils",
        "ros1",
    )
    assert bb.pkg_browse_uri == "https://bitbucket.org/ros-utils/fmt1_bridge_utils/src/main"
    assert bb.pkg_raw_uri == "https://bitbucket.org/ros-utils/fmt1_bridge_utils/raw/cafebabe"
    assert bb.docs_uri == "https://docs.ros.org/en/noetic/api/fmt1_bridge_utils/html/"

    other = synthesize_urls(
        "https://code.example.org/robotics/custom_pkg.git",
        "git",
        "main",
        "1234",
        "subpkg",
        "rolling",
        "custom_pkg",
        "ros2",
    )
    assert other.repo_browse_uri == "https://code.example.org/robotics/custom_pkg"
    assert other.pkg_browse_uri == "https://code.example.org/robotics/custom_pkg"
    assert other.repo_raw_uri is None
    assert other.pkg_raw_uri is None
    b, r = make_file_urls(other.pkg_browse_uri, other.pkg_raw_uri, other.is_standard_host, "msg/Foo.msg")
    assert b == "https://code.example.org/robotics/custom_pkg"
    assert r is None


def test_doc_filename_and_iface_short_names() -> None:
    assert infer_doc_filename("readme", "# Title\nHello", "package") == "README.md"
    assert infer_doc_filename("readme", ".. note::\n   RST", "repo_root") == "README.rst"
    assert infer_doc_filename("readme", "# Markdown lookalike", "repo_root", "README.rst") == "README.rst"
    assert infer_doc_filename("contributing", "# Contributing", "repo_root") == "CONTRIBUTING.md"
    assert infer_doc_filename("contributing", "See `link`_ for details\n", "repo_root") == "CONTRIBUTING.rst"
    assert infer_doc_filename("contributing", "# Contributing", "repo_root", "CONTRIBUTING.rst") == "CONTRIBUTING.rst"
    assert infer_doc_filename("changelog", "1.0.0", "package") == "CHANGELOG.rst"

    assert short_iface_name("msg", "msg/LaserScan.msg") == "LaserScan"
    assert short_iface_name("srv", "srv/ClearEntireCostmap.srv") == "ClearEntireCostmap"
    assert short_iface_name("action", "action/NavigateToPose.action") == "NavigateToPose"
    assert short_iface_name("launch", "launch/navigation_launch.py") == "navigation_launch"
    assert short_iface_name("launch", "launch/tag_36h11.launch.yml") == "tag_36h11"
    assert short_iface_name("launch", "launch/demo.launch.xml") == "demo"
    assert short_iface_name("launch", "launch/old.launch") == "old"


def test_index_url_derivation_and_default_distro() -> None:
    assert derive_extended_cache_url("jazzy-cache.yaml.gz") == "jazzy-extended-cache.json.gz"
    assert derive_extended_cache_url("jazzy-cache.yaml?token=abc") == "jazzy-extended-cache.json?token=abc"
    assert derive_extended_cache_url("custom.yaml.gz?v=1") == "custom-extended.json.gz?v=1"
    assert derive_extended_cache_url("custom.yaml") == "custom-extended.json"
    assert derive_extended_cache_url("raw_cache?x=1") == "raw_cache-extended?x=1"

    assert is_format3_json_path("rolling-extended-cache.json") is True
    assert is_format3_json_path("rolling-extended-cache.json.gz?token=1") is True
    assert is_format3_json_path("rolling-extended-cache.json.zst") is False
    assert is_format3_json_path("rolling-extended-cache.yaml.gz") is False
    assert is_format3_json_path("rolling-extended-cache.yaml") is False

    assert (
        resolve_relative_url("https://example.org/rosdistro/index-v4.yaml?ref=main", "jazzy-extended-cache.json.gz")
        == "https://example.org/rosdistro/jazzy-extended-cache.json.gz?ref=main"
    )
    assert resolve_default_distro(["humble", "jazzy", "rolling"]) == "rolling"
    assert resolve_default_distro(["humble", "jazzy"]) == "jazzy"
    assert resolve_default_distro(["alpha", "beta"]) == "alpha"
    assert infer_distribution_type("noetic") == "ros1"
    assert infer_distribution_type("jazzy") == "ros2"


def test_tokenizer_and_safe_fts_queries() -> None:
    assert set(expand_word("PointCloud2")) >= {"pointcloud2", "pointcloud", "point", "cloud", "2"}
    assert set(expand_word("LaserScan")) >= {"laserscan", "laser", "scan"}
    assert set(expand_word("NavigateToPose")) >= {"navigatetopose", "navigate", "to", "pose"}

    indexed = tokenize_for_index("nav2_bt_navigator PointCloud2 msg/LaserScan.msg nav2_core::GlobalPlanner")
    for expected in (
        "nav2",
        "bt",
        "navigator",
        "pointcloud2",
        "point",
        "cloud",
        "laserscan",
        "laser",
        "scan",
        "core",
        "global",
        "planner",
        "globalplanner",
    ):
        assert expected in indexed

    for weird in ['"quoted" -not:this (a OR b) c++', "std_msgs/Header", "nav2_core::GlobalPlanner", "PointCloud2 LaserScan", "tf2"]:
        and_q, or_q = build_fts_queries(weird)
        assert and_q is not None and or_q is not None
        assert ":" not in and_q

    assert build_fts_queries("   !!! ---   ") == (None, None)
