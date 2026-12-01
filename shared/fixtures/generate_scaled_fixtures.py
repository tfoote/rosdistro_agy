#!/usr/bin/env python3
"""Generate a schema-valid scaled ROS Distro V3 extended cache dataset for benchmarking.

By default generates 1,000 packages per distro across humble, jazzy, and rolling
(3,000 total packages) into the requested --output-dir.
"""

import argparse
import gzip
import json
import random
import shutil
import time
from pathlib import Path

import yaml

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "rosdistro_cache_3.schema.json"

_BaseSafeDumper = getattr(yaml, "CSafeDumper", yaml.SafeDumper)


class CacheYamlDumper(_BaseSafeDumper):
    """Matches rosdistro's CacheYamlDumper with YAML &/* aliases for long strings."""

    yaml_alias_min_length = 300

    def __init__(self, *args, **kwargs):
        kwargs["width"] = 10000
        kwargs["allow_unicode"] = True
        super().__init__(*args, **kwargs)

    def ignore_aliases(self, content):
        return not (isinstance(content, str) and len(content) > self.yaml_alias_min_length)


DOMAINS = [
    {
        "prefix": "slam",
        "tags": ["slam", "lidar", "mapping", "localization", "ros2"],
        "desc": "2D and 3D LiDAR SLAM, scan matching, and pose-graph optimization module",
        "deps": ["rclcpp", "sensor_msgs", "geometry_msgs", "nav_msgs", "tf2_ros"],
        "build_type": "ament_cmake",
        "msgs": ["ScanPoseGraph.msg", "SubmapStatus.msg"],
        "srvs": ["SaveSubmap.srv"],
        "actions": [],
        "launches": ["slam_node_launch.py"],
    },
    {
        "prefix": "nav",
        "tags": ["navigation", "planning", "costmap", "path-planning", "ros2"],
        "desc": "Autonomous mobile robot path planning, costmap recovery, and obstacle avoidance",
        "deps": ["rclcpp", "nav2_msgs", "nav_msgs", "geometry_msgs", "tf2_ros"],
        "build_type": "ament_cmake",
        "msgs": ["CostmapDelta.msg"],
        "srvs": ["ComputeGlobalPlan.srv"],
        "actions": ["FollowWaypoints.action"],
        "launches": ["nav_stack_launch.py"],
    },
    {
        "prefix": "vision",
        "tags": ["vision", "perception", "apriltag", "camera", "ros2"],
        "desc": "Camera perception, AprilTag fiducial detection, and calibration utilities",
        "deps": ["rclcpp", "sensor_msgs", "geometry_msgs", "std_msgs"],
        "build_type": "ament_cmake",
        "msgs": ["FiducialDetection.msg"],
        "srvs": ["TriggerCalibration.srv"],
        "actions": [],
        "launches": ["camera_pipeline_launch.py"],
    },
    {
        "prefix": "lidar",
        "tags": ["lidar", "pointcloud", "laserscan", "driver", "ros2"],
        "desc": "3D pointcloud filtering, voxel downsampling, and PointCloud2 to LaserScan conversion",
        "deps": ["rclcpp", "sensor_msgs", "geometry_msgs"],
        "build_type": "ament_cmake",
        "msgs": ["PointCloudStats.msg"],
        "srvs": ["SetScanFilter.srv"],
        "actions": [],
        "launches": ["lidar_filter_launch.py"],
    },
    {
        "prefix": "control",
        "tags": ["control", "ros2_control", "diff-drive", "kinematics", "ros2"],
        "desc": "Real-time differential drive controller, hardware interface, and trajectory PID",
        "deps": ["rclcpp", "controller_interface", "geometry_msgs", "nav_msgs"],
        "build_type": "ament_cmake",
        "msgs": ["WheelState.msg"],
        "srvs": ["SwitchControlMode.srv"],
        "actions": ["ExecuteVelocityProfile.action"],
        "launches": ["controller_manager_launch.py"],
    },
    {
        "prefix": "moveit_arm",
        "tags": ["manipulation", "moveit", "kinematics", "arm", "ros2"],
        "desc": "Robotic arm inverse kinematics, grasp planning, and collision-free trajectory execution",
        "deps": ["rclcpp", "geometry_msgs", "sensor_msgs", "tf2_ros"],
        "build_type": "ament_cmake",
        "msgs": ["GraspCandidate.msg"],
        "srvs": ["ComputeIK.srv"],
        "actions": ["PickAndPlace.action"],
        "launches": ["arm_planner_launch.py"],
    },
    {
        "prefix": "sim_bridge",
        "tags": ["simulation", "gazebo", "physics", "urdf", "ros2"],
        "desc": "Simulation physics bridge, synthetic IMU/camera sensor plugins, and URDF spawner",
        "deps": ["rclpy", "sensor_msgs", "geometry_msgs", "std_msgs"],
        "build_type": "ament_python",
        "msgs": ["WorldClock.msg"],
        "srvs": ["SpawnEntity.srv"],
        "actions": [],
        "launches": ["sim_world_launch.py"],
    },
    {
        "prefix": "fleet_diag",
        "tags": ["diagnostics", "telemetry", "fleet", "monitoring", "ros2"],
        "desc": "Robot fleet diagnostics aggregator, health check publisher, and introspection tools",
        "deps": ["rclpy", "std_msgs"],
        "build_type": "ament_python",
        "msgs": ["FleetHealth.msg"],
        "srvs": ["QueryDiagnostics.srv"],
        "actions": [],
        "launches": ["fleet_monitor_launch.py"],
    },
]

LICENSES = ["Apache-2.0", "BSD-3-Clause", "MIT", "LGPL-2.1-only", "GPL-3.0-only"]
MAINTAINERS = [
    ("Open Robotics", "maintainers@openrobotics.org"),
    ("Steve Macenski", "stevenmacenski@gmail.com"),
    ("Tully Foote", "tfoote@openrobotics.org"),
    ("Perception Team", "perception@example.org"),
    ("Controls Team", "controls@example.org"),
]


def make_config():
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


def make_xml(
    name: str,
    version: str,
    description: str,
    license_id: str,
    maintainer: tuple[str, str],
    build_type: str,
    deps: list[str],
    deprecated: str | None = None,
    plugin_tag: tuple[str, str] | None = None,
) -> str:
    dep_tags = "".join(f"<depend>{d}</depend>" for d in deps)
    dep_comment = (
        f"<!-- Scaled benchmark fixture manifest for {name} targeting modern ROS 2 ecosystems "
        f"with deterministic metadata, licenses, dependencies, and optional plugin exports. -->"
    )
    export_parts = [f"<build_type>{build_type}</build_type>"]
    if deprecated is not None:
        export_parts.append(f"<deprecated>{deprecated}</deprecated>")
    if plugin_tag is not None:
        export_parts.append(f'<{plugin_tag[0]} plugin="{plugin_tag[1]}"/>')
    return (
        f'<?xml version="1.0"?><package format="2">'
        f"<name>{name}</name><version>{version}</version>"
        f"<description>{description}</description>"
        f'<maintainer email="{maintainer[1]}">{maintainer[0]}</maintainer>'
        f"<license>{license_id}</license>"
        f"<buildtool_depend>{build_type}</buildtool_depend>"
        f"{dep_tags}{dep_comment}"
        f"<export>{''.join(export_parts)}</export>"
        f"</package>"
    )


def build_distro_cache(distro: str, packages_per_distro: int) -> tuple[dict, dict]:
    rng = random.Random(f"rosdistro-scaled-{distro}-{packages_per_distro}")
    is_rolling = distro == "rolling"
    ubuntu_codename = "jammy" if distro == "humble" else "noble"
    minor_offset = {"humble": 0, "jazzy": 1, "rolling": 2}.get(distro, 3)

    repositories: dict[str, dict] = {}
    release_resources: dict[str, dict] = {}
    source_repo_resources: dict[str, dict] = {}
    pkg_count = 0

    def add_repo_and_packages(
        repo_name: str,
        url: str,
        branch: str,
        pkgs: list[dict],
        stars: int,
        tags: list[str],
        repo_desc: str,
        released: bool,
        last_commit: str,
        repo_status: str = "maintained",
    ):
        nonlocal pkg_count
        ref = (f"4444{repo_name.encode().hex()}" + "b" * 40)[:40]
        repo_entry: dict = {
            "source": {"type": "git", "url": url, "version": branch},
            "status": repo_status,
        }
        if released:
            repo_entry["release"] = {
                "packages": [p["name"] for p in pkgs],
                "tags": {"release": "release/{distro}/{package}/{version}"},
                "url": url.replace(".git", "-release.git"),
                "version": f"{pkgs[0]['version']}-1",
            }
        repositories[repo_name] = repo_entry

        src_entry: dict = {
            "_ref": ref,
            "_stars": stars,
            "_description": repo_desc,
            "_tags": tags,
            "_last_commit_time": last_commit,
            "_last_update_time": "2026-11-30T23:00:00Z",
            "_readme": (
                f"# {repo_name}\n\n{repo_desc}\n\n"
                + "Detailed documentation, launch instructions, and ROS 2 architectural notes for automated benchmarking.\n" * 4
            ),
            "_contributing": f"# Contributing to {repo_name}\n\nRun colcon test before opening pull requests.\n",
        }

        single_pkg = len(pkgs) == 1
        for p in pkgs:
            if pkg_count >= packages_per_distro:
                break
            pkg_count += 1
            pkg_name = p["name"]
            xml_str = make_xml(
                name=pkg_name,
                version=p["version"],
                description=p["description"],
                license_id=p["license"],
                maintainer=p["maintainer"],
                build_type=p["build_type"],
                deps=p["deps"],
                deprecated=p.get("deprecated"),
                plugin_tag=p.get("plugin_tag"),
            )
            readme_str = (
                f"# {pkg_name}\n\n{p['description']}\n\n"
                f"Tags: {', '.join(tags)}. Build type: {p['build_type']}.\n"
                + "Example launch and configuration parameters for ROS 2 integration and benchmarking.\n" * 4
            )
            changelog_str = f"{pkg_name} ({p['version']})\n* Release update for {distro}.\n"

            rel_pkg_entry = {
                "package.xml": xml_str,
                "README.md": readme_str,
                "CHANGELOG.rst": changelog_str,
            }
            if released:
                release_resources[pkg_name] = rel_pkg_entry

            src_pkg_entry: dict = {
                "package.xml": xml_str,
                "README.md": readme_str,
                "CHANGELOG.rst": changelog_str,
                "launch_files": [f"launch/{x}" for x in p.get("launches", [])],
                "msg_files": [f"msg/{x}" for x in p.get("msgs", [])],
                "srv_files": [f"srv/{x}" for x in p.get("srvs", [])],
                "action_files": [f"action/{x}" for x in p.get("actions", [])],
            }
            pkg_rel_path = "" if single_pkg else pkg_name
            src_entry[pkg_rel_path] = src_pkg_entry

        source_repo_resources[repo_name] = src_entry

    # 1. Add canonical anchor packages so ROS dependency graphs and realistic queries work at scale
    anchor_repos = [
        (
            "common_interfaces",
            "https://github.com/ros2/common_interfaces.git",
            2800,
            ["interfaces", "messages", "ros2"],
            "Core ROS 2 standard message, geometry, navigation, and sensor interfaces",
            True,
            "2026-11-24T12:00:00Z",
            [
                {
                    "name": "std_msgs",
                    "version": f"5.{minor_offset}.0",
                    "description": "Standard ROS messages representing primitive data types and headers.",
                    "license": "Apache-2.0",
                    "maintainer": MAINTAINERS[0],
                    "build_type": "ament_cmake",
                    "deps": [],
                    "msgs": ["Header.msg", "String.msg"],
                },
                {
                    "name": "geometry_msgs",
                    "version": f"5.{minor_offset}.0",
                    "description": "Messages for common geometric primitives such as points, vectors, poses, and twists.",
                    "license": "Apache-2.0",
                    "maintainer": MAINTAINERS[0],
                    "build_type": "ament_cmake",
                    "deps": ["std_msgs"],
                    "msgs": ["PoseStamped.msg", "Twist.msg"],
                },
                {
                    "name": "sensor_msgs",
                    "version": f"5.{minor_offset}.0",
                    "description": "Messages for commonly used sensors including cameras, IMU, LaserScan, and PointCloud2.",
                    "license": "Apache-2.0",
                    "maintainer": MAINTAINERS[0],
                    "build_type": "ament_cmake",
                    "deps": ["std_msgs", "geometry_msgs"],
                    "msgs": ["Image.msg", "Imu.msg", "LaserScan.msg", "PointCloud2.msg"],
                    "srvs": ["SetCameraInfo.srv"],
                },
                {
                    "name": "nav_msgs",
                    "version": f"5.{minor_offset}.0",
                    "description": "Messages for interacting with the navigation stack including Odometry and OccupancyGrid.",
                    "license": "Apache-2.0",
                    "maintainer": MAINTAINERS[0],
                    "build_type": "ament_cmake",
                    "deps": ["std_msgs", "geometry_msgs"],
                    "msgs": ["Odometry.msg", "OccupancyGrid.msg", "Path.msg"],
                    "srvs": ["GetMap.srv"],
                },
            ],
        ),
        (
            "rclcpp",
            "https://github.com/ros2/rclcpp.git",
            4200,
            ["core", "cpp", "client-library", "ros2"],
            "ROS Client Library for C++ supporting nodes, executors, timers, and publishers.",
            True,
            "2026-11-28T15:00:00Z",
            [
                {
                    "name": "rclcpp",
                    "version": f"28.{minor_offset}.0",
                    "description": "The ROS client library in C++ providing node lifecycle, executors, and QoS pub/sub APIs.",
                    "license": "Apache-2.0",
                    "maintainer": MAINTAINERS[0],
                    "build_type": "ament_cmake",
                    "deps": ["std_msgs"],
                }
            ],
        ),
        (
            "rclpy",
            "https://github.com/ros2/rclpy.git",
            2100,
            ["core", "python", "client-library", "ros2"],
            "ROS Client Library for Python.",
            True,
            "2026-11-26T10:00:00Z",
            [
                {
                    "name": "rclpy",
                    "version": f"7.{minor_offset}.0",
                    "description": "Python client library for ROS 2 nodes, parameters, services, and actions.",
                    "license": "Apache-2.0",
                    "maintainer": MAINTAINERS[0],
                    "build_type": "ament_cmake",
                    "deps": ["std_msgs"],
                }
            ],
        ),
        (
            "geometry2",
            "https://github.com/ros2/geometry2.git",
            1950,
            ["tf2", "transforms", "ros2"],
            "ROS 2 transform coordinate library and legacy bridge.",
            True,
            "2026-11-21T08:00:00Z",
            [
                {
                    "name": "tf2_ros",
                    "version": f"0.{36 + minor_offset}.0",
                    "description": "ROS 2 bindings for the tf2 transform library maintaining coordinate frame trees.",
                    "license": "BSD-3-Clause",
                    "maintainer": MAINTAINERS[2],
                    "build_type": "ament_cmake",
                    "deps": ["rclcpp", "geometry_msgs", "sensor_msgs"],
                },
                {
                    "name": "legacy_tf_bridge",
                    "version": "1.2.0",
                    "description": "Deprecated legacy TF1 compatibility transform bridge replaced by tf2_ros.",
                    "license": "BSD-3-Clause",
                    "maintainer": MAINTAINERS[2],
                    "build_type": "ament_cmake",
                    "deps": ["rclcpp", "tf2_ros"],
                    "deprecated": "Use tf2_ros instead",
                },
            ],
        ),
        (
            "variants",
            "https://github.com/ros2/variants.git",
            520,
            ["metapackage", "variants", "ros2"],
            "ROS 2 standard metapackage variants.",
            True,
            "2026-11-15T12:00:00Z",
            [
                {
                    "name": "ros_core",
                    "version": f"0.{10 + minor_offset}.0",
                    "description": "Minimal ROS 2 core metapackage providing client libraries and standard messages.",
                    "license": "Apache-2.0",
                    "maintainer": MAINTAINERS[0],
                    "build_type": "ament_cmake",
                    "deps": ["rclcpp", "rclpy", "std_msgs"],
                },
                {
                    "name": "ros_base",
                    "version": f"0.{10 + minor_offset}.0",
                    "description": "ROS 2 base metapackage extending ros_core with geometry and sensor messages.",
                    "license": "Apache-2.0",
                    "maintainer": MAINTAINERS[0],
                    "build_type": "ament_cmake",
                    "deps": ["ros_core", "geometry_msgs", "sensor_msgs"],
                },
                {
                    "name": "desktop",
                    "version": f"0.{10 + minor_offset}.0",
                    "description": "ROS 2 desktop metapackage adding navigation messages, image processing, and tf2.",
                    "license": "Apache-2.0",
                    "maintainer": MAINTAINERS[0],
                    "build_type": "ament_cmake",
                    "deps": ["ros_base", "nav_msgs", "tf2_ros", "image_proc"],
                },
                {
                    "name": "desktop_full",
                    "version": f"0.{10 + minor_offset}.0",
                    "description": "Full ROS 2 desktop stack including Nav2 and SLAM Toolbox.",
                    "license": "Apache-2.0",
                    "maintainer": MAINTAINERS[0],
                    "build_type": "ament_cmake",
                    "deps": ["desktop", "nav2_bringup", "slam_toolbox"],
                },
            ],
        ),
        (
            "navigation2",
            "https://github.com/ros-navigation/navigation2.git",
            3100,
            ["navigation", "nav2", "planning", "ros2"],
            "ROS 2 Navigation Framework and System.",
            True,
            "2026-11-28T10:00:00Z",
            [
                {
                    "name": "nav2_msgs",
                    "version": f"1.{2 + minor_offset}.0",
                    "description": "Navigation2 messages, services, and NavigateToPose action definitions.",
                    "license": "Apache-2.0",
                    "maintainer": MAINTAINERS[1],
                    "build_type": "ament_cmake",
                    "deps": ["std_msgs", "geometry_msgs", "nav_msgs"],
                    "srvs": ["ClearEntireCostmap.srv"],
                    "actions": ["NavigateToPose.action"],
                },
                {
                    "name": "nav2_core",
                    "version": f"1.{2 + minor_offset}.0",
                    "description": "Core C++ plugin interfaces for Nav2 global planners and controllers.",
                    "license": "Apache-2.0",
                    "maintainer": MAINTAINERS[1],
                    "build_type": "ament_cmake",
                    "deps": ["rclcpp", "nav2_msgs", "tf2_ros"],
                },
                {
                    "name": "nav2_planner",
                    "version": f"1.{2 + minor_offset}.0",
                    "description": "Global path planner server and plugin host computing collision-free trajectories on 2D costmaps.",
                    "license": "Apache-2.0",
                    "maintainer": MAINTAINERS[1],
                    "build_type": "ament_cmake",
                    "deps": ["rclcpp", "nav2_core", "nav2_msgs", "nav_msgs"],
                    "plugin_tag": ("nav2_core", "${prefix}/global_planner_plugin.xml"),
                },
                {
                    "name": "nav2_bt_navigator",
                    "version": f"1.{2 + minor_offset}.0",
                    "description": "Behavior tree coordinator executing NavigateToPose missions across Nav2 servers.",
                    "license": "Apache-2.0",
                    "maintainer": MAINTAINERS[1],
                    "build_type": "ament_cmake",
                    "deps": ["rclcpp", "nav2_msgs", "geometry_msgs"],
                },
                {
                    "name": "nav2_bringup",
                    "version": f"1.{2 + minor_offset}.0",
                    "description": "Launch configurations and bringup scripts for the complete Navigation2 stack.",
                    "license": "Apache-2.0",
                    "maintainer": MAINTAINERS[1],
                    "build_type": "ament_cmake",
                    "deps": ["nav2_planner", "nav2_bt_navigator", "slam_toolbox"],
                    "launches": ["navigation_launch.py", "bringup_launch.py"],
                },
            ],
        ),
        (
            "slam_toolbox",
            "https://github.com/SteveMacenski/slam_toolbox.git",
            2450,
            ["slam", "lidar", "mapping", "ros2"],
            "2D LiDAR SLAM, pose-graph mapping, and map serialization for ROS 2 mobile robots.",
            True,
            "2026-11-27T18:30:00Z",
            [
                {
                    "name": "slam_toolbox",
                    "version": f"2.{7 + minor_offset}.0",
                    "description": "Slam Toolbox provides 2D LiDAR SLAM, pose-graph mapping, localization, and map serialization for ROS 2 mobile robots.",
                    "license": "LGPL-2.1-only",
                    "maintainer": MAINTAINERS[1],
                    "build_type": "ament_cmake",
                    "deps": ["rclcpp", "sensor_msgs", "geometry_msgs", "nav_msgs", "tf2_ros"],
                    "srvs": ["Pause.srv", "SaveMap.srv", "SerializePoseGraph.srv"],
                    "launches": ["online_async_launch.py", "offline_launch.py"],
                }
            ],
        ),
        (
            "apriltag_ros",
            "https://gitlab.com/ros-perception/apriltag_ros.git",
            580,
            ["apriltag", "fiducial", "vision", "perception", "ros2"],
            "ROS 2 wrapper for AprilTag fiducial marker detection and 3D pose estimation.",
            True,
            "2026-11-18T11:00:00Z",
            [
                {
                    "name": "apriltag_ros",
                    "version": "3.3.0",
                    "description": "ROS 2 node performing AprilTag fiducial marker detection on calibrated camera images.",
                    "license": "MIT",
                    "maintainer": MAINTAINERS[3],
                    "build_type": "ament_cmake",
                    "deps": ["rclcpp", "sensor_msgs", "tf2_ros"],
                    "msgs": ["AprilTagDetection.msg", "AprilTagDetectionArray.msg"],
                }
            ],
        ),
        (
            "image_pipeline",
            "https://github.com/ros-perception/image_pipeline.git",
            890,
            ["vision", "camera", "calibration", "ros2"],
            "Image processing pipeline for monocular/stereo camera calibration and rectification.",
            True,
            "2026-11-22T14:00:00Z",
            [
                {
                    "name": "camera_calibration",
                    "version": f"3.{minor_offset}.1",
                    "description": "Monocular and stereo camera calibration utility using checkerboard and fiducial targets.",
                    "license": "BSD-3-Clause",
                    "maintainer": MAINTAINERS[3],
                    "build_type": "ament_python",
                    "deps": ["rclpy", "sensor_msgs"],
                },
                {
                    "name": "image_proc",
                    "version": f"3.{minor_offset}.1",
                    "description": "Single image rectification, debayering, and color processing nodes.",
                    "license": "BSD-3-Clause",
                    "maintainer": MAINTAINERS[3],
                    "build_type": "ament_cmake",
                    "deps": ["rclcpp", "sensor_msgs"],
                },
            ],
        ),
        (
            "ros2_control",
            "https://github.com/ros-controls/ros2_control.git",
            1750,
            ["control", "ros2_control", "hardware", "ros2"],
            "Generic real-time robot control framework for ROS 2.",
            True,
            "2026-11-29T09:15:00Z",
            [
                {
                    "name": "controller_interface",
                    "version": f"4.{minor_offset}.0",
                    "description": "Base C++ classes for real-time ros2_control controllers and hardware interfaces.",
                    "license": "Apache-2.0",
                    "maintainer": MAINTAINERS[4],
                    "build_type": "ament_cmake",
                    "deps": ["rclcpp"],
                },
                {
                    "name": "diff_drive_controller",
                    "version": f"4.{minor_offset}.0",
                    "description": "Differential drive mobile base controller subscribing to geometry_msgs/Twist and publishing wheel odometry.",
                    "license": "Apache-2.0",
                    "maintainer": MAINTAINERS[4],
                    "build_type": "ament_cmake",
                    "deps": ["rclcpp", "controller_interface", "geometry_msgs", "nav_msgs", "tf2_ros"],
                },
            ],
        ),
        (
            "pointcloud_to_laserscan",
            "https://github.com/ros-perception/pointcloud_to_laserscan.git",
            310,
            ["lidar", "pointcloud", "laserscan", "ros2"],
            "Converts 3D PointCloud2 messages into 2D LaserScan projections.",
            False,
            "2026-10-20T07:45:00Z",
            [
                {
                    "name": "pointcloud_to_laserscan",
                    "version": "2.2.0",
                    "description": "Converts 3D PointCloud2 sensor data into 2D LaserScan scans for 2D SLAM and costmaps.",
                    "license": "BSD-3-Clause",
                    "maintainer": MAINTAINERS[3],
                    "build_type": "ament_cmake",
                    "deps": ["rclcpp", "sensor_msgs", "tf2_ros"],
                    "launches": ["sample_pointcloud_to_laserscan_launch.py"],
                }
            ],
        ),
    ]

    for repo_name, url, stars, tags, repo_desc, released, last_commit, pkgs in anchor_repos:
        if pkg_count >= packages_per_distro:
            break
        add_repo_and_packages(repo_name, url, distro if not is_rolling else "main", pkgs, stars, tags, repo_desc, released, last_commit)

    # 2. Generate synthetic domain repositories (2-3 packages per repo on average) up to packages_per_distro
    repo_idx = 0
    while pkg_count < packages_per_distro:
        repo_idx += 1
        dom = DOMAINS[(repo_idx - 1) % len(DOMAINS)]
        repo_name = f"{dom['prefix']}_suite_{repo_idx:04d}"
        org = f"ros-{dom['prefix']}-org"
        url = f"https://github.com/{org}/{repo_name}.git"
        stars = rng.randint(2, 650)
        day = rng.randint(1, 28)
        month = rng.randint(1, 11)
        last_commit = f"2026-{month:02d}-{day:02d}T12:00:00Z"
        released = rng.random() < 0.82
        n_pkgs = min(rng.choice([1, 2, 2, 3, 4]), packages_per_distro - pkg_count)

        pkgs = []
        base_ver = f"{1 + (repo_idx % 4)}.{minor_offset}.{repo_idx % 10}"
        for j in range(n_pkgs):
            suffix = ["core", "msgs", "ros", "bringup"][j] if n_pkgs > 1 else "pkg"
            pkg_name = f"{dom['prefix']}_suite_{repo_idx:04d}_{suffix}" if n_pkgs > 1 else repo_name
            is_msgs_pkg = j == 1 and n_pkgs > 1
            pkg_deps = list(dom["deps"])
            if n_pkgs > 1 and j > 1:
                pkg_deps.append(f"{dom['prefix']}_suite_{repo_idx:04d}_msgs")
            pkgs.append(
                {
                    "name": pkg_name,
                    "version": base_ver,
                    "description": f"{dom['desc']} ({pkg_name} component in {distro}).",
                    "license": rng.choice(LICENSES),
                    "maintainer": rng.choice(MAINTAINERS),
                    "build_type": "ament_cmake" if is_msgs_pkg else dom["build_type"],
                    "deps": sorted(set(pkg_deps)),
                    "msgs": dom["msgs"] if is_msgs_pkg or n_pkgs == 1 else [],
                    "srvs": dom["srvs"] if is_msgs_pkg or (n_pkgs == 1 and repo_idx % 2 == 0) else [],
                    "actions": dom["actions"] if is_msgs_pkg and dom["actions"] else [],
                    "launches": dom["launches"] if (j == n_pkgs - 1 and repo_idx % 3 == 0) else [],
                    "deprecated": "Replaced by newer suite" if repo_idx % 25 == 0 and j == 0 else None,
                }
            )

        add_repo_and_packages(
            repo_name=repo_name,
            url=url,
            branch="main" if is_rolling else distro,
            pkgs=pkgs,
            stars=stars,
            tags=dom["tags"],
            repo_desc=f"{dom['desc']} — repository {repo_idx:04d}.",
            released=released,
            last_commit=last_commit,
            repo_status="maintained" if repo_idx % 17 != 0 else "developed",
        )

    cache_doc = {
        "type": "cache",
        "version": 3,
        "name": distro,
        "config": make_config(),
        "distribution_file": {
            "type": "distribution",
            "version": 2,
            "release_platforms": {"ubuntu": [ubuntu_codename]},
            "repositories": repositories,
        },
        "release_resources": release_resources,
        "source_repo_resources": source_repo_resources,
        "failed_source_repos": {
            "broken_scaled_repo": {
                "url": "https://github.com/example-broken/broken_scaled_repo.git",
                "version": "main",
                "failed_at": "2026-11-30T23:05:00Z",
                "permanent": True,
                "error": "HTTP Error 404: Not Found",
            }
        },
    }

    index_entry = {
        "distribution": [f"{distro}/distribution.yaml"],
        "distribution_cache": f"{distro}-cache.yaml.gz",
        "extended_distribution_cache": f"{distro}-extended-cache.yaml.gz",
        "distribution_status": "rolling" if is_rolling else "active",
        "distribution_type": "ros2",
        "python_version": 3,
    }
    return cache_doc, index_entry


def main():
    parser = argparse.ArgumentParser(description="Generate scaled V3 extended cache benchmark fixtures.")
    parser.add_argument("--output-dir", required=True, help="Directory to write generated fixtures.")
    parser.add_argument("--packages-per-distro", type=int, default=1000, help="Packages per distro (default: 1000).")
    parser.add_argument(
        "--distros",
        default="humble,jazzy,rolling",
        help="Comma-separated distro list (default: humble,jazzy,rolling).",
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Validate every generated cache against shared/rosdistro_cache_3.schema.json.",
    )
    args = parser.parse_args()

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    distros = [d.strip() for d in args.distros.split(",") if d.strip()]

    validator = None
    if args.validate:
        from jsonschema import Draft202012Validator

        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        validator = Draft202012Validator(schema)

    t0 = time.perf_counter()
    index_distributions = {}
    total_pkgs = 0

    for distro in distros:
        cache_doc, index_entry = build_distro_cache(distro, args.packages_per_distro)
        if validator is not None:
            validator.validate(cache_doc)
        index_distributions[distro] = index_entry
        yaml_text = yaml.dump(
            cache_doc,
            Dumper=CacheYamlDumper,
            sort_keys=False,
            default_flow_style=False,
            width=10000,
        )
        out_file = out_dir / f"{distro}-extended-cache.yaml.gz"
        with gzip.open(out_file, "wb", compresslevel=6) as f:
            f.write(yaml_text.encode("utf-8"))
        pkg_n = sum(
            len([k for k in v.keys() if not k.startswith("_")])
            for v in cache_doc["source_repo_resources"].values()
        )
        total_pkgs += pkg_n
        print(
            f"Generated {out_file.name}: {pkg_n} pkgs, "
            f"{len(cache_doc['distribution_file']['repositories'])} repos, "
            f"{out_file.stat().st_size / 1024:.1f} KiB"
        )

    index_doc = {
        "type": "index",
        "version": 4,
        "distributions": index_distributions,
    }
    (out_dir / "index-v4.yaml").write_text(
        yaml.safe_dump(index_doc, sort_keys=False),
        encoding="utf-8",
    )
    elapsed = time.perf_counter() - t0
    print(f"Done: {total_pkgs} total packages across {len(distros)} distros in {elapsed:.2f}s -> {out_dir}")


if __name__ == "__main__":
    main()
