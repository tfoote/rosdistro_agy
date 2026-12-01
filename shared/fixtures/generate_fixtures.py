#!/usr/bin/env python3
"""Generate deterministic offline V3 extended cache fixtures, negative fixtures,
and catkin_pkg-derived golden_expected.json for cross-implementation conformance.
"""

import copy
import gzip
import json
import os
import re
from pathlib import Path
from urllib.parse import urlparse

import yaml
from catkin_pkg.package import parse_package_string
from jsonschema import Draft202012Validator

FIXTURES_DIR = Path(__file__).resolve().parent
INVALID_DIR = FIXTURES_DIR / "invalid"
SCHEMA_PATH = FIXTURES_DIR.parent / "rosdistro_cache_3.schema.json"


class CacheYamlDumper(yaml.SafeDumper):
    """Matches rosdistro's CacheYamlDumper (allows long-string YAML &/* aliases)."""

    yaml_alias_min_length = 300

    def __init__(self, *args, **kwargs):
        kwargs["width"] = 10000
        kwargs["allow_unicode"] = True
        super().__init__(*args, **kwargs)

    def ignore_aliases(self, content):
        return not (isinstance(content, str) and len(content) > self.yaml_alias_min_length)

    def represent_mapping(self, tag, mapping, flow_style=False):
        if any(x in mapping for x in ("source", "release", "doc")):
            flow_style = True
        return super().represent_mapping(tag, mapping, flow_style)


def make_cache_config():
    return {
        "release_package_resources": {
            "package.xml": {"enabled": True},
            "README.md": {"enabled": True, "max_lines": 100},
            "CHANGELOG.rst": {"enabled": True, "max_lines": 100},
        },
        "source_package_resources": {
            "package.xml": {"enabled": True},
            "README.md": {"enabled": True, "max_lines": 100},
            "CHANGELOG.rst": {"enabled": True, "max_lines": 100},
            "launch_files": {"enabled": True},
            "msg_files": {"enabled": True},
            "srv_files": {"enabled": True},
            "action_files": {"enabled": True},
        },
        "source_repo_metadata": {
            "stars": {"enabled": True},
            "description": {"enabled": True},
            "tags": {"enabled": True},
            "last_commit_time": {"enabled": True},
            "contributing": {"enabled": True, "max_lines": 100},
            "readme": {"enabled": True, "max_lines": 100},
        },
        "fallback_src_to_doc": True,
        "min_update_delta": 3600,
        "failure_retry_delta": None,
        "yaml_alias_min_length": 300,
        "limit": None,
    }


def make_pkg_xml_v2(
    name,
    version,
    description,
    licenses,
    maintainers,
    authors=None,
    urls=None,
    build_type="ament_cmake",
    deps=None,
    deprecated=None,
    plugins=None,
    padding_comment=False,
):
    parts = ['<?xml version="1.0"?>', '<package format="2">']
    parts.append(f"<name>{name}</name>")
    parts.append(f"<version>{version}</version>")
    parts.append(f"<description>{description}</description>")
    for m_name, m_email in maintainers:
        if m_email:
            parts.append(f'<maintainer email="{m_email}">{m_name}</maintainer>')
        else:
            parts.append(f"<maintainer>{m_name}</maintainer>")
    for a_name, a_email in (authors or []):
        if a_email:
            parts.append(f'<author email="{a_email}">{a_name}</author>')
        else:
            parts.append(f"<author>{a_name}</author>")
    for lic in licenses:
        parts.append(f"<license>{lic}</license>")
    for u_type, u_url in (urls or []):
        if u_type:
            parts.append(f'<url type="{u_type}">{u_url}</url>')
        else:
            parts.append(f"<url>{u_url}</url>")
    for tag, dep_list in (deps or {}).items():
        for dep in dep_list:
            parts.append(f"<{tag}>{dep}</{tag}>")
    parts.append("<export>")
    if build_type:
        parts.append(f"<build_type>{build_type}</build_type>")
    if deprecated is not None:
        if deprecated == "":
            parts.append("<deprecated/>")
        else:
            parts.append(f"<deprecated>{deprecated}</deprecated>")
    for p_tag, p_val in (plugins or []):
        parts.append(f'<{p_tag} plugin="{p_val}"/>')
    parts.append("</export>")
    parts.append("</package>")
    xml = "".join(parts)
    if padding_comment and len(xml) <= 320:
        # Keep XML well above yaml_alias_min_length (300) without XML comments (sanitize_xml strips comments)
        pass
    return xml


def make_slam_truncated_readme():
    lines = [
        "# slam_toolbox",
        "",
        "Lifelong 2D LiDAR SLAM and pose-graph optimization for ROS 2 robots.",
        "Supports synchronous, asynchronous, localization, and lifelong mapping modes using LaserScan data.",
        "",
        "## Features",
    ]
    for i in range(1, 94):
        lines.append(f"- Slam Toolbox configuration and tuning parameter #{i:02d}: map_update_interval and loop_search_maximum_distance")
    assert len(lines) == 99
    lines.append("Truncated content at 100 of 185 lines")
    return "\n".join(lines)


def make_long_readme(title, body):
    text = f"# {title}\n\n{body}\n\n" + (
        "## Usage\n\nLaunch or compose this package inside your ROS 2 workspace with colcon build "
        "and inspect available topics, services, actions, and parameters using standard ros2 CLI tools.\n\n"
        "## Architecture\n\nDesigned for modular composition, deterministic lifecycle transitions, and clean "
        "interoperability across standard ROS 2 interfaces and message schemas.\n"
    )
    assert len(text) > 300
    return text


def build_distro_cache(distro, ver_bump, dist_meta):
    is_humble = distro == "humble"
    is_rolling = distro == "rolling"

    branch = "main" if is_rolling else distro
    sha_prefix = {"humble": "11111111", "jazzy": "22222222", "rolling": "33333333"}[distro]

    def sha(tag):
        return (sha_prefix + tag.encode().hex()).ljust(40, "a")[:40]

    def ver(base):
        parts = [int(x) for x in base.split(".")]
        parts[1] += ver_bump
        return ".".join(str(x) for x in parts)

    # Shared package.xml + README strings (>300 chars) to exercise YAML &/* aliases
    nav_urls = [("website", "https://navigation.ros.org"), ("repository", "https://github.com/ros-navigation/navigation2")]
    std_maint = [("ROS Maintainers", "maintainers@ros.org")]
    nav_maint = [("Steve Macenski", "stevenmacenski@gmail.com")]

    # 1. variants
    ros_core_xml = make_pkg_xml_v2(
        "ros_core", ver("0.10.0"),
        "A metapackage to aggregate the packages required to use publish / subscribe, services, launch files, and other core ROS concepts.",
        ["Apache-2.0"], std_maint,
        deps={"buildtool_depend": ["ament_cmake"], "exec_depend": ["rclcpp", "rclpy", "std_msgs"]},
    )
    ros_base_xml = make_pkg_xml_v2(
        "ros_base", ver("0.10.0"),
        "A metapackage which extends ros_core and includes other basic non-robot tools like action libraries and dynamic reconfigure.",
        ["Apache-2.0"], std_maint,
        deps={"buildtool_depend": ["ament_cmake"], "exec_depend": ["ros_core", "geometry_msgs", "sensor_msgs"]},
    )
    desktop_xml = make_pkg_xml_v2(
        "desktop", ver("0.10.0"),
        "A metapackage to aggregate several packages on top of ros_base including perception and navigation messaging.",
        ["Apache-2.0"], std_maint,
        deps={"buildtool_depend": ["ament_cmake"], "exec_depend": ["ros_base", "image_proc", "nav_msgs", "tf2_ros"]},
    )
    desktop_full_xml = make_pkg_xml_v2(
        "desktop_full", ver("0.10.0"),
        "A metapackage to aggregate full desktop navigation and SLAM capabilities on top of desktop for simulation and mobile robots.",
        ["Apache-2.0"], std_maint,
        deps={"buildtool_depend": ["ament_cmake"], "exec_depend": ["desktop", "nav2_bringup", "slam_toolbox"]},
    )

    # 2. rclcpp (format 3 with conditions!)
    rclcpp_xml = (
        '<?xml version="1.0"?><package format="3">'
        "<name>rclcpp</name>"
        f"<version>{ver('21.0.0')}</version>"
        "<description>The ROS client library in C++ providing nodes, publishers, subscribers, timers, services, and actions for ROS 2 applications.</description>"
        '<maintainer email="rclcpp@ros.org">ROS 2 Core Team</maintainer>'
        '<author email="william@osrfoundation.org">William Woodall</author>'
        "<license>Apache-2.0</license>"
        '<url type="website">https://docs.ros.org/en/rolling/p/rclcpp/</url>'
        "<buildtool_depend>ament_cmake</buildtool_depend>"
        '<depend condition="$ROS_VERSION == 2">std_msgs</depend>'
        '<depend condition="$ROS_VERSION == 1">roscpp_legacy_skip</depend>'
        "<build_depend>spdlog</build_depend>"
        "<exec_depend>libyaml-dev</exec_depend>"
        "<test_depend>ament_lint_auto</test_depend>"
        "<export><build_type>ament_cmake</build_type></export>"
        "</package>"
    )
    rclcpp_readme = make_long_readme("rclcpp", "ROS 2 C++ Client Library (`rclcpp`) for composing high-performance nodes, executors, timers, and services.")

    # 3. rclpy (format 3 with python condition)
    rclpy_xml = (
        '<?xml version="1.0"?><package format="3">'
        "<name>rclpy</name>"
        f"<version>{ver('5.0.0')}</version>"
        "<description>Package containing the Python client library for ROS 2 nodes, executors, parameters, and asynchronous actions.</description>"
        '<maintainer email="rclpy@ros.org">ROS 2 Core Team</maintainer>'
        "<license>Apache-2.0</license>"
        "<buildtool_depend>ament_python</buildtool_depend>"
        "<exec_depend>std_msgs</exec_depend>"
        '<exec_depend condition="$ROS_PYTHON_VERSION == 3">python3-numpy</exec_depend>'
        '<exec_depend condition="$ROS_PYTHON_VERSION == 2">python-enum34</exec_depend>'
        "<exec_depend>python3-yaml</exec_depend>"
        "<export><build_type>ament_python</build_type></export>"
        "</package>"
    )
    rclpy_readme = make_long_readme("rclpy", "ROS 2 Python Client Library (`rclpy`) enabling rapid prototyping of nodes, services, and actions in Python 3.")

    # 4. common_interfaces
    std_msgs_xml = make_pkg_xml_v2(
        "std_msgs", ver("4.2.0"),
        "A package containing standard primitive message definitions including headers, strings, booleans, and numeric arrays.",
        ["Apache-2.0"], std_maint,
        deps={"buildtool_depend": ["ament_cmake"], "build_depend": ["rosidl_default_generators"], "exec_depend": ["rosidl_default_runtime"]},
    )
    geometry_msgs_xml = make_pkg_xml_v2(
        "geometry_msgs", ver("4.2.0"),
        "A package containing messages for common geometric primitives such as points, vectors, poses, twists, and transforms.",
        ["Apache-2.0"], std_maint,
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["std_msgs"], "exec_depend": ["rosidl_default_runtime"]},
    )
    sensor_msgs_xml = make_pkg_xml_v2(
        "sensor_msgs", ver("4.2.0"),
        "A package defining messages for common robotics sensors including LaserScan, Image cameras, PointCloud2, and IMU measurements.",
        ["Apache-2.0"], std_maint,
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["std_msgs", "geometry_msgs"], "exec_depend": ["rosidl_default_runtime"]},
    )
    nav_msgs_xml = make_pkg_xml_v2(
        "nav_msgs", ver("4.2.0"),
        "A package containing navigation messages and services including Odometry, OccupancyGrid maps, Path trajectories, GetMap, and GetPlan.",
        ["Apache-2.0"], std_maint,
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["std_msgs", "geometry_msgs"], "exec_depend": ["rosidl_default_runtime"]},
    )

    # 5. navigation2
    nav2_msgs_xml = make_pkg_xml_v2(
        "nav2_msgs", ver("1.2.0"),
        "Navigation2 message, service, and action definitions including NavigateToPose, FollowWaypoints, and ClearEntireCostmap.",
        ["Apache-2.0"], nav_maint, urls=nav_urls,
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["std_msgs", "geometry_msgs", "nav_msgs"], "exec_depend": ["rosidl_default_runtime"]},
    )
    nav2_core_xml = make_pkg_xml_v2(
        "nav2_core", ver("1.2.0"),
        "Abstract C++ plugin interfaces for Nav2 global planners, local controllers, recoveries, and behavior tree nodes.",
        ["Apache-2.0"], nav_maint, urls=nav_urls,
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["rclcpp", "nav2_msgs", "sensor_msgs", "geometry_msgs", "tf2_ros"]},
    )
    nav2_bt_xml = make_pkg_xml_v2(
        "nav2_bt_navigator", ver("1.2.0"),
        "Behavior-tree-based navigation task coordinator implementing NavigateToPose action execution for autonomous mobile robots.",
        ["Apache-2.0"], nav_maint, urls=nav_urls,
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["rclcpp", "nav2_core", "nav2_msgs"], "exec_depend": ["behaviortree_cpp_v3"]},
    )
    nav2_planner_xml = make_pkg_xml_v2(
        "nav2_planner", ver("1.2.0"),
        "Global path planner server and plugin host computing collision-free trajectories on 2D costmaps for Navigation2.",
        ["Apache-2.0", "BSD-3-Clause"], nav_maint, urls=nav_urls,
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["rclcpp", "nav2_core", "nav2_msgs", "nav_msgs"]},
        plugins=[("nav2_core", "${prefix}/global_planner_plugin.xml")],
    )
    nav2_bringup_xml = make_pkg_xml_v2(
        "nav2_bringup", ver("1.2.0"),
        "Launch files, parameter presets, and simulation bringup configurations for running the full Navigation2 stack.",
        ["Apache-2.0"], nav_maint, urls=nav_urls,
        deps={"buildtool_depend": ["ament_cmake"], "exec_depend": ["nav2_bt_navigator", "nav2_planner", "slam_toolbox"]},
    )
    nav2_planner_readme = make_long_readme("nav2_planner", "Global path planner server supporting Nav2 pluginlib planner plugins and dynamic costmap queries.")

    # 6. slam_toolbox (truncated README, changelog, contributing)
    slam_xml = make_pkg_xml_v2(
        "slam_toolbox", ver("2.7.0"),
        "Slam Toolbox provides 2D LiDAR SLAM, pose-graph mapping, localization, and map serialization for ROS 2 mobile robots.",
        ["LGPL-2.1-only"], nav_maint,
        authors=[("Steve Macenski", "stevenmacenski@gmail.com"), ("Alexey Merzlyakov", None)],
        urls=[("website", "https://github.com/SteveMacenski/slam_toolbox")],
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["rclcpp", "sensor_msgs", "nav_msgs", "geometry_msgs", "tf2_ros"], "build_depend": ["eigen", "suitesparse"]},
    )
    slam_readme = make_slam_truncated_readme()
    slam_changelog = (
        "^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^\n"
        "Changelog for package slam_toolbox\n"
        "^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^\n\n"
        f"{ver('2.7.0')} (2026-11-15)\n"
        "-------------------\n"
        "* Improve loop closure scan matching performance for 2D LiDAR\n"
        "* Add async pose-graph serialization service improvements\n"
    )
    slam_contributing = "# Contributing to slam_toolbox\n\nPlease open pull requests against the rolling branch and run colcon test before submitting.\n"

    # 7. apriltag_ros (GitLab!)
    apriltag_xml = make_pkg_xml_v2(
        "apriltag_ros", ver("3.1.0"),
        "ROS 2 fiducial marker detector node using AprilTag 3 for high-precision camera pose estimation.",
        ["MIT"], [("Christian Rauch", "rauch.christian@gmail.com")],
        urls=[("repository", "https://gitlab.com/ros-perception/apriltag_ros")],
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["rclcpp", "sensor_msgs", "geometry_msgs", "image_proc"], "build_depend": ["apriltag"]},
    )
    apriltag_readme = make_long_readme("apriltag_ros", "AprilTag 3 fiducial detection node publishing `AprilTagDetectionArray` messages from calibrated camera images.")

    # 8. image_pipeline
    camera_cal_xml = make_pkg_xml_v2(
        "camera_calibration", ver("3.0.0"),
        "Monocular and stereo camera calibration tools using checkerboard and ChArUco targets in ROS 2.",
        ["BSD-3-Clause"], [("Vincent Rabaud", "vincent.rabaud@gmail.com")],
        build_type="ament_python",
        deps={"buildtool_depend": ["ament_python"], "exec_depend": ["rclpy", "sensor_msgs", "std_msgs", "python3-opencv"]},
    )
    image_proc_xml = make_pkg_xml_v2(
        "image_proc", ver("3.0.0"),
        "Single image rectification, debayering, and color processing nodes for camera sensor pipelines.",
        ["BSD-3-Clause"], [("Vincent Rabaud", "vincent.rabaud@gmail.com")],
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["rclcpp", "sensor_msgs"], "build_depend": ["libopencv-dev"]},
    )

    # 9. ros2_control
    ctrl_iface_xml = make_pkg_xml_v2(
        "controller_interface", ver("4.1.0"),
        "Base classes and plugin interfaces for real-time ros2_control controllers and hardware components.",
        ["Apache-2.0"], [("Bence Magyar", "bence.magyar.robotics@gmail.com")],
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["rclcpp", "std_msgs"], "build_depend": ["realtime_tools"]},
    )
    diff_drive_xml = make_pkg_xml_v2(
        "diff_drive_controller", ver("4.1.0"),
        "Differential drive mobile base controller translating Twist velocity commands into wheel odometry and joint commands.",
        ["Apache-2.0"], [("Bence Magyar", "bence.magyar.robotics@gmail.com")],
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["controller_interface", "rclcpp", "geometry_msgs", "nav_msgs"]},
        plugins=[("controller_interface", "${prefix}/diff_drive_plugin.xml")],
    )

    # 10. tf_tools (legacy_tf_bridge deprecated in jazzy/rolling, active in humble!)
    tf2_ros_xml = make_pkg_xml_v2(
        "tf2_ros", ver("0.32.0"),
        "ROS 2 bindings for the tf2 coordinate frame transform library with broadcasters, listeners, and buffers.",
        ["BSD-3-Clause"], [("Tully Foote", "tfoote@openrobotics.org")],
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["rclcpp", "geometry_msgs", "std_msgs"]},
    )
    legacy_tf_xml = make_pkg_xml_v2(
        "legacy_tf_bridge", ver("1.0.0"),
        "Legacy TF compatibility bridge for older transform listeners; superseded by tf2_ros.",
        ["BSD-3-Clause"], [("Tully Foote", "tfoote@openrobotics.org")],
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["rclcpp", "tf2_ros"]},
        deprecated=(None if is_humble else "Use tf2_ros instead"),
    )

    # 11. vendor_lidar_sdk (release-only third-party package)
    vendor_lidar_xml = make_pkg_xml_v2(
        "vendor_lidar_driver", ver("1.4.0"),
        "Third-party vendor 2D/3D LiDAR ROS 2 driver packaged from upstream binary/tarball release manifests.",
        ["Proprietary", "BSD-2-Clause"], [("Vendor Robotics", "support@vendor-lidar.example.com")],
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["rclcpp", "sensor_msgs"], "build_depend": ["libusb-1.0-dev"]},
    )
    vendor_lidar_readme = make_long_readme("vendor_lidar_driver", "Third-party release-only driver publishing `sensor_msgs/LaserScan` and `PointCloud2` topics over USB/Ethernet.")

    # 12. doc_only_perception (doc-only repo, root _readme fallback onto package_path: "")
    pc2scan_xml = make_pkg_xml_v2(
        "pointcloud_to_laserscan", ver("2.0.0"),
        "Converts a 3D PointCloud2 sensor message into a 2D LaserScan for planar SLAM and costmap navigation.",
        ["BSD-3-Clause"], [("Paul Bovbel", "paul@bovbel.com")],
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["rclcpp", "sensor_msgs", "tf2_ros"]},
    )
    pc2scan_root_readme = make_long_readme("pointcloud_to_laserscan", "Repository-root README for `pointcloud_to_laserscan`, projecting 3D `PointCloud2` clouds into 2D `LaserScan` slices.")
    pc2scan_contributing = "# Contributing\n\nSend PRs with unit tests covering vertical angle slice projections.\n"

    # 13. fmt1_bridge_utils (Bitbucket + format 1 package.xml!)
    fmt1_xml = (
        '<?xml version="1.0"?><package format="1">'
        "<name>fmt1_bridge_utils</name>"
        f"<version>{ver('0.4.0')}</version>"
        "<description>Format 1 compatibility utility package verifying run_depend migration and Bitbucket URI synthesis.</description>"
        '<maintainer email="utils@example.org">Bridge Utils Maintainer</maintainer>'
        "<license>BSD</license>"
        "<buildtool_depend>catkin</buildtool_depend>"
        "<build_depend>std_msgs</build_depend>"
        "<run_depend>std_msgs</run_depend>"
        "<run_depend>rclcpp</run_depend>"
        "<test_depend>gtest</test_depend>"
        "</package>"
    )

    # 14. rolling_experimental (only in rolling!)
    mppi_xml = make_pkg_xml_v2(
        "mppi_experimental_controller", ver("0.2.0"),
        "Experimental GPU-accelerated MPPI local trajectory controller plugin for Navigation2 in ROS 2 Rolling.",
        ["Apache-2.0"], nav_maint,
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["rclcpp", "nav2_core", "geometry_msgs"]},
        plugins=[("nav2_core", "${prefix}/mppi_controller_plugin.xml")],
    )

    # Build distribution_file structure
    repositories = {
        "variants": {
            "source": {"type": "git", "url": "https://github.com/ros2/variants.git", "version": branch},
            "release": {
                "packages": ["ros_core", "ros_base", "desktop", "desktop_full"],
                "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                "url": "https://github.com/ros2-gbp/variants-release.git",
                "version": f"{ver('0.10.0')}-1",
            },
            "status": "maintained",
        },
        "rclcpp": {
            "source": {"type": "git", "url": "https://github.com/ros2/rclcpp.git", "version": branch},
            "release": {
                "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                "url": "https://github.com/ros2-gbp/rclcpp-release.git",
                "version": f"{ver('21.0.0')}-1",
            },
            "status": "maintained",
        },
        "rclpy": {
            "source": {"type": "git", "url": "https://github.com/ros2/rclpy.git", "version": branch},
            "release": {
                "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                "url": "https://github.com/ros2-gbp/rclpy-release.git",
                "version": f"{ver('5.0.0')}-1",
            },
            "status": "maintained",
        },
        "common_interfaces": {
            "source": {"type": "git", "url": "https://github.com/ros2/common_interfaces.git", "version": branch},
            "release": {
                "packages": ["std_msgs", "geometry_msgs", "sensor_msgs", "nav_msgs"],
                "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                "url": "https://github.com/ros2-gbp/common_interfaces-release.git",
                "version": f"{ver('4.2.0')}-1",
            },
            "status": "maintained",
        },
        "navigation2": {
            "source": {"type": "git", "url": "https://github.com/ros-navigation/navigation2.git", "version": branch},
            "release": {
                "packages": ["nav2_msgs", "nav2_core", "nav2_bt_navigator", "nav2_planner", "nav2_bringup"],
                "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                "url": "https://github.com/ros2-gbp/navigation2-release.git",
                "version": f"{ver('1.2.0')}-1",
            },
            "status": "maintained",
        },
        "slam_toolbox": {
            "source": {"type": "git", "url": "https://github.com/SteveMacenski/slam_toolbox.git", "version": branch},
            "release": {
                "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                "url": "https://github.com/SteveMacenski/slam_toolbox-release.git",
                "version": f"{ver('2.7.0')}-1",
            },
            "status": "maintained",
        },
        "apriltag_ros": {
            "source": {"type": "git", "url": "https://gitlab.com/ros-perception/apriltag_ros.git", "version": branch},
            "release": {
                "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                "url": "https://gitlab.com/ros-perception/apriltag_ros-release.git",
                "version": f"{ver('3.1.0')}-1",
            },
            "status": "maintained",
        },
        "image_pipeline": {
            "source": {"type": "git", "url": "https://github.com/ros-perception/image_pipeline.git", "version": branch},
            "release": {
                "packages": ["camera_calibration", "image_proc"],
                "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                "url": "https://github.com/ros2-gbp/image_pipeline-release.git",
                "version": f"{ver('3.0.0')}-1",
            },
            "status": "maintained",
        },
        "ros2_control": {
            "source": {"type": "git", "url": "https://github.com/ros-controls/ros2_control.git", "version": branch},
            "release": {
                "packages": ["controller_interface", "diff_drive_controller"],
                "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                "url": "https://github.com/ros2-gbp/ros2_control-release.git",
                "version": f"{ver('4.1.0')}-1",
            },
            "status": "maintained",
        },
        "tf_tools": {
            "source": {"type": "git", "url": "https://github.com/ros2/geometry2.git", "version": branch},
            "release": {
                "packages": ["tf2_ros", "legacy_tf_bridge"],
                "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                "url": "https://github.com/ros2-gbp/geometry2-release.git",
                "version": f"{ver('0.32.0')}-1",
            },
            "status": "maintained" if is_humble else "developed",
            "status_per_package": {} if is_humble else {
                "legacy_tf_bridge": {
                    "status": "end-of-life",
                    "status_description": "Use tf2_ros directly in Jazzy and Rolling.",
                }
            },
        },
        "vendor_lidar_sdk": {
            # Release-only third-party package: NO source entry
            "release": {
                "packages": ["vendor_lidar_driver"],
                "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                "url": "https://github.com/vendor-robotics/vendor_lidar_driver-release.git",
                "version": f"{ver('1.4.0')}-1",
            },
            "status": "maintained",
        },
        "doc_only_perception": {
            # Doc-only repo: NO source entry, NO release entry
            "doc": {"type": "git", "url": "https://github.com/ros-perception/pointcloud_to_laserscan.git", "version": branch},
            "status": "maintained",
        },
        "fmt1_bridge_utils": {
            "source": {"type": "git", "url": "https://bitbucket.org/ros-utils/fmt1_bridge_utils.git", "version": branch},
            "status": "developed",
        },
        "broken_upstream_driver": {
            "source": {"type": "git", "url": "https://github.com/example-broken/broken_upstream_driver.git", "version": branch},
            "status": "end-of-life",
        },
        "flaky_teleop_repo": {
            "source": {"type": "git", "url": "https://github.com/example-flaky/flaky_teleop_repo.git", "version": branch},
            "status": "maintained",
        },
    }

    if is_rolling:
        repositories["rolling_experimental"] = {
            "source": {"type": "git", "url": "https://github.com/ros-navigation/rolling_experimental.git", "version": "main"},
            "status": "developed",
        }

    dist_file = {
        "type": "distribution",
        "version": 2,
        "release_platforms": {"ubuntu": [dist_meta["ubuntu"]]},
        "repositories": repositories,
    }

    # Build release_resources using shared string objects so YAML aliases (&id / *id) emit!
    release_resources = {
        "ros_core": {"version": f"{ver('0.10.0')}-1", "package.xml": ros_core_xml, "README.md": None, "CHANGELOG.rst": None},
        "ros_base": {"version": f"{ver('0.10.0')}-1", "package.xml": ros_base_xml, "README.md": None, "CHANGELOG.rst": None},
        "desktop": {"version": f"{ver('0.10.0')}-1", "package.xml": desktop_xml, "README.md": None, "CHANGELOG.rst": None},
        "desktop_full": {"version": f"{ver('0.10.0')}-1", "package.xml": desktop_full_xml, "README.md": None, "CHANGELOG.rst": None},
        "rclcpp": {"version": f"{ver('21.0.0')}-1", "package.xml": rclcpp_xml, "README.md": rclcpp_readme, "CHANGELOG.rst": None},
        "rclpy": {"version": f"{ver('5.0.0')}-1", "package.xml": rclpy_xml, "README.md": rclpy_readme, "CHANGELOG.rst": None},
        "std_msgs": {"version": f"{ver('4.2.0')}-1", "package.xml": std_msgs_xml, "README.md": None, "CHANGELOG.rst": None},
        "geometry_msgs": {"version": f"{ver('4.2.0')}-1", "package.xml": geometry_msgs_xml, "README.md": None, "CHANGELOG.rst": None},
        "sensor_msgs": {"version": f"{ver('4.2.0')}-1", "package.xml": sensor_msgs_xml, "README.md": None, "CHANGELOG.rst": None},
        "nav_msgs": {"version": f"{ver('4.2.0')}-1", "package.xml": nav_msgs_xml, "README.md": None, "CHANGELOG.rst": None},
        "nav2_msgs": {"version": f"{ver('1.2.0')}-1", "package.xml": nav2_msgs_xml, "README.md": None, "CHANGELOG.rst": None},
        "nav2_core": {"version": f"{ver('1.2.0')}-1", "package.xml": nav2_core_xml, "README.md": None, "CHANGELOG.rst": None},
        "nav2_bt_navigator": {"version": f"{ver('1.2.0')}-1", "package.xml": nav2_bt_xml, "README.md": None, "CHANGELOG.rst": None},
        "nav2_planner": {"version": f"{ver('1.2.0')}-1", "package.xml": nav2_planner_xml, "README.md": nav2_planner_readme, "CHANGELOG.rst": None},
        "nav2_bringup": {"version": f"{ver('1.2.0')}-1", "package.xml": nav2_bringup_xml, "README.md": None, "CHANGELOG.rst": None},
        "slam_toolbox": {"version": f"{ver('2.7.0')}-1", "package.xml": slam_xml, "README.md": slam_readme, "CHANGELOG.rst": slam_changelog},
        "apriltag_ros": {"version": f"{ver('3.1.0')}-1", "package.xml": apriltag_xml, "README.md": apriltag_readme, "CHANGELOG.rst": None},
        "camera_calibration": {"version": f"{ver('3.0.0')}-1", "package.xml": camera_cal_xml, "README.md": None, "CHANGELOG.rst": None},
        "image_proc": {"version": f"{ver('3.0.0')}-1", "package.xml": image_proc_xml, "README.md": None, "CHANGELOG.rst": None},
        "controller_interface": {"version": f"{ver('4.1.0')}-1", "package.xml": ctrl_iface_xml, "README.md": None, "CHANGELOG.rst": None},
        "diff_drive_controller": {"version": f"{ver('4.1.0')}-1", "package.xml": diff_drive_xml, "README.md": None, "CHANGELOG.rst": None},
        "tf2_ros": {"version": f"{ver('0.32.0')}-1", "package.xml": tf2_ros_xml, "README.md": None, "CHANGELOG.rst": None},
        "legacy_tf_bridge": {"version": f"{ver('1.0.0')}-1", "package.xml": legacy_tf_xml, "README.md": None, "CHANGELOG.rst": None},
        "vendor_lidar_driver": {"version": f"{ver('1.4.0')}-1", "package.xml": vendor_lidar_xml, "README.md": vendor_lidar_readme, "CHANGELOG.rst": None},
    }

    ts_update = "2026-11-30T23:00:00Z"
    source_repo_resources = {
        "variants": {
            "_ref": sha("variants"),
            "_last_update_time": ts_update,
            "_stars": 180,
            "_description": "ROS 2 metapackage variants (ros_core, ros_base, desktop, desktop_full)",
            "_tags": ["variants", "metapackages", "ros2"],
            "_last_commit_time": "2026-10-01T08:00:00Z",
            "ros_core": {"package_path": "ros_core", "package.xml": ros_core_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
            "ros_base": {"package_path": "ros_base", "package.xml": ros_base_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
            "desktop": {"package_path": "desktop", "package.xml": desktop_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
            "desktop_full": {"package_path": "desktop_full", "package.xml": desktop_full_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
        },
        "rclcpp": {
            "_ref": sha("rclcpp"),
            "_last_update_time": ts_update,
            "_stars": 950,
            "_description": "rclcpp (ROS Client Library for C++)",
            "_tags": ["cpp", "client-library", "ros2"],
            "_last_commit_time": "2026-11-28T15:30:00Z",
            "rclcpp": {"package_path": "rclcpp", "package.xml": rclcpp_xml, "README.md": rclcpp_readme, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
        },
        "rclpy": {
            "_ref": sha("rclpy"),
            "_last_update_time": ts_update,
            "_stars": 620,
            "_description": "rclpy (ROS Client Library for Python)",
            "_tags": ["python", "client-library", "ros2"],
            "_last_commit_time": "2026-11-26T11:20:00Z",
            "rclpy": {"package_path": "rclpy", "package.xml": rclpy_xml, "README.md": rclpy_readme, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
        },
        "common_interfaces": {
            "_ref": sha("common_interfaces"),
            "_last_update_time": ts_update,
            "_stars": 510,
            "_description": "Standard ROS 2 messages and services for robotics",
            "_tags": ["messages", "interfaces", "ros2"],
            "_last_commit_time": "2026-11-22T09:00:00Z",
            "std_msgs": {"package_path": "std_msgs", "package.xml": std_msgs_xml, "launch_files": [], "msg_files": ["msg/Bool.msg", "msg/Header.msg", "msg/String.msg"], "srv_files": [], "action_files": []},
            "geometry_msgs": {"package_path": "geometry_msgs", "package.xml": geometry_msgs_xml, "launch_files": [], "msg_files": ["msg/PoseStamped.msg", "msg/TransformStamped.msg", "msg/Twist.msg"], "srv_files": [], "action_files": []},
            "sensor_msgs": {"package_path": "sensor_msgs", "package.xml": sensor_msgs_xml, "launch_files": [], "msg_files": ["msg/Image.msg", "msg/Imu.msg", "msg/LaserScan.msg", "msg/PointCloud2.msg"], "srv_files": ["srv/SetCameraInfo.srv"], "action_files": []},
            "nav_msgs": {"package_path": "nav_msgs", "package.xml": nav_msgs_xml, "launch_files": [], "msg_files": ["msg/OccupancyGrid.msg", "msg/Odometry.msg", "msg/Path.msg"], "srv_files": ["srv/GetMap.srv", "srv/GetPlan.srv"], "action_files": []},
        },
        "navigation2": {
            "_ref": sha("navigation2"),
            "_last_update_time": ts_update,
            "_stars": 3100,
            "_description": "ROS 2 Navigation Framework and System",
            "_tags": ["navigation", "nav2", "planning", "ros2"],
            "_last_commit_time": "2026-11-29T18:45:00Z",
            "_contributing": "# Contributing to Navigation2\n\nPlease follow ROS 2 C++ style guidelines and include unit tests.\n",
            "nav2_msgs": {"package_path": "nav2_msgs", "package.xml": nav2_msgs_xml, "launch_files": [], "msg_files": ["msg/Costmap.msg"], "srv_files": ["srv/ClearEntireCostmap.srv"], "action_files": ["action/FollowWaypoints.action", "action/NavigateToPose.action"]},
            "nav2_core": {"package_path": "nav2_core", "package.xml": nav2_core_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
            "nav2_bt_navigator": {"package_path": "nav2_bt_navigator", "package.xml": nav2_bt_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
            "nav2_planner": {"package_path": "nav2_planner", "package.xml": nav2_planner_xml, "README.md": nav2_planner_readme, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
            "nav2_bringup": {"package_path": "nav2_bringup", "package.xml": nav2_bringup_xml, "launch_files": ["launch/bringup_launch.py", "launch/localization_launch.py", "launch/navigation_launch.py"], "msg_files": [], "srv_files": [], "action_files": []},
        },
        "slam_toolbox": {
            "_ref": sha("slam_toolbox"),
            "_last_update_time": ts_update,
            "_stars": 2400,
            "_description": "Slam Toolbox for lifelong mapping and localization in potentially massive maps with ROS",
            "_tags": ["slam", "lidar", "mapping", "ros2"],
            "_last_commit_time": "2026-11-27T14:10:00Z",
            "_contributing": slam_contributing,
            "slam_toolbox": {"package_path": "", "package.xml": slam_xml, "README.md": slam_readme, "CHANGELOG.rst": slam_changelog, "launch_files": ["launch/offline_launch.py", "launch/online_async_launch.py"], "msg_files": [], "srv_files": ["srv/Pause.srv", "srv/SaveMap.srv", "srv/SerializePoseGraph.srv"], "action_files": []},
        },
        "apriltag_ros": {
            "_ref": sha("apriltag_ros"),
            "_last_update_time": ts_update,
            "_stars": 410,
            "_description": "ROS 2 wrapper for AprilTag 3 visual fiducial detector",
            "_tags": ["apriltag", "fiducial", "vision", "perception", "ros2"],
            "_last_commit_time": "2026-11-18T10:00:00Z",
            "apriltag_ros": {"package_path": "", "package.xml": apriltag_xml, "README.md": apriltag_readme, "launch_files": ["launch/tag_36h11.launch.yml"], "msg_files": ["msg/AprilTagDetection.msg", "msg/AprilTagDetectionArray.msg"], "srv_files": [], "action_files": []},
        },
        "image_pipeline": {
            "_ref": sha("image_pipeline"),
            "_last_update_time": ts_update,
            "_stars": 880,
            "_description": "An image processing pipeline for ROS 2 cameras",
            "_tags": ["vision", "camera", "perception", "ros2"],
            "_last_commit_time": "2026-11-12T16:00:00Z",
            "camera_calibration": {"package_path": "camera_calibration", "package.xml": camera_cal_xml, "launch_files": ["launch/cameracalibrator.launch.py"], "msg_files": [], "srv_files": [], "action_files": []},
            "image_proc": {"package_path": "image_proc", "package.xml": image_proc_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
        },
        "ros2_control": {
            "_ref": sha("ros2_control"),
            "_last_update_time": ts_update,
            "_stars": 1450,
            "_description": "Generic and simple controls framework for ROS 2",
            "_tags": ["control", "hardware", "controllers", "ros2"],
            "_last_commit_time": "2026-11-25T20:00:00Z",
            "controller_interface": {"package_path": "controller_interface", "package.xml": ctrl_iface_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
            "diff_drive_controller": {"package_path": "diff_drive_controller", "package.xml": diff_drive_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
        },
        "tf_tools": {
            "_ref": sha("tf_tools"),
            "_last_update_time": ts_update,
            "_stars": 490,
            "_description": "Set of packages allowing users to maintain coordinate frame transforms over time",
            "_tags": ["transforms", "tf2", "ros2"],
            "_last_commit_time": "2026-11-10T11:30:00Z",
            "tf2_ros": {"package_path": "tf2_ros", "package.xml": tf2_ros_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
            "legacy_tf_bridge": {"package_path": "legacy_tf_bridge", "package.xml": legacy_tf_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
        },
        "doc_only_perception": {
            # Populated via fallback_src_to_doc: true, root _readme copied onto root package_path: ""
            "_ref": sha("doc_only_perception"),
            "_last_update_time": ts_update,
            "_stars": 310,
            "_description": "Converts 3D PointCloud2 into 2D LaserScan",
            "_tags": ["lidar", "pointcloud", "laserscan", "ros2"],
            "_last_commit_time": "2026-10-20T07:45:00Z",
            "_readme": pc2scan_root_readme,
            "_contributing": pc2scan_contributing,
            "pointcloud_to_laserscan": {"package_path": "", "package.xml": pc2scan_xml, "launch_files": ["launch/sample_pointcloud_to_laserscan_launch.py"], "msg_files": [], "srv_files": [], "action_files": []},
        },
        "fmt1_bridge_utils": {
            "_ref": sha("fmt1_bridge_utils"),
            "_last_update_time": ts_update,
            "_stars": None,
            "_description": None,
            "_tags": None,
            "_last_commit_time": "2025-05-01T12:00:00Z",
            "fmt1_bridge_utils": {"package_path": "", "package.xml": fmt1_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
        },
    }

    if is_rolling:
        source_repo_resources["rolling_experimental"] = {
            "_ref": sha("rolling_experimental"),
            "_last_update_time": ts_update,
            "_stars": 75,
            "_description": "Experimental MPPI navigation controller only available in Rolling",
            "_tags": ["navigation", "mppi", "experimental", "ros2"],
            "_last_commit_time": "2026-11-30T05:00:00Z",
            "mppi_experimental_controller": {"package_path": "", "package.xml": mppi_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
        }

    failed_source_repos = {
        "broken_upstream_driver": {
            "url": "https://github.com/example-broken/broken_upstream_driver.git",
            "version": branch,
            "failed_at": "2026-11-30T23:05:00Z",
            "permanent": True,
            "error": "HTTP Error 404: Not Found",
        },
        "flaky_teleop_repo": {
            "url": "https://github.com/example-flaky/flaky_teleop_repo.git",
            "version": branch,
            "failed_at": "2026-11-30T23:06:00Z",
            "permanent": False,
            "error": "Command 'git ls-remote' timed out after 60 seconds",
        },
    }

    return {
        "type": "cache",
        "version": 3,
        "name": distro,
        "config": make_cache_config(),
        "distribution_file": dist_file,
        "release_resources": release_resources,
        "source_repo_resources": source_repo_resources,
        "failed_source_repos": failed_source_repos,
    }


def build_eol_cache(distro, dist_type):
    pkg_name = "iron_legacy_pkg" if distro == "iron" else "roscpp_noetic_pkg"
    repo_url = f"https://github.com/ros-legacy/{pkg_name}.git"
    if dist_type == "ros1":
        pkg_xml = (
            '<?xml version="1.0"?><package format="1">'
            f"<name>{pkg_name}</name><version>1.16.0</version>"
            "<description>EOL ROS 1 Noetic sample package for filter and ROS 1 condition verification.</description>"
            '<maintainer email="eol@ros.org">ROS EOL</maintainer><license>BSD</license>'
            "<buildtool_depend>catkin</buildtool_depend><run_depend>std_msgs</run_depend>"
            "</package>"
        )
    else:
        pkg_xml = make_pkg_xml_v2(
            pkg_name, "1.0.0",
            "EOL ROS 2 Iron sample package for verifying default active-only distro filtering.",
            ["Apache-2.0"], [("ROS EOL", "eol@ros.org")],
            deps={"buildtool_depend": ["ament_cmake"]},
        )
    return {
        "type": "cache",
        "version": 3,
        "name": distro,
        "config": make_cache_config(),
        "distribution_file": {
            "type": "distribution",
            "version": 2,
            "release_platforms": {"ubuntu": ["jammy" if distro == "iron" else "focal"]},
            "repositories": {
                pkg_name: {
                    "source": {"type": "git", "url": repo_url, "version": distro},
                    "release": {
                        "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                        "url": f"https://github.com/ros2-gbp/{pkg_name}-release.git",
                        "version": "1.0.0-1",
                    },
                    "status": "end-of-life",
                }
            },
        },
        "release_resources": {pkg_name: {"version": "1.0.0-1", "package.xml": pkg_xml}},
        "source_repo_resources": {
            pkg_name: {
                "_ref": ("f" * 40),
                "_last_update_time": "2025-01-01T00:00:00Z",
                "_stars": 5,
                "_description": f"Legacy {distro} package",
                "_tags": [distro],
                "_last_commit_time": "2024-06-01T00:00:00Z",
                pkg_name: {"package_path": "", "package.xml": pkg_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
            }
        },
    }


def write_yaml_and_gz(data, yaml_path=None, gz_path=None):
    dumped = yaml.dump(data, Dumper=CacheYamlDumper)
    raw_bytes = dumped.encode("utf-8")
    if yaml_path is not None:
        yaml_path.write_bytes(raw_bytes)
    if gz_path is not None:
        with gzip.open(gz_path, "wb") as f:
            f.write(raw_bytes)
    return dumped


def synthesize_urls(uri, vcs_type, browse_ref, raw_ref, pkg_path="", distro="rolling", pkg_name="", dist_type="ros2"):
    clean = uri.rstrip("/")
    if clean.endswith(".git"):
        clean = clean[:-4]
    if clean.startswith("git://"):
        clean = "https://" + clean[len("git://"):]
    parsed = urlparse(clean)
    host = (parsed.hostname or "").lower()
    path = parsed.path.lstrip("/")
    sub = pkg_path.strip("/") if pkg_path and pkg_path != "." else ""

    if host == "github.com":
        repo_browse = f"https://github.com/{path}/tree/{browse_ref}"
        repo_raw = f"https://raw.githubusercontent.com/{path}/{raw_ref}"
    elif host == "gitlab.com" or "gitlab" in host:
        repo_browse = f"https://{host}/{path}/-/tree/{browse_ref}"
        repo_raw = f"https://{host}/{path}/-/raw/{raw_ref}"
    elif host == "bitbucket.org":
        repo_browse = f"https://bitbucket.org/{path}/src/{browse_ref}"
        repo_raw = f"https://bitbucket.org/{path}/raw/{raw_ref}"
    else:
        repo_browse = clean
        repo_raw = None

    if host in ("github.com", "gitlab.com", "bitbucket.org") or "gitlab" in host:
        pkg_browse = f"{repo_browse}/{sub}" if sub else repo_browse
        pkg_raw = f"{repo_raw}/{sub}" if (repo_raw and sub) else repo_raw
    else:
        pkg_browse = repo_browse
        pkg_raw = repo_raw

    docs_uri = (
        f"https://docs.ros.org/en/{distro}/api/{pkg_name}/html/"
        if dist_type == "ros1"
        else f"https://docs.ros.org/en/{distro}/p/{pkg_name}/"
    )
    return {
        "repo_browse_uri": repo_browse,
        "repo_raw_uri": repo_raw,
        "pkg_browse_uri": pkg_browse,
        "pkg_raw_uri": pkg_raw,
        "docs_uri": docs_uri,
    }


def short_iface_name(kind, rel_path):
    fname = rel_path.rsplit("/", 1)[-1]
    if kind in ("msg", "srv", "action"):
        ext = "." + kind
        return fname[:-len(ext)] if fname.endswith(ext) else fname
    for suffix in (".launch.py", ".launch.xml", ".launch.yaml", ".launch.yml", ".launch", ".py", ".xml", ".yaml", ".yml"):
        if fname.endswith(suffix):
            return fname[:-len(suffix)]
    return fname


def compute_golden_for_distro(distro, cache_data, dist_meta):
    dist_file = cache_data["distribution_file"]
    repos_raw = dist_file["repositories"]
    rel_res = cache_data.get("release_resources") or {}
    src_repos = cache_data.get("source_repo_resources") or {}
    failed_repos = cache_data.get("failed_source_repos") or {}

    cond_ctx = {
        "ROS_DISTRO": distro,
        "ROS_VERSION": "1" if dist_meta["distribution_type"] == "ros1" else "2",
        "ROS_PYTHON_VERSION": str(dist_meta.get("python_version", 3)),
    }

    pkg_records = {}
    repo_records = {}

    for repo_name in sorted(repos_raw.keys()):
        r_spec = repos_raw[repo_name]
        src_spec = r_spec.get("source")
        doc_spec = r_spec.get("doc")
        rel_spec = r_spec.get("release")
        released = rel_spec is not None
        release_version = rel_spec.get("version") if rel_spec else None

        active_spec = src_spec or doc_spec or rel_spec
        uri = active_spec["url"]
        vcs_type = active_spec.get("type", "git")

        r_cache = src_repos.get(repo_name) or {}
        ref = r_cache.get("_ref")
        if src_spec or doc_spec:
            spec_ver = active_spec.get("version")
            version = str(ref) if (spec_ver in (None, "HEAD", "REMOTE_HEAD") and ref) else str(spec_ver or "HEAD")
        else:
            rel_pkgs = rel_spec.get("packages") or [repo_name]
            tag_tpl = (rel_spec.get("tags") or {}).get("release")
            if tag_tpl and release_version:
                version = (
                    tag_tpl.replace("{package}", rel_pkgs[0])
                    .replace("{version}", release_version)
                    .replace("{upstream_version}", release_version.split("-")[0])
                )
            else:
                version = str(release_version or "HEAD")

        urls_info = synthesize_urls(uri, vcs_type, version, ref or version, "", distro, "", dist_meta["distribution_type"])
        raw_pkgs = {k: v for k, v in r_cache.items() if not k.startswith("_") and isinstance(v, dict)}
        pkg_names_here = []

        if raw_pkgs:
            for p_name, p_data in sorted(raw_pkgs.items()):
                r_p = rel_res.get(p_name) or {}
                pkg_xml = p_data.get("package.xml") or r_p.get("package.xml")
                if not pkg_xml:
                    continue
                if release_version and ":{version}" in pkg_xml:
                    pkg_xml = pkg_xml.replace(":{version}", release_version.split("-")[0])
                pkg_path = p_data.get("package_path") or ""
                readme = p_data.get("README.md")
                readme_source = "package" if readme else None
                if readme is None and r_p.get("README.md"):
                    readme = r_p["README.md"]
                    readme_source = "release"
                if readme is None and pkg_path in ("", ".") and r_cache.get("_readme"):
                    readme = r_cache["_readme"]
                    readme_source = "repo_root"
                changelog = p_data.get("CHANGELOG.rst") or r_p.get("CHANGELOG.rst")
                pkg_records[p_name] = {
                    "repo_name": repo_name,
                    "pkg_path": pkg_path,
                    "pkg_xml": pkg_xml,
                    "readme": readme,
                    "readme_source": readme_source,
                    "changelog": changelog,
                    "contributing": r_cache.get("_contributing"),
                    "launch_files": list(p_data.get("launch_files") or r_p.get("launch_files") or []),
                    "msg_files": list(p_data.get("msg_files") or r_p.get("msg_files") or []),
                    "srv_files": list(p_data.get("srv_files") or r_p.get("srv_files") or []),
                    "action_files": list(p_data.get("action_files") or r_p.get("action_files") or []),
                    "uri": uri,
                    "vcs_type": vcs_type,
                    "browse_ref": version,
                    "raw_ref": ref or version,
                    "released": released,
                    "release_version": release_version,
                    "repo_status": r_spec.get("status"),
                    "stars": r_cache.get("_stars"),
                    "tags": list(r_cache.get("_tags") or []),
                    "repo_desc": r_cache.get("_description"),
                    "last_commit_time": r_cache.get("_last_commit_time"),
                }
                pkg_names_here.append(p_name)
        elif rel_spec is not None:
            rel_pkgs = rel_spec.get("packages") or [repo_name]
            for p_name in sorted(rel_pkgs):
                r_p = rel_res.get(p_name)
                if not isinstance(r_p, dict) or not r_p.get("package.xml"):
                    continue
                pkg_xml = r_p["package.xml"]
                if release_version and ":{version}" in pkg_xml:
                    pkg_xml = pkg_xml.replace(":{version}", release_version.split("-")[0])
                pkg_path = "" if len(rel_pkgs) == 1 else p_name
                tag_tpl = (rel_spec.get("tags") or {}).get("release")
                b_ref = (
                    tag_tpl.replace("{package}", p_name)
                    .replace("{version}", release_version)
                    .replace("{upstream_version}", release_version.split("-")[0])
                    if tag_tpl and release_version else version
                )
                pkg_records[p_name] = {
                    "repo_name": repo_name,
                    "pkg_path": pkg_path,
                    "pkg_xml": pkg_xml,
                    "readme": r_p.get("README.md"),
                    "readme_source": "release" if r_p.get("README.md") else None,
                    "changelog": r_p.get("CHANGELOG.rst"),
                    "contributing": None,
                    "launch_files": list(r_p.get("launch_files") or []),
                    "msg_files": list(r_p.get("msg_files") or []),
                    "srv_files": list(r_p.get("srv_files") or []),
                    "action_files": list(r_p.get("action_files") or []),
                    "uri": uri,
                    "vcs_type": vcs_type,
                    "browse_ref": b_ref,
                    "raw_ref": b_ref,
                    "released": True,
                    "release_version": release_version,
                    "repo_status": r_spec.get("status"),
                    "stars": None,
                    "tags": [],
                    "repo_desc": None,
                    "last_commit_time": None,
                }
                pkg_names_here.append(p_name)

        repo_records[repo_name] = {
            "name": repo_name,
            "uri": uri,
            "vcs_type": vcs_type,
            "version": version,
            "ref": ref,
            "released": released,
            "status": r_spec.get("status"),
            "stars": r_cache.get("_stars"),
            "tags": list(r_cache.get("_tags") or []),
            "description": r_cache.get("_description"),
            "last_commit_time": r_cache.get("_last_commit_time"),
            "last_update_time": r_cache.get("_last_update_time"),
            "packages": sorted(pkg_names_here),
            "has_readme": bool(r_cache.get("_readme")),
            "has_contributing": bool(r_cache.get("_contributing")),
            "failed_info": failed_repos.get(repo_name),
            "links": {
                "browse_uri": urls_info["repo_browse_uri"],
                "raw_uri": urls_info["repo_raw_uri"],
            },
        }

    # Parse package.xmls via catkin_pkg
    all_pkg_names = set(pkg_records.keys())
    parsed_packages = {}
    trunc_re = re.compile(r"^Truncated content at \d+ of \d+ lines$")

    for p_name, rec in sorted(pkg_records.items()):
        cp = parse_package_string(rec["pkg_xml"])
        cp.evaluate_conditions(cond_ctx)

        def active(dep_list):
            return sorted({d.name for d in dep_list if getattr(d, "evaluated_condition", True)})

        by_tag = {
            "build_depend": active(cp.build_depends),
            "build_export_depend": active(cp.build_export_depends),
            "buildtool_depend": active(cp.buildtool_depends),
            "buildtool_export_depend": active(cp.buildtool_export_depends),
            "exec_depend": active(cp.exec_depends),
            "doc_depend": active(cp.doc_depends),
            "test_depend": active(cp.test_depends),
        }
        all_deps = sorted({d for lst in by_tag.values() for d in lst})
        ros_deps = [d for d in all_deps if d in all_pkg_names]
        sys_deps = [d for d in all_deps if d not in all_pkg_names]

        deprecated_exports = [e for e in cp.exports if e.tagname == "deprecated"]
        is_deprecated = len(deprecated_exports) > 0
        deprecated_text = deprecated_exports[0].content.strip() if is_deprecated else None

        plugins = [
            {"tag": e.tagname, "plugin": e.attributes["plugin"]}
            for e in cp.exports
            if "plugin" in e.attributes
        ]
        urls = synthesize_urls(
            rec["uri"], rec["vcs_type"], rec["browse_ref"], rec["raw_ref"],
            rec["pkg_path"], distro, p_name, dist_meta["distribution_type"],
        )

        def iface_entries(kind, paths):
            return [
                {
                    "path": p,
                    "name": short_iface_name(kind, p),
                    "browse_uri": f"{urls['pkg_browse_uri']}/{p}" if urls["pkg_raw_uri"] or "github.com" in urls["pkg_browse_uri"] or "gitlab" in urls["pkg_browse_uri"] or "bitbucket.org" in urls["pkg_browse_uri"] else urls["pkg_browse_uri"],
                    "raw_uri": f"{urls['pkg_raw_uri']}/{p}" if urls["pkg_raw_uri"] else None,
                }
                for p in paths
            ]

        def is_trunc(txt):
            if not txt:
                return False
            last = txt.rstrip().splitlines()[-1] if txt.rstrip().splitlines() else ""
            return bool(trunc_re.match(last))

        parsed_packages[p_name] = {
            "distro": distro,
            "name": cp.name,
            "version": cp.version,
            "repo": rec["repo_name"],
            "package_path": rec["pkg_path"],
            "description": " ".join((cp.description or "").split()),
            "build_type": cp.get_build_type(),
            "licenses": list(cp.licenses),
            "maintainers": [{"name": m.name, "email": m.email} for m in cp.maintainers],
            "authors": [{"name": a.name, "email": a.email} for a in cp.authors],
            "urls": [{"type": u.type or "website", "url": u.url} for u in cp.urls],
            "deprecated": deprecated_text,
            "is_deprecated": is_deprecated,
            "released": rec["released"],
            "release_version": rec["release_version"],
            "core_tier": None,
            "plugins": plugins,
            "dependencies": {
                "ros": ros_deps,
                "system": sys_deps,
                "by_tag": by_tag,
            },
            "dependants": [],
            "dependants_count": 0,
            "interfaces": {
                "msg_files": iface_entries("msg", rec["msg_files"]),
                "srv_files": iface_entries("srv", rec["srv_files"]),
                "action_files": iface_entries("action", rec["action_files"]),
                "launch_files": iface_entries("launch", rec["launch_files"]),
            },
            "docs": {
                "has_readme": bool(rec["readme"]),
                "readme_truncated": is_trunc(rec["readme"]),
                "readme_source": rec["readme_source"],
                "has_changelog": bool(rec["changelog"]),
                "changelog_truncated": is_trunc(rec["changelog"]),
                "has_contributing": bool(rec["contributing"]),
            },
            "links": {
                "docs_uri": urls["docs_uri"],
                "browse_uri": urls["pkg_browse_uri"],
                "raw_uri": urls["pkg_raw_uri"],
            },
        }

    # Reverse deps
    for p_name, p_obj in parsed_packages.items():
        for dep in p_obj["dependencies"]["ros"]:
            parsed_packages[dep]["dependants"].append(p_name)
    for p_obj in parsed_packages.values():
        p_obj["dependants"].sort()
        p_obj["dependants_count"] = len(p_obj["dependants"])

    # Core tier BFS in priority order
    for tier in ("ros_core", "ros_base", "desktop", "desktop_full"):
        if tier not in parsed_packages:
            continue
        seen = set()
        queue = [tier]
        while queue:
            cur = queue.pop(0)
            if cur in seen or cur not in parsed_packages:
                continue
            seen.add(cur)
            if parsed_packages[cur]["core_tier"] is None:
                parsed_packages[cur]["core_tier"] = tier
            queue.extend(parsed_packages[cur]["dependencies"]["ros"])

    return {
        "package_count": len(parsed_packages),
        "repo_count": len(repo_records),
        "failed_repo_count": len(failed_repos),
        "packages": parsed_packages,
        "repos": repo_records,
    }


def generate_invalid_fixtures(base_valid):
    INVALID_DIR.mkdir(parents=True, exist_ok=True)

    # 1. v2_cache.yaml.gz
    v2_data = {
        "type": "cache",
        "version": 2,
        "name": "rolling",
        "distribution_file": base_valid["distribution_file"],
        "release_package_xmls": {
            k: v["package.xml"]
            for k, v in base_valid["release_resources"].items()
            if v.get("package.xml")
        },
        "source_repo_package_xmls": {},
    }
    write_yaml_and_gz(v2_data, gz_path=INVALID_DIR / "v2_cache.yaml.gz")

    # 2. missing_config.yaml
    no_cfg = copy.deepcopy(base_valid)
    del no_cfg["config"]
    write_yaml_and_gz(no_cfg, yaml_path=INVALID_DIR / "missing_config.yaml")

    # 3. extra_top_level_key.yaml
    extra_top = copy.deepcopy(base_valid)
    extra_top["unexpected_extra_key"] = {"hello": "world"}
    write_yaml_and_gz(extra_top, yaml_path=INVALID_DIR / "extra_top_level_key.yaml")

    # 4. missing_repo_ref.yaml
    no_ref = copy.deepcopy(base_valid)
    del no_ref["source_repo_resources"]["rclcpp"]["_ref"]
    write_yaml_and_gz(no_ref, yaml_path=INVALID_DIR / "missing_repo_ref.yaml")

    # 5. bad_failed_repo.yaml
    bad_failed = copy.deepcopy(base_valid)
    bad_failed["failed_source_repos"]["broken_upstream_driver"]["extra_forbidden"] = True
    write_yaml_and_gz(bad_failed, yaml_path=INVALID_DIR / "bad_failed_repo.yaml")


def main():
    with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
        schema = json.load(f)
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)

    dist_metas = {
        "humble": {"distribution_status": "active", "distribution_type": "ros2", "python_version": 3, "ubuntu": "jammy", "bump": 0},
        "jazzy": {"distribution_status": "active", "distribution_type": "ros2", "python_version": 3, "ubuntu": "noble", "bump": 1},
        "rolling": {"distribution_status": "rolling", "distribution_type": "ros2", "python_version": 3, "ubuntu": "noble", "bump": 2},
        "iron": {"distribution_status": "end-of-life", "distribution_type": "ros2", "python_version": 3, "ubuntu": "jammy"},
        "noetic": {"distribution_status": "end-of-life", "distribution_type": "ros1", "python_version": 3, "ubuntu": "focal"},
    }

    # Index file: explicit extended_distribution_cache on humble/rolling/iron/noetic,
    # and ONLY distribution_cache on jazzy to test _derive_extended_cache_url!
    index_data = {
        "type": "index",
        "version": 4,
        "distributions": {
            "humble": {
                "distribution": ["humble/distribution.yaml"],
                "distribution_cache": "humble-cache.yaml.gz",
                "extended_distribution_cache": "humble-extended-cache.yaml.gz",
                "distribution_status": "active",
                "distribution_type": "ros2",
                "python_version": 3,
            },
            "jazzy": {
                "distribution": ["jazzy/distribution.yaml"],
                "distribution_cache": "jazzy-cache.yaml.gz",
                "distribution_status": "active",
                "distribution_type": "ros2",
                "python_version": 3,
            },
            "rolling": {
                "distribution": ["rolling/distribution.yaml"],
                "distribution_cache": "rolling-cache.yaml.gz",
                "extended_distribution_cache": "rolling-extended-cache.yaml.gz",
                "distribution_status": "rolling",
                "distribution_type": "ros2",
                "python_version": 3,
            },
            "iron": {
                "distribution": ["iron/distribution.yaml"],
                "distribution_cache": "iron-cache.yaml.gz",
                "extended_distribution_cache": "iron-extended-cache.yaml.gz",
                "distribution_status": "end-of-life",
                "distribution_type": "ros2",
                "python_version": 3,
            },
            "noetic": {
                "distribution": ["noetic/distribution.yaml"],
                "distribution_cache": "noetic-cache.yaml.gz",
                "extended_distribution_cache": "noetic-extended-cache.yaml.gz",
                "distribution_status": "end-of-life",
                "distribution_type": "ros1",
                "python_version": 3,
            },
        },
    }
    (FIXTURES_DIR / "index-v4.yaml").write_text(
        "%YAML 1.1\n---\n" + yaml.safe_dump(index_data, sort_keys=False),
        encoding="utf-8",
    )

    golden = {
        "default_distro": "rolling",
        "active_ros2_distros": ["humble", "jazzy", "rolling"],
        "all_distros": ["humble", "iron", "jazzy", "noetic", "rolling"],
        "distros": {},
    }

    rolling_cache = None
    for distro, meta in dist_metas.items():
        if distro in ("humble", "jazzy", "rolling"):
            cache_data = build_distro_cache(distro, meta["bump"], meta)
        else:
            cache_data = build_eol_cache(distro, meta["distribution_type"])

        # Validate in-memory before dumping
        validator.validate(cache_data)

        yaml_out = FIXTURES_DIR / f"{distro}-extended-cache.yaml" if distro == "rolling" else None
        gz_out = FIXTURES_DIR / f"{distro}-extended-cache.yaml.gz"
        dumped = write_yaml_and_gz(cache_data, yaml_path=yaml_out, gz_path=gz_out)

        # Verify YAML aliases exist in main active distros and reload cleanly validates
        reloaded = yaml.safe_load(dumped)
        validator.validate(reloaded)
        if distro in ("humble", "jazzy", "rolling"):
            assert "&id" in dumped and "*id" in dumped, f"Expected YAML anchors/aliases in {distro} fixture"

        if distro == "rolling":
            rolling_cache = cache_data

        golden["distros"][distro] = compute_golden_for_distro(distro, reloaded, meta)

    (FIXTURES_DIR / "golden_expected.json").write_text(
        json.dumps(golden, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    generate_invalid_fixtures(rolling_cache)

    # Verify every invalid fixture FAILS Draft202012Validator
    for inv_file in sorted(INVALID_DIR.iterdir()):
        if inv_file.suffix == ".gz":
            raw = gzip.decompress(inv_file.read_bytes()).decode("utf-8")
        else:
            raw = inv_file.read_text(encoding="utf-8")
        obj = yaml.safe_load(raw)
        errors = list(validator.iter_errors(obj))
        assert errors, f"Invalid fixture {inv_file.name} unexpectedly passed schema validation!"
        print(f"Verified invalid fixture {inv_file.name}: {errors[0].message}")

    for distro in ("humble", "jazzy", "rolling", "iron", "noetic"):
        d_info = golden["distros"][distro]
        print(
            f"Generated {distro}: {d_info['package_count']} packages, "
            f"{d_info['repo_count']} repos, {d_info['failed_repo_count']} failed repos"
        )


if __name__ == "__main__":
    main()
