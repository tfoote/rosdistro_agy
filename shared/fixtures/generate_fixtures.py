#!/usr/bin/env python3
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

"""Generate deterministic offline Format 3 JSON + gzip colocated extended cache fixtures,
negative fixtures, and catkin_pkg-derived golden_expected.json for cross-implementation conformance.
"""

import copy
import gzip
import json
from pathlib import Path
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

from catkin_pkg.package import parse_package_string
from jsonschema import Draft202012Validator
import yaml

FIXTURES_DIR = Path(__file__).resolve().parent
INVALID_DIR = FIXTURES_DIR / "invalid"
SCHEMA_PATH = FIXTURES_DIR.parent / "rosdistro_cache_3.schema.json"


def compress_gzip(data_bytes: bytes) -> bytes:
    return gzip.compress(data_bytes, compresslevel=9, mtime=0)


def decompress_gzip(data_bytes: bytes) -> bytes:
    return gzip.decompress(data_bytes)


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
            "msg_definitions": {"enabled": True},
            "srv_definitions": {"enabled": True},
            "action_definitions": {"enabled": True},
            "plugin_definitions": {"enabled": True},
            "launch_summaries": {"enabled": True},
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
        "permanent_failure_retry_delta": 604800,
        "limit": None,
        "rosdep": {
            "enabled": True,
            "sources": [
                "rosdep/osx-homebrew.yaml",
                "rosdep/base.yaml",
                "rosdep/python.yaml",
                "rosdep/ruby.yaml",
            ],
            "platforms": "all",
            "limit": None,
            "min_update_delta": 86400,
            "debian_base_url": "https://packages.debian.org",
            "ubuntu_base_url": "https://packages.ubuntu.com",
            "pypi_base_url": "https://pypi.org/pypi",
            "debian_fallback_release": "stable",
        },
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
    return "".join(parts)


def make_slam_truncated_readme():
    lines = [
        "# slam_toolbox",
        "",
        "Lifelong 2D LiDAR SLAM and pose-graph optimization for ROS 2 robots.",
        "Supports synchronous, asynchronous, localization, and lifelong mapping modes using LaserScan data.",
        "",
        "## Features",
    ]
    for i in range(1, 95):
        lines.append(
            f"- Slam Toolbox configuration and tuning parameter #{i:02d}: map_update_interval and loop_search_maximum_distance"
        )
    assert len(lines) == 100
    return "\n".join(lines), {"kept_lines": 100, "total_lines": 185}


def make_truncated_doc(title, body, kept_lines=20, total_lines=75):
    lines = [f"# {title}", "", body, ""]
    while len(lines) < kept_lines:
        lines.append(f"- Documentation item #{len(lines):02d} describing {title} usage and parameters.")
    assert len(lines) == kept_lines
    return "\n".join(lines), {"kept_lines": kept_lines, "total_lines": total_lines}


def make_long_readme(title, body):
    return f"# {title}\n\n{body}\n\n" + (
        "## Usage\n\nLaunch or compose this package inside your ROS 2 workspace with colcon build "
        "and inspect available topics, services, actions, and parameters using standard ros2 CLI tools.\n\n"
        "## Architecture\n\nDesigned for modular composition, deterministic lifecycle transitions, and clean "
        "interoperability across standard ROS 2 interfaces and message schemas.\n"
    )


def build_rosdep_resources(ubuntu_codename):
    ts = "2026-12-01T00:00:00Z"
    sources = [
        "https://raw.githubusercontent.com/ros/rosdistro/master/rosdep/osx-homebrew.yaml",
        "https://raw.githubusercontent.com/ros/rosdistro/master/rosdep/base.yaml",
        "https://raw.githubusercontent.com/ros/rosdistro/master/rosdep/python.yaml",
        "https://raw.githubusercontent.com/ros/rosdistro/master/rosdep/ruby.yaml",
    ]
    provider_state = {
        f"apt:ubuntu:{ubuntu_codename}": {"last_update_time": ts, "status": "ok"},
        "apt:debian:bookworm": {"last_update_time": ts, "status": "ok"},
        "pip": {
            "numpy": {"last_update_time": ts, "status": "ok"},
            "some-py-pkg": {"last_update_time": ts, "status": "ok"},
        },
    }
    keys = {
        "eigen": {
            "raw": {
                "debian": ["libeigen3-dev"],
                "ubuntu": ["libeigen3-dev"],
                "fedora": ["eigen3-devel"],
                "rhel": {"8": ["eigen3-devel"], "9": ["eigen3-devel"]},
                "opensuse": {"15.5": ["eigen3-devel"]},
            },
            "resolved": {
                "debian": {
                    "*": {
                        "apt": {
                            "packages": {
                                "libeigen3-dev": {
                                    "description": "lightweight C++ template library for linear algebra",
                                    "version": "3.4.0-4",
                                    "url": "https://packages.debian.org/bookworm/libeigen3-dev",
                                }
                            }
                        }
                    }
                },
                "ubuntu": {
                    ubuntu_codename: {
                        "apt": {
                            "packages": {
                                "libeigen3-dev": {
                                    "description": "lightweight C++ template library for linear algebra",
                                    "version": "3.4.0-4",
                                    "url": f"https://packages.ubuntu.com/{ubuntu_codename}/libeigen3-dev",
                                }
                            }
                        }
                    }
                },
                "fedora": {
                    "40": {"dnf": {"packages": {"eigen3-devel": {}}}}
                },
                "rhel": {
                    "8": {"dnf": {"packages": {"eigen3-devel": {}}}},
                    "9": {"dnf": {"packages": {"eigen3-devel": {}}}},
                },
                "opensuse": {
                    "15.5": {"zypper": {"packages": {"eigen3-devel": {}}}}
                },
            },
        },
        "libopencv-dev": {
            "raw": {
                "debian": {"bookworm": ["libopencv-dev"], "*": ["libopencv-dev"]},
                "ubuntu": ["libopencv-dev"],
                "fedora": {"40": ["opencv-devel"]},
            },
            "resolved": {
                "debian": {
                    "bookworm": {
                        "apt": {
                            "packages": {
                                "libopencv-dev": {
                                    "description": "development files for opencv",
                                    "version": "4.6.0+dfsg-12",
                                    "url": "https://packages.debian.org/bookworm/libopencv-dev",
                                }
                            }
                        }
                    },
                    "*": {
                        "apt": {
                            "packages": {
                                "libopencv-dev": {
                                    "description": "development files for opencv",
                                    "version": "4.6.0",
                                    "url": "https://packages.debian.org/stable/libopencv-dev",
                                }
                            }
                        }
                    },
                },
                "ubuntu": {
                    ubuntu_codename: {
                        "apt": {
                            "packages": {
                                "libopencv-dev": {
                                    "description": "development files for opencv",
                                    "version": "4.6.0+dfsg-13build1",
                                    "url": f"https://packages.ubuntu.com/{ubuntu_codename}/libopencv-dev",
                                }
                            }
                        }
                    }
                },
                "fedora": {"40": {"dnf": {"packages": {"opencv-devel": {}}}}},
            },
        },
        "python3-numpy": {
            "raw": {
                "debian": ["python3-numpy"],
                "ubuntu": ["python3-numpy"],
                "*": {"pip": {"packages": ["numpy"]}},
            },
            "resolved": {
                "debian": {
                    "*": {
                        "apt": {
                            "packages": {
                                "python3-numpy": {
                                    "description": "Fast array facility to the Python 3 language",
                                    "version": "1:1.26.4",
                                    "url": "https://packages.debian.org/bookworm/python3-numpy",
                                }
                            }
                        }
                    }
                },
                "ubuntu": {
                    ubuntu_codename: {
                        "apt": {
                            "packages": {
                                "python3-numpy": {
                                    "description": "Numerical Python adds a fast array facility to the Python 3 language",
                                    "version": "1:1.26.4-1ubuntu4",
                                    "url": f"https://packages.ubuntu.com/{ubuntu_codename}/python3-numpy",
                                }
                            }
                        }
                    }
                },
                "*": {
                    "*": {
                        "pip": {
                            "packages": {
                                "numpy": {
                                    "description": "Fundamental package for array computing in Python",
                                    "version": "1.26.4",
                                    "url": "https://pypi.org/project/numpy/",
                                    "homepage": "https://numpy.org",
                                    "license": "BSD-3-Clause",
                                }
                            }
                        }
                    }
                },
            },
        },
        "behaviortree_cpp_v3": {
            "raw": {
                "ubuntu": {
                    "jammy": ["ros-humble-behaviortree-cpp-v3"],
                    "noble": None,
                },
                "debian": {"bookworm": None},
            },
            "resolved": {
                "ubuntu": {
                    "jammy": {
                        "apt": {
                            "packages": {
                                "ros-humble-behaviortree-cpp-v3": {
                                    "description": "BehaviorTree.CPP v3 library for ROS 2 navigation",
                                    "version": "3.8.6-1",
                                    "url": "https://packages.ubuntu.com/jammy/ros-humble-behaviortree-cpp-v3",
                                }
                            }
                        }
                    },
                    "noble": None,
                },
                "debian": {"bookworm": None},
            },
        },
        "libusb-1.0-dev": {
            "raw": {"ubuntu": ["libusb-1.0-0-dev"], "debian": ["libusb-1.0-0-dev"]},
            "resolved": {
                "debian": {
                    "*": {
                        "apt": {
                            "packages": {
                                "libusb-1.0-0-dev": {
                                    "description": "userspace USB programming library development files",
                                    "version": "2:1.0.27-1",
                                    "url": "https://packages.debian.org/bookworm/libusb-1.0-0-dev",
                                }
                            }
                        }
                    }
                },
                "ubuntu": {
                    ubuntu_codename: {
                        "apt": {
                            "packages": {
                                "libusb-1.0-0-dev": {
                                    "description": "userspace USB programming library development files",
                                    "version": "2:1.0.27-1build1",
                                    "url": f"https://packages.ubuntu.com/{ubuntu_codename}/libusb-1.0-0-dev",
                                }
                            }
                        }
                    }
                },
            },
        },
        "spdlog": {
            "raw": {"ubuntu": ["libspdlog-dev"], "debian": ["libspdlog-dev"]},
            "resolved": {
                "ubuntu": {
                    ubuntu_codename: {
                        "apt": {
                            "packages": {
                                "libspdlog-dev": {
                                    "description": "Very fast, header-only/compiled C++ logging library",
                                    "version": "1:1.12.0",
                                    "url": f"https://packages.ubuntu.com/{ubuntu_codename}/libspdlog-dev",
                                }
                            }
                        }
                    }
                }
            },
        },
        "unused_rosdep_key_demo": {
            "raw": {"ubuntu": ["libfoo-unused-dev"]},
            "resolved": {
                "ubuntu": {
                    ubuntu_codename: {
                        "apt": {
                            "packages": {
                                "libfoo-unused-dev": {
                                    "description": "Unused system dependency for testing used_only filter",
                                    "version": "1.0.0",
                                    "url": f"https://packages.ubuntu.com/{ubuntu_codename}/libfoo-unused-dev",
                                }
                            }
                        }
                    }
                }
            },
        },
        "wildcard_only_dep": {
            "raw": {"*": {"pip": {"packages": ["some-py-pkg"]}}},
            "resolved": {
                "*": {
                    "*": {
                        "pip": {
                            "packages": {
                                "some-py-pkg": {
                                    "description": "Cross-platform Python package resolved via wildcard OS",
                                    "version": "0.5.0",
                                    "url": "https://pypi.org/project/some-py-pkg/",
                                }
                            }
                        }
                    }
                }
            },
        },
    }
    return {
        "last_update_time": ts,
        "sources": sources,
        "provider_state": provider_state,
        "keys": keys,
    }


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

    # 2. rclcpp (format 3 with conditions)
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

    # 6. slam_toolbox (structured truncation on README.md, NO sentinel line)
    slam_xml = make_pkg_xml_v2(
        "slam_toolbox", ver("2.7.0"),
        "Slam Toolbox provides 2D LiDAR SLAM, pose-graph mapping, localization, and map serialization for ROS 2 mobile robots.",
        ["LGPL-2.1-only"], nav_maint,
        authors=[("Steve Macenski", "stevenmacenski@gmail.com"), ("Alexey Merzlyakov", None)],
        urls=[("website", "https://github.com/SteveMacenski/slam_toolbox")],
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["rclcpp", "sensor_msgs", "nav_msgs", "geometry_msgs", "tf2_ros"], "build_depend": ["eigen", "suitesparse"]},
    )
    slam_readme, slam_readme_trunc = make_slam_truncated_readme()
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

    # 8. image_pipeline (image_proc also carries CMake-only pluginlib export)
    camera_cal_xml = make_pkg_xml_v2(
        "camera_calibration", ver("3.0.0"),
        "Monocular and stereo camera calibration tools using checkerboard and ChArUco targets in ROS 2.",
        ["BSD-3-Clause"], [("Vincent Rabaud", "vincent.rabaud@gmail.com")],
        build_type="ament_python",
        deps={"buildtool_depend": ["ament_python"], "exec_depend": ["rclpy", "sensor_msgs", "std_msgs", "python3-opencv"]},
    )
    image_proc_xml = make_pkg_xml_v2(
        "image_proc", ver("3.0.0"),
        "Single image rectification, debayering, and color processing composable nodelet plugins for camera sensor pipelines.",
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

    # 10. tf_tools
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

    # 11. vendor_lidar_sdk (release-only)
    vendor_lidar_xml = make_pkg_xml_v2(
        "vendor_lidar_driver", ver("1.4.0"),
        "Third-party vendor 2D/3D LiDAR ROS 2 driver packaged from upstream binary/tarball release manifests.",
        ["Proprietary", "BSD-2-Clause"], [("Vendor Robotics", "support@vendor-lidar.example.com")],
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["rclcpp", "sensor_msgs"], "build_depend": ["libusb-1.0-dev"]},
    )
    vendor_lidar_readme = make_long_readme("vendor_lidar_driver", "Third-party release-only driver publishing `sensor_msgs/LaserScan` and `PointCloud2` topics over USB/Ethernet.")

    # 12. doc_only_perception (doc-only repo, truncated root readme and contributing)
    pc2scan_xml = make_pkg_xml_v2(
        "pointcloud_to_laserscan", ver("2.0.0"),
        "Converts a 3D PointCloud2 sensor message into a 2D LaserScan for planar SLAM and costmap navigation.",
        ["BSD-3-Clause"], [("Paul Bovbel", "paul@bovbel.com")],
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["rclcpp", "sensor_msgs", "tf2_ros"]},
    )
    pc2scan_root_readme, pc2scan_root_trunc = make_truncated_doc(
        "pointcloud_to_laserscan",
        "Repository-root README for `pointcloud_to_laserscan`, projecting 3D `PointCloud2` clouds into 2D `LaserScan` slices.",
        kept_lines=20,
        total_lines=75,
    )
    pc2scan_contributing, pc2scan_contrib_trunc = make_truncated_doc(
        "Contributing to pointcloud_to_laserscan",
        "Send PRs with unit tests covering vertical angle slice projections and QoS tuning.",
        kept_lines=10,
        total_lines=32,
    )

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

    # 14. rolling_experimental (rolling only, CMake-only pluginlib export)
    mppi_xml = make_pkg_xml_v2(
        "mppi_experimental_controller", ver("0.2.0"),
        "Experimental GPU-accelerated MPPI local trajectory controller plugin for Navigation2 in ROS 2 Rolling.",
        ["Apache-2.0"], nav_maint,
        deps={"buildtool_depend": ["ament_cmake"], "depend": ["rclcpp", "nav2_core", "geometry_msgs"]},
        plugins=None,
    )

    # Interface definitions & plugin XMLs & launch summaries
    laserscan_def = (
        "# Single scan from a planar laser range-finder\n"
        "std_msgs/Header header\n"
        "float32 angle_min\n"
        "float32 angle_max\n"
        "float32 angle_increment\n"
        "float32 range_min\n"
        "float32 range_max\n"
        "float32[] ranges\n"
        "float32[] intensities"
    )
    pointcloud2_def = (
        "# N-dimensional point cloud data\n"
        "std_msgs/Header header\n"
        "uint32 height\n"
        "uint32 width\n"
        "bool is_dense\n"
        "uint8[] data"
    )
    image_def = (
        "# Uncompressed camera image\n"
        "std_msgs/Header header\n"
        "uint32 height\n"
        "uint32 width\n"
        "string encoding\n"
        "uint8[] data"
    )
    imu_def = (
        "# Inertial measurement unit sample\n"
        "std_msgs/Header header\n"
        "geometry_msgs/Quaternion orientation\n"
        "geometry_msgs/Vector3 angular_velocity\n"
        "geometry_msgs/Vector3 linear_acceleration"
    )
    nav_action_def = (
        "# Goal definition\n"
        "geometry_msgs/PoseStamped pose\n"
        "string behavior_tree\n"
        "---\n"
        "# Result definition\n"
        "std_msgs/Empty result\n"
        "uint16 error_code\n"
        "---\n"
        "# Feedback definition\n"
        "geometry_msgs/PoseStamped current_pose\n"
        "float32 distance_remaining"
    )
    clear_costmap_srv_def = (
        "# Clear entire costmap layers\n"
        "std_msgs/Empty request\n"
        "---\n"
        "std_msgs/Empty response"
    )
    nav_plugin_xml = (
        '<?xml version="1.0" ?>'
        '<library path="nav2_navfn_planner">'
        '<class name="nav2_navfn_planner/NavfnPlanner" type="nav2_navfn_planner::NavfnPlanner" '
        'base_class_type="nav2_core::GlobalPlanner">'
        "<description>Computes collision-free Dijkstra and A-star global paths on 2D costmaps.</description>"
        "</class>"
        "</library>"
    )
    diff_drive_plugin_xml = (
        '<?xml version="1.0" ?>'
        "<class_libraries>"
        '<library path="diff_drive_controller">'
        '<class type="diff_drive_controller::DiffDriveController" '
        'base_class_type="controller_interface::ControllerInterface">'
        "<description>Differential drive wheel kinematics controller with odometry publishing.</description>"
        "</class>"
        "</library>"
        "</class_libraries>"
    )
    image_proc_cmake_plugin_xml = (
        '<?xml version="1.0" ?>'
        '<library path="image_proc">'
        '<class name="image_proc::RectifyNode" type="image_proc::RectifyNode" '
        'base_class_type="rclcpp::Node">'
        "<description>Rectifies raw camera images using lens distortion calibration parameters.</description>"
        "</class>"
        "</library>"
    )
    mppi_cmake_plugin_xml = (
        '<?xml version="1.0" ?>'
        '<library path="nav2_mppi_controller">'
        '<class name="nav2_mppi_controller::MPPIController" type="nav2_mppi_controller::MPPIController" '
        'base_class_type="nav2_core::Controller">'
        "<description>Sampling-based Model Predictive Path Integral local trajectory controller.</description>"
        "</class>"
        "</library>"
    )

    nav_launch_summary = {
        "format": "python",
        "description": "Launch Navigation2 planner, controller, and behavior tree navigator servers.",
        "args": [
            {
                "name": "autostart",
                "default": "true",
                "description": "Automatically startup the nav2 lifecycle stack",
                "choices": ["true", "false"],
            },
            {
                "name": "params_file",
                "default": "nav2_params.yaml",
                "description": "Full path to the ROS 2 parameters file",
            },
            {
                "name": "use_sim_time",
                "default": "false",
                "description": "Use simulation (Gazebo) clock if true",
            },
        ],
        "nodes": [
            {"package": "nav2_bt_navigator", "executable": "bt_navigator", "plugin": None, "name": "bt_navigator"},
            {"package": "nav2_planner", "executable": "planner_server", "plugin": None, "name": "planner_server"},
            {"package": "nav2_controller", "executable": None, "plugin": "nav2_controller::ControllerServer", "name": "controller_server"},
        ],
        "includes": ["nav2_bringup/launch/localization_launch.xml"],
    }
    bringup_launch_summary = {
        "format": "python",
        "description": "Bring up full Navigation2 stack including SLAM and localization.",
        "args": [
            {"name": "slam", "default": "False", "description": "Whether to run SLAM"},
            {"name": "use_sim_time", "default": "False", "description": "Use simulation clock"},
        ],
        "nodes": [
            {"package": "slam_toolbox", "executable": "async_slam_toolbox_node", "plugin": None, "name": "slam_toolbox"}
        ],
        "includes": [
            "nav2_bringup/launch/navigation_launch.py",
            "nav2_bringup/launch/localization_launch.xml",
        ],
    }
    localization_xml_summary = {
        "format": "xml",
        "description": "AMCL particle-filter localization and map_server lifecycle bringup.",
        "args": [
            {"name": "map", "default": "turtlebot3_world.yaml", "description": "Full path to map yaml file"},
            {"name": "use_sim_time", "default": "false", "description": None},
        ],
        "nodes": [
            {"package": "nav2_amcl", "executable": "amcl", "plugin": None, "name": "amcl"},
            {"package": "nav2_map_server", "executable": "map_server", "plugin": None, "name": "map_server"},
        ],
        "includes": [],
    }
    non_launch_yaml_summary = {
        "format": "yaml",
        "description": None,
        "args": [],
        "nodes": [],
        "includes": [],
    }
    slam_online_summary = {
        "format": "python",
        "description": "Launch online asynchronous 2D LiDAR SLAM node.",
        "args": [
            {"name": "slam_params_file", "default": "mapper_params_online_async.yaml", "description": "Path to slam_toolbox params"}
        ],
        "nodes": [
            {"package": "slam_toolbox", "executable": "async_slam_toolbox_node", "plugin": None, "name": "slam_toolbox"}
        ],
        "includes": [],
    }
    slam_offline_summary = {
        "format": "python",
        "description": "Launch offline bag-replay 2D LiDAR SLAM node.",
        "args": [
            {"name": "use_sim_time", "default": "true", "description": "Replay clock"}
        ],
        "nodes": [
            {"package": "slam_toolbox", "executable": "sync_slam_toolbox_node", "plugin": None, "name": "slam_toolbox"}
        ],
        "includes": [],
    }
    apriltag_yaml_summary = {
        "format": "yaml",
        "description": "Detect 36h11 AprilTag fiducials on rectified camera stream.",
        "args": [
            {"name": "camera_name", "default": "/camera", "description": "Camera namespace"},
            {"name": "family", "default": "36h11", "description": "Tag family", "choices": ["36h11", "25h9", "16h5"]},
        ],
        "nodes": [
            {"package": "apriltag_ros", "executable": "apriltag_node", "plugin": None, "name": "apriltag"}
        ],
        "includes": [],
    }
    pc2scan_launch_summary = {
        "format": "python",
        "description": "Sample PointCloud2 to LaserScan node launch file.",
        "args": [
            {"name": "scanner", "default": "scanner", "description": "Namespace for sample topics"}
        ],
        "nodes": [
            {"package": "pointcloud_to_laserscan", "executable": "pointcloud_to_laserscan_node", "plugin": None, "name": "pointcloud_to_laserscan"}
        ],
        "includes": [],
    }

    ts_update = "2026-11-30T23:00:00Z"

    def rel_pkg(version_str, pkg_xml, readme=None, changelog=None, truncation=None):
        entry = {
            "version": version_str,
            "package.xml": pkg_xml,
            "README.md": readme,
            "CHANGELOG.rst": changelog,
        }
        if truncation:
            entry["truncation"] = truncation
        return entry

    repositories = {
        "variants": {
            "distribution": {
                "source": {"type": "git", "url": "https://github.com/ros2/variants.git", "version": branch},
                "release": {
                    "packages": ["ros_core", "ros_base", "desktop", "desktop_full"],
                    "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                    "url": "https://github.com/ros2-gbp/variants-release.git",
                    "version": f"{ver('0.10.0')}-1",
                },
                "status": "maintained",
            },
            "metadata": {
                "ref": sha("variants"),
                "last_update_time": ts_update,
                "stars": 180,
                "description": "ROS 2 metapackage variants (ros_core, ros_base, desktop, desktop_full)",
                "tags": ["variants", "metapackages", "ros2"],
                "last_commit_time": "2026-10-01T08:00:00Z",
            },
            "packages": {
                "ros_core": {
                    "release": rel_pkg(f"{ver('0.10.0')}-1", ros_core_xml),
                    "source": {"package_path": "ros_core", "package.xml": ros_core_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
                },
                "ros_base": {
                    "release": rel_pkg(f"{ver('0.10.0')}-1", ros_base_xml),
                    "source": {"package_path": "ros_base", "package.xml": ros_base_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
                },
                "desktop": {
                    "release": rel_pkg(f"{ver('0.10.0')}-1", desktop_xml),
                    "source": {"package_path": "desktop", "package.xml": desktop_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
                },
                "desktop_full": {
                    "release": rel_pkg(f"{ver('0.10.0')}-1", desktop_full_xml),
                    "source": {"package_path": "desktop_full", "package.xml": desktop_full_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
                },
            },
        },
        "rclcpp": {
            "distribution": {
                "source": {"type": "git", "url": "https://github.com/ros2/rclcpp.git", "version": branch},
                "release": {
                    "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                    "url": "https://github.com/ros2-gbp/rclcpp-release.git",
                    "version": f"{ver('21.0.0')}-1",
                },
                "status": "maintained",
            },
            "metadata": {
                "ref": sha("rclcpp"),
                "last_update_time": ts_update,
                "stars": 950,
                "description": "rclcpp (ROS Client Library for C++)",
                "tags": ["cpp", "client-library", "ros2"],
                "last_commit_time": "2026-11-28T15:30:00Z",
            },
            "packages": {
                "rclcpp": {
                    "release": rel_pkg(f"{ver('21.0.0')}-1", rclcpp_xml, readme=rclcpp_readme),
                    "source": {"package_path": "rclcpp", "package.xml": rclcpp_xml, "README.md": rclcpp_readme, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
                },
            },
        },
        "rclpy": {
            "distribution": {
                "source": {"type": "git", "url": "https://github.com/ros2/rclpy.git", "version": branch},
                "release": {
                    "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                    "url": "https://github.com/ros2-gbp/rclpy-release.git",
                    "version": f"{ver('5.0.0')}-1",
                },
                "status": "maintained",
            },
            "metadata": {
                "ref": sha("rclpy"),
                "last_update_time": ts_update,
                "stars": 620,
                "description": "rclpy (ROS Client Library for Python)",
                "tags": ["python", "client-library", "ros2"],
                "last_commit_time": "2026-11-26T11:20:00Z",
            },
            "packages": {
                "rclpy": {
                    "release": rel_pkg(f"{ver('5.0.0')}-1", rclpy_xml, readme=rclpy_readme),
                    "source": {"package_path": "rclpy", "package.xml": rclpy_xml, "README.md": rclpy_readme, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
                },
            },
        },
        "common_interfaces": {
            "distribution": {
                "source": {"type": "git", "url": "https://github.com/ros2/common_interfaces.git", "version": branch},
                "release": {
                    "packages": ["std_msgs", "geometry_msgs", "sensor_msgs", "nav_msgs"],
                    "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                    "url": "https://github.com/ros2-gbp/common_interfaces-release.git",
                    "version": f"{ver('4.2.0')}-1",
                },
                "status": "maintained",
            },
            "metadata": {
                "ref": sha("common_interfaces"),
                "last_update_time": ts_update,
                "stars": 510,
                "description": "Standard ROS 2 messages and services for robotics",
                "tags": ["messages", "interfaces", "ros2"],
                "last_commit_time": "2026-11-22T09:00:00Z",
            },
            "packages": {
                "std_msgs": {
                    "release": rel_pkg(f"{ver('4.2.0')}-1", std_msgs_xml),
                    "source": {
                        "package_path": "std_msgs",
                        "package.xml": std_msgs_xml,
                        "launch_files": [],
                        "msg_files": ["msg/Bool.msg", "msg/Header.msg", "msg/String.msg"],
                        "srv_files": [],
                        "action_files": [],
                        "msg_definitions": {
                            "msg/Bool.msg": "bool data",
                            "msg/Header.msg": "builtin_interfaces/Time stamp\nstring frame_id",
                            "msg/String.msg": "string data",
                        },
                    },
                },
                "geometry_msgs": {
                    "release": rel_pkg(f"{ver('4.2.0')}-1", geometry_msgs_xml),
                    "source": {
                        "package_path": "geometry_msgs",
                        "package.xml": geometry_msgs_xml,
                        "launch_files": [],
                        "msg_files": ["msg/PoseStamped.msg", "msg/TransformStamped.msg", "msg/Twist.msg"],
                        "srv_files": [],
                        "action_files": [],
                        "msg_definitions": {
                            "msg/PoseStamped.msg": "std_msgs/Header header\nPose pose",
                            "msg/TransformStamped.msg": "std_msgs/Header header\nstring child_frame_id\nTransform transform",
                            "msg/Twist.msg": "Vector3 linear\nVector3 angular",
                        },
                    },
                },
                "sensor_msgs": {
                    "release": rel_pkg(f"{ver('4.2.0')}-1", sensor_msgs_xml),
                    "source": {
                        "package_path": "sensor_msgs",
                        "package.xml": sensor_msgs_xml,
                        "launch_files": [],
                        "msg_files": ["msg/Image.msg", "msg/Imu.msg", "msg/LaserScan.msg", "msg/PointCloud2.msg"],
                        "srv_files": ["srv/SetCameraInfo.srv"],
                        "action_files": [],
                        "msg_definitions": {
                            "msg/Image.msg": image_def,
                            "msg/Imu.msg": imu_def,
                            "msg/LaserScan.msg": laserscan_def,
                            "msg/PointCloud2.msg": pointcloud2_def,
                        },
                        "srv_definitions": {
                            "srv/SetCameraInfo.srv": "sensor_msgs/CameraInfo camera_info\n---\nbool success\nstring status_message",
                        },
                    },
                },
                "nav_msgs": {
                    "release": rel_pkg(f"{ver('4.2.0')}-1", nav_msgs_xml),
                    "source": {
                        "package_path": "nav_msgs",
                        "package.xml": nav_msgs_xml,
                        "launch_files": [],
                        "msg_files": ["msg/OccupancyGrid.msg", "msg/Odometry.msg", "msg/Path.msg"],
                        "srv_files": ["srv/GetMap.srv", "srv/GetPlan.srv"],
                        "action_files": [],
                        "msg_definitions": {
                            "msg/OccupancyGrid.msg": "std_msgs/Header header\nMapMetaData info\nint8[] data",
                            "msg/Odometry.msg": "std_msgs/Header header\nstring child_frame_id\ngeometry_msgs/PoseWithCovariance pose\ngeometry_msgs/TwistWithCovariance twist",
                            "msg/Path.msg": "std_msgs/Header header\ngeometry_msgs/PoseStamped[] poses",
                        },
                        "srv_definitions": {
                            "srv/GetMap.srv": "---\nOccupancyGrid map",
                            "srv/GetPlan.srv": None,
                        },
                    },
                },
            },
        },
        "navigation2": {
            "distribution": {
                "source": {"type": "git", "url": "https://github.com/ros-navigation/navigation2.git", "version": branch},
                "release": {
                    "packages": ["nav2_msgs", "nav2_core", "nav2_bt_navigator", "nav2_planner", "nav2_bringup"],
                    "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                    "url": "https://github.com/ros2-gbp/navigation2-release.git",
                    "version": f"{ver('1.2.0')}-1",
                },
                "status": "maintained",
            },
            "metadata": {
                "ref": sha("navigation2"),
                "last_update_time": ts_update,
                "stars": 3100,
                "description": "ROS 2 Navigation Framework and System",
                "tags": ["navigation", "nav2", "planning", "ros2"],
                "last_commit_time": "2026-11-29T18:45:00Z",
                "contributing": "# Contributing to Navigation2\n\nPlease follow ROS 2 C++ style guidelines and include unit tests.\n",
                "contributing_filename": "CONTRIBUTING.md",
            },
            "packages": {
                "nav2_msgs": {
                    "release": rel_pkg(f"{ver('1.2.0')}-1", nav2_msgs_xml),
                    "source": {
                        "package_path": "nav2_msgs",
                        "package.xml": nav2_msgs_xml,
                        "launch_files": [],
                        "msg_files": ["msg/Costmap.msg"],
                        "srv_files": ["srv/ClearEntireCostmap.srv"],
                        "action_files": ["action/FollowWaypoints.action", "action/NavigateToPose.action"],
                        "msg_definitions": {"msg/Costmap.msg": "std_msgs/Header header\nCostmapMetaData metadata\nuint8[] data"},
                        "srv_definitions": {"srv/ClearEntireCostmap.srv": clear_costmap_srv_def},
                        "action_definitions": {
                            "action/FollowWaypoints.action": "geometry_msgs/PoseStamped[] poses\n---\nuint16[] missed_waypoints\n---\nuint32 current_waypoint",
                            "action/NavigateToPose.action": nav_action_def,
                        },
                    },
                },
                "nav2_core": {
                    "release": rel_pkg(f"{ver('1.2.0')}-1", nav2_core_xml),
                    "source": {"package_path": "nav2_core", "package.xml": nav2_core_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
                },
                "nav2_bt_navigator": {
                    "release": rel_pkg(f"{ver('1.2.0')}-1", nav2_bt_xml),
                    "source": {"package_path": "nav2_bt_navigator", "package.xml": nav2_bt_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
                },
                "nav2_planner": {
                    "release": rel_pkg(f"{ver('1.2.0')}-1", nav2_planner_xml, readme=nav2_planner_readme),
                    "source": {
                        "package_path": "nav2_planner",
                        "package.xml": nav2_planner_xml,
                        "README.md": nav2_planner_readme,
                        "launch_files": [],
                        "msg_files": [],
                        "srv_files": [],
                        "action_files": [],
                        "plugin_definitions": {"global_planner_plugin.xml": nav_plugin_xml},
                    },
                },
                "nav2_bringup": {
                    "release": rel_pkg(f"{ver('1.2.0')}-1", nav2_bringup_xml),
                    "source": {
                        "package_path": "nav2_bringup",
                        "package.xml": nav2_bringup_xml,
                        "launch_files": [
                            "launch/bringup_launch.py",
                            "launch/localization_launch.xml",
                            "launch/nav2_params.yaml",
                            "launch/navigation_launch.py",
                        ],
                        "msg_files": [],
                        "srv_files": [],
                        "action_files": [],
                        "launch_summaries": {
                            "launch/bringup_launch.py": bringup_launch_summary,
                            "launch/localization_launch.xml": localization_xml_summary,
                            "launch/nav2_params.yaml": non_launch_yaml_summary,
                            "launch/navigation_launch.py": nav_launch_summary,
                        },
                    },
                },
            },
        },
        "slam_toolbox": {
            "distribution": {
                "source": {"type": "git", "url": "https://github.com/SteveMacenski/slam_toolbox.git", "version": branch},
                "release": {
                    "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                    "url": "https://github.com/SteveMacenski/slam_toolbox-release.git",
                    "version": f"{ver('2.7.0')}-1",
                },
                "status": "maintained",
            },
            "metadata": {
                "ref": sha("slam_toolbox"),
                "last_update_time": ts_update,
                "stars": 2400,
                "description": "Slam Toolbox for lifelong mapping and localization in potentially massive maps with ROS",
                "tags": ["slam", "lidar", "mapping", "ros2"],
                "last_commit_time": "2026-11-27T14:10:00Z",
                "contributing": slam_contributing,
                "contributing_filename": "CONTRIBUTING.md",
            },
            "packages": {
                "slam_toolbox": {
                    "release": rel_pkg(
                        f"{ver('2.7.0')}-1",
                        slam_xml,
                        readme=slam_readme,
                        changelog=slam_changelog,
                        truncation={"README.md": copy.deepcopy(slam_readme_trunc)},
                    ),
                    "source": {
                        "package_path": "",
                        "package.xml": slam_xml,
                        "README.md": slam_readme,
                        "CHANGELOG.rst": slam_changelog,
                        "truncation": {"README.md": copy.deepcopy(slam_readme_trunc)},
                        "launch_files": ["launch/offline_launch.py", "launch/online_async_launch.py"],
                        "msg_files": [],
                        "srv_files": ["srv/Pause.srv", "srv/SaveMap.srv", "srv/SerializePoseGraph.srv"],
                        "action_files": [],
                        "srv_definitions": {
                            "srv/Pause.srv": "---\nbool status",
                            "srv/SaveMap.srv": "std_msgs/String name\n---\nuint8 result",
                            "srv/SerializePoseGraph.srv": "string filename\n---\nuint8 result",
                        },
                        "launch_summaries": {
                            "launch/offline_launch.py": slam_offline_summary,
                            "launch/online_async_launch.py": slam_online_summary,
                        },
                    },
                },
            },
        },
        "apriltag_ros": {
            "distribution": {
                "source": {"type": "git", "url": "https://gitlab.com/ros-perception/apriltag_ros.git", "version": branch},
                "release": {
                    "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                    "url": "https://gitlab.com/ros-perception/apriltag_ros-release.git",
                    "version": f"{ver('3.1.0')}-1",
                },
                "status": "maintained",
            },
            "metadata": {
                "ref": sha("apriltag_ros"),
                "last_update_time": ts_update,
                "stars": 410,
                "description": "ROS 2 wrapper for AprilTag 3 visual fiducial detector",
                "tags": ["apriltag", "fiducial", "vision", "perception", "ros2"],
                "last_commit_time": "2026-11-18T10:00:00Z",
            },
            "packages": {
                "apriltag_ros": {
                    "release": rel_pkg(f"{ver('3.1.0')}-1", apriltag_xml, readme=apriltag_readme),
                    "source": {
                        "package_path": "",
                        "package.xml": apriltag_xml,
                        "README.md": apriltag_readme,
                        "launch_files": ["launch/tag_36h11.launch.yml"],
                        "msg_files": ["msg/AprilTagDetection.msg", "msg/AprilTagDetectionArray.msg"],
                        "srv_files": [],
                        "action_files": [],
                        "msg_definitions": {
                            "msg/AprilTagDetection.msg": "string family\nint32 id\nfloat64 decision_margin\ngeometry_msgs/Point centre",
                            "msg/AprilTagDetectionArray.msg": "std_msgs/Header header\nAprilTagDetection[] detections",
                        },
                        "launch_summaries": {
                            "launch/tag_36h11.launch.yml": apriltag_yaml_summary,
                        },
                    },
                },
            },
        },
        "image_pipeline": {
            "distribution": {
                "source": {"type": "git", "url": "https://github.com/ros-perception/image_pipeline.git", "version": branch},
                "release": {
                    "packages": ["camera_calibration", "image_proc"],
                    "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                    "url": "https://github.com/ros2-gbp/image_pipeline-release.git",
                    "version": f"{ver('3.0.0')}-1",
                },
                "status": "maintained",
            },
            "metadata": {
                "ref": sha("image_pipeline"),
                "last_update_time": ts_update,
                "stars": 880,
                "description": "An image processing pipeline for ROS 2 cameras",
                "tags": ["vision", "camera", "perception", "ros2"],
                "last_commit_time": "2026-11-12T16:00:00Z",
            },
            "packages": {
                "camera_calibration": {
                    "release": rel_pkg(f"{ver('3.0.0')}-1", camera_cal_xml),
                    "source": {
                        "package_path": "camera_calibration",
                        "package.xml": camera_cal_xml,
                        "launch_files": ["launch/cameracalibrator.launch.py"],
                        "msg_files": [],
                        "srv_files": [],
                        "action_files": [],
                        "launch_summaries": {},
                    },
                },
                "image_proc": {
                    "release": rel_pkg(f"{ver('3.0.0')}-1", image_proc_xml),
                    "source": {
                        "package_path": "image_proc",
                        "package.xml": image_proc_xml,
                        "launch_files": [],
                        "msg_files": [],
                        "srv_files": [],
                        "action_files": [],
                        "plugin_definitions": {"image_proc_plugins.xml": image_proc_cmake_plugin_xml},
                    },
                },
            },
        },
        "ros2_control": {
            "distribution": {
                "source": {"type": "git", "url": "https://github.com/ros-controls/ros2_control.git", "version": branch},
                "release": {
                    "packages": ["controller_interface", "diff_drive_controller"],
                    "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                    "url": "https://github.com/ros2-gbp/ros2_control-release.git",
                    "version": f"{ver('4.1.0')}-1",
                },
                "status": "maintained",
            },
            "metadata": {
                "ref": sha("ros2_control"),
                "last_update_time": ts_update,
                "stars": 1450,
                "description": "Generic and simple controls framework for ROS 2",
                "tags": ["control", "hardware", "controllers", "ros2"],
                "last_commit_time": "2026-11-25T20:00:00Z",
            },
            "packages": {
                "controller_interface": {
                    "release": rel_pkg(f"{ver('4.1.0')}-1", ctrl_iface_xml),
                    "source": {"package_path": "controller_interface", "package.xml": ctrl_iface_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
                },
                "diff_drive_controller": {
                    "release": rel_pkg(f"{ver('4.1.0')}-1", diff_drive_xml),
                    "source": {
                        "package_path": "diff_drive_controller",
                        "package.xml": diff_drive_xml,
                        "launch_files": [],
                        "msg_files": [],
                        "srv_files": [],
                        "action_files": [],
                        "plugin_definitions": {"diff_drive_plugin.xml": diff_drive_plugin_xml},
                    },
                },
            },
        },
        "tf_tools": {
            "distribution": {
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
            "metadata": {
                "ref": sha("tf_tools"),
                "last_update_time": ts_update,
                "stars": 490,
                "description": "Set of packages allowing users to maintain coordinate frame transforms over time",
                "tags": ["transforms", "tf2", "ros2"],
                "last_commit_time": "2026-11-10T11:30:00Z",
            },
            "packages": {
                "tf2_ros": {
                    "release": rel_pkg(f"{ver('0.32.0')}-1", tf2_ros_xml),
                    "source": {"package_path": "tf2_ros", "package.xml": tf2_ros_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
                },
                "legacy_tf_bridge": {
                    "source": {"package_path": "legacy_tf_bridge", "package.xml": legacy_tf_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
                },
            },
            "release_failures": {
                "legacy_tf_bridge": {
                    "url": "https://github.com/ros2-gbp/geometry2-release.git",
                    "version": f"{ver('0.32.0')}-1",
                    "tag": f"release/{distro}/legacy_tf_bridge/{ver('0.32.0')}-1",
                    "failed_at": "2026-11-30T23:07:00Z",
                    "permanent": True,
                    "error": "Release tag not found on remote repository",
                },
            },
        },
        "vendor_lidar_sdk": {
            "distribution": {
                "release": {
                    "packages": ["vendor_lidar_driver"],
                    "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                    "url": "https://github.com/vendor-robotics/vendor_lidar_driver-release.git",
                    "version": f"{ver('1.4.0')}-1",
                },
                "status": "maintained",
            },
            "packages": {
                "vendor_lidar_driver": {
                    "release": rel_pkg(f"{ver('1.4.0')}-1", vendor_lidar_xml, readme=vendor_lidar_readme),
                },
            },
        },
        "doc_only_perception": {
            "distribution": {
                "doc": {"type": "git", "url": "https://github.com/ros-perception/pointcloud_to_laserscan.git", "version": branch},
                "status": "maintained",
            },
            "metadata": {
                "ref": sha("doc_only_perception"),
                "last_update_time": ts_update,
                "stars": 310,
                "description": "Converts 3D PointCloud2 into 2D LaserScan",
                "tags": ["lidar", "pointcloud", "laserscan", "ros2"],
                "last_commit_time": "2026-10-20T07:45:00Z",
                "readme": pc2scan_root_readme,
                "readme_filename": "README.rst",
                "contributing": pc2scan_contributing,
                "contributing_filename": "CONTRIBUTING.rst",
                "truncation": {
                    "readme": pc2scan_root_trunc,
                    "contributing": pc2scan_contrib_trunc,
                },
            },
            "packages": {
                "pointcloud_to_laserscan": {
                    "source": {
                        "package_path": "",
                        "package.xml": pc2scan_xml,
                        "launch_files": ["launch/sample_pointcloud_to_laserscan_launch.py"],
                        "msg_files": [],
                        "srv_files": [],
                        "action_files": [],
                        "launch_summaries": {
                            "launch/sample_pointcloud_to_laserscan_launch.py": pc2scan_launch_summary,
                        },
                    },
                },
            },
        },
        "fmt1_bridge_utils": {
            "distribution": {
                "source": {"type": "git", "url": "https://bitbucket.org/ros-utils/fmt1_bridge_utils.git", "version": branch},
                "status": "developed",
            },
            "metadata": {
                "ref": sha("fmt1_bridge_utils"),
                "last_update_time": ts_update,
                "stars": None,
                "description": None,
                "tags": None,
                "last_commit_time": "2025-05-01T12:00:00Z",
            },
            "packages": {
                "fmt1_bridge_utils": {
                    "source": {"package_path": "", "package.xml": fmt1_xml, "launch_files": [], "msg_files": [], "srv_files": [], "action_files": []},
                },
            },
        },
        "broken_upstream_driver": {
            "distribution": {
                "source": {"type": "git", "url": "https://github.com/example-broken/broken_upstream_driver.git", "version": branch},
                "status": "end-of-life",
            },
            "packages": {},
            "source_failure": {
                "url": "https://github.com/example-broken/broken_upstream_driver.git",
                "version": branch,
                "failed_at": "2026-11-30T23:05:00Z",
                "permanent": True,
                "error": "HTTP Error 404: Not Found",
            },
        },
        "flaky_teleop_repo": {
            "distribution": {
                "source": {"type": "git", "url": "https://github.com/example-flaky/flaky_teleop_repo.git", "version": branch},
                "status": "maintained",
            },
            "packages": {},
            "source_failure": {
                "url": "https://github.com/example-flaky/flaky_teleop_repo.git",
                "version": branch,
                "failed_at": "2026-11-30T23:06:00Z",
                "permanent": False,
                "error": "Command 'git ls-remote' timed out after 60 seconds",
            },
        },
        "broken_release_repo": {
            "distribution": {
                "release": {
                    "packages": ["broken_release_pkg"],
                    "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                    "url": "https://github.com/example-broken/broken_release_repo-release.git",
                    "version": f"{ver('0.5.0')}-1",
                },
                "status": "unmaintained",
            },
            "packages": {},
            "release_failures": {
                "broken_release_pkg": {
                    "url": "https://github.com/example-broken/broken_release_repo-release.git",
                    "version": f"{ver('0.5.0')}-1",
                    "failed_at": "2026-11-30T23:08:00Z",
                    "permanent": False,
                },
            },
        },
    }

    if is_rolling:
        repositories["rolling_experimental"] = {
            "distribution": {
                "source": {"type": "git", "url": "https://github.com/ros-navigation/rolling_experimental.git", "version": "main"},
                "status": "developed",
            },
            "metadata": {
                "ref": sha("rolling_experimental"),
                "last_update_time": ts_update,
                "stars": 75,
                "description": "Experimental MPPI navigation controller only available in Rolling",
                "tags": ["navigation", "mppi", "experimental", "ros2"],
                "last_commit_time": "2026-11-30T05:00:00Z",
            },
            "packages": {
                "mppi_experimental_controller": {
                    "source": {
                        "package_path": "",
                        "package.xml": mppi_xml,
                        "launch_files": [],
                        "msg_files": [],
                        "srv_files": [],
                        "action_files": [],
                        "plugin_definitions": {"mppi_controller_plugin.xml": mppi_cmake_plugin_xml},
                    },
                },
            },
        }

    return {
        "type": "cache",
        "version": 3,
        "name": distro,
        "generated_at": "2026-12-01T00:00:00Z",
        "distribution_type": dist_meta["distribution_type"],
        "distribution_status": dist_meta["distribution_status"],
        "python_version": dist_meta["python_version"],
        "release_platforms": {"ubuntu": [dist_meta["ubuntu"]]},
        "config": make_cache_config(),
        "repositories": repositories,
        "rosdep_resources": build_rosdep_resources(dist_meta["ubuntu"]),
    }


def build_eol_cache(distro, dist_meta):
    pkg_name = "iron_legacy_pkg" if distro == "iron" else "roscpp_noetic_pkg"
    dist_type = dist_meta["distribution_type"]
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
            pkg_name,
            "1.0.0",
            "EOL ROS 2 Iron sample package for verifying default active-only distro filtering.",
            ["Apache-2.0"],
            [("ROS EOL", "eol@ros.org")],
            deps={"buildtool_depend": ["ament_cmake"]},
        )
    cfg = make_cache_config()
    cfg["rosdep"]["enabled"] = False
    return {
        "type": "cache",
        "version": 3,
        "name": distro,
        "generated_at": "2025-01-01T00:00:00Z",
        "distribution_type": dist_meta["distribution_type"],
        "distribution_status": dist_meta["distribution_status"],
        "python_version": dist_meta["python_version"],
        "release_platforms": {"ubuntu": [dist_meta["ubuntu"]]},
        "config": cfg,
        "repositories": {
            pkg_name: {
                "distribution": {
                    "source": {"type": "git", "url": repo_url, "version": distro},
                    "release": {
                        "tags": {"release": f"release/{distro}/{{package}}/{{version}}"},
                        "url": f"https://github.com/ros2-gbp/{pkg_name}-release.git",
                        "version": "1.0.0-1",
                    },
                    "status": "end-of-life",
                },
                "metadata": {
                    "ref": ("f" * 40),
                    "last_update_time": "2025-01-01T00:00:00Z",
                    "stars": 5,
                    "description": f"Legacy {distro} package",
                    "tags": [distro],
                    "last_commit_time": "2024-06-01T00:00:00Z",
                },
                "packages": {
                    pkg_name: {
                        "release": {"version": "1.0.0-1", "package.xml": pkg_xml},
                        "source": {
                            "package_path": "",
                            "package.xml": pkg_xml,
                            "launch_files": [],
                            "msg_files": [],
                            "srv_files": [],
                            "action_files": [],
                        },
                    }
                },
            }
        },
    }


def write_json_and_gz(data, json_path=None, gz_path=None):
    raw_json = json.dumps(
        data,
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    if json_path is not None:
        json_path.write_bytes(raw_json)
    if gz_path is not None:
        gz_path.write_bytes(compress_gzip(raw_json))
    return raw_json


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


def parse_plugin_definitions(plugin_defs_map):
    if not isinstance(plugin_defs_map, dict):
        return []
    classes = []
    for xml_path, xml_str in sorted(plugin_defs_map.items()):
        if not isinstance(xml_str, str) or not xml_str.strip():
            continue
        root = ET.fromstring(xml_str)
        libraries = [root] if root.tag == "library" else root.findall("library")
        for lib in libraries:
            lib_path = lib.attrib.get("path")
            lib_path = lib_path.strip() if isinstance(lib_path, str) and lib_path.strip() else None
            for cls in lib.findall("class"):
                cls_type = (cls.attrib.get("type") or "").strip()
                base_type = (cls.attrib.get("base_class_type") or "").strip()
                cls_name = (cls.attrib.get("name") or "").strip() or cls_type
                desc_elem = cls.find("description")
                desc = " ".join((desc_elem.text or "").split()) if desc_elem is not None else ""
                classes.append({
                    "xml_path": xml_path,
                    "library_path": lib_path,
                    "name": cls_name,
                    "type": cls_type,
                    "base_class_type": base_type,
                    "description": desc,
                })
    classes.sort(key=lambda c: (c["xml_path"], c["base_class_type"], c["name"], c["type"]))
    return classes


def extract_rosdep_summary(resolved):
    if not isinstance(resolved, dict):
        return [], [], None
    platforms = sorted(resolved.keys())
    installers_set = set()
    for vers in resolved.values():
        if not isinstance(vers, dict):
            continue
        for insts in vers.values():
            if isinstance(insts, dict):
                installers_set.update(insts.keys())
    installers = sorted(installers_set)

    description = None
    ordered_os = [p for p in ("debian", "ubuntu") if p in resolved] + sorted(
        p for p in resolved if p not in ("debian", "ubuntu")
    )
    for os_n in ordered_os:
        vers = resolved.get(os_n)
        if not isinstance(vers, dict):
            continue
        for ver_k in sorted(vers.keys()):
            insts = vers.get(ver_k)
            if not isinstance(insts, dict):
                continue
            for inst_k in sorted(insts.keys()):
                spec = insts.get(inst_k)
                pkgs = spec.get("packages") if isinstance(spec, dict) else None
                if not isinstance(pkgs, dict):
                    continue
                for pkg_k in sorted(pkgs.keys()):
                    meta = pkgs.get(pkg_k)
                    desc = meta.get("description") if isinstance(meta, dict) else None
                    if isinstance(desc, str) and desc.strip():
                        description = desc.strip()
                        break
                if description is not None:
                    break
            if description is not None:
                break
        if description is not None:
            break

    return platforms, installers, description


def _normalize_failed_repo(raw):
    if not isinstance(raw, dict):
        return None
    return {
        "url": raw["url"],
        "version": raw.get("version"),
        "failed_at": raw["failed_at"],
        "permanent": raw.get("permanent"),
        "error": raw.get("error"),
    }


def _normalize_failed_release(raw):
    return {
        "url": raw["url"],
        "version": raw.get("version"),
        "tag": raw.get("tag"),
        "failed_at": raw["failed_at"],
        "permanent": raw.get("permanent"),
        "error": raw.get("error"),
    }


def compute_golden_for_distro(distro, cache_data, dist_meta):
    repos_map = cache_data.get("repositories") or {}
    rosdep_res = cache_data.get("rosdep_resources")

    eff_dist_type = cache_data.get("distribution_type") or dist_meta["distribution_type"]
    eff_dist_status = cache_data.get("distribution_status") or dist_meta["distribution_status"]
    eff_py_ver = cache_data.get("python_version") or dist_meta.get("python_version", 3)

    cond_ctx = {
        "ROS_DISTRO": distro,
        "ROS_VERSION": "1" if eff_dist_type == "ros1" else "2",
        "ROS_PYTHON_VERSION": str(eff_py_ver),
    }

    pkg_records = {}
    repo_records = {}
    failed_count = 0
    release_failure_count = 0
    all_release_failures_by_pkg = {}

    for repo_name in sorted(repos_map.keys()):
        repo_entry = repos_map[repo_name]
        r_spec = repo_entry.get("distribution") or {}
        r_meta = repo_entry.get("metadata") or {}
        pkgs_entry = repo_entry.get("packages") or {}
        source_failure = _normalize_failed_repo(repo_entry.get("source_failure"))
        if source_failure is not None:
            failed_count += 1

        rel_failures_raw = repo_entry.get("release_failures")
        release_failures = {}
        if isinstance(rel_failures_raw, dict):
            for fp_name in sorted(rel_failures_raw.keys()):
                entry = rel_failures_raw[fp_name]
                if isinstance(entry, dict):
                    norm = _normalize_failed_release(entry)
                    release_failures[fp_name] = norm
                    all_release_failures_by_pkg.setdefault(fp_name, norm)
        release_failure_count += len(release_failures)

        src_spec = r_spec.get("source")
        doc_spec = r_spec.get("doc")
        rel_spec = r_spec.get("release")
        released = rel_spec is not None
        release_version = rel_spec.get("version") if rel_spec else None

        active_spec = src_spec or doc_spec or rel_spec
        if active_spec is not None:
            uri = active_spec["url"]
            vcs_type = active_spec.get("type", "git")
        elif source_failure is not None:
            uri = source_failure["url"]
            vcs_type = "git"
        elif release_failures:
            first_rf = next(iter(release_failures.values()))
            uri = first_rf["url"]
            vcs_type = "git"
        else:
            uri = ""
            vcs_type = "git"

        ref = r_meta.get("ref")
        if src_spec or doc_spec:
            spec_ver = active_spec.get("version")
            version = str(ref) if (spec_ver in (None, "HEAD", "REMOTE_HEAD") and ref) else str(spec_ver or "HEAD")
        elif rel_spec is not None:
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
        elif source_failure is not None:
            version = str(source_failure.get("version") or "HEAD")
        elif release_failures:
            first_rf = next(iter(release_failures.values()))
            version = str(first_rf.get("tag") or first_rf.get("version") or "HEAD")
        else:
            version = str(ref or "HEAD")

        urls_info = synthesize_urls(uri, vcs_type, version, ref or version, "", distro, "", eff_dist_type)
        pkg_names_here = []

        repo_trunc = r_meta.get("truncation") or {}
        contrib_trunc = repo_trunc.get("contributing")
        rel_pkgs_list = (rel_spec.get("packages") or [repo_name]) if rel_spec else []
        tag_tpl = (rel_spec.get("tags") or {}).get("release") if rel_spec else None

        for p_name, p_entry in sorted(pkgs_entry.items()):
            p_data = p_entry.get("source")
            r_p = p_entry.get("release") or {}
            if isinstance(p_data, dict):
                pkg_xml = p_data.get("package.xml") or r_p.get("package.xml")
                if not pkg_xml:
                    continue
                if release_version and ":{version}" in pkg_xml:
                    pkg_xml = pkg_xml.replace(":{version}", release_version.split("-")[0])
                pkg_path = p_data["package_path"]

                p_trunc = p_data.get("truncation") or {}
                r_trunc = r_p.get("truncation") or {}

                readme = p_data.get("README.md")
                readme_source = "package" if readme else None
                readme_trunc = p_trunc.get("README.md") if readme else None
                if readme is None and r_p.get("README.md"):
                    readme = r_p["README.md"]
                    readme_source = "release"
                    readme_trunc = r_trunc.get("README.md")
                if readme is None and pkg_path in ("", ".") and r_meta.get("readme"):
                    readme = r_meta["readme"]
                    readme_source = "repo_root"
                    readme_trunc = repo_trunc.get("readme")

                changelog = p_data.get("CHANGELOG.rst")
                changelog_trunc = p_trunc.get("CHANGELOG.rst") if changelog else None
                if changelog is None and r_p.get("CHANGELOG.rst"):
                    changelog = r_p["CHANGELOG.rst"]
                    changelog_trunc = r_trunc.get("CHANGELOG.rst")

                pkg_records[p_name] = {
                    "repo_name": repo_name,
                    "pkg_path": pkg_path,
                    "pkg_xml": pkg_xml,
                    "readme": readme,
                    "readme_source": readme_source,
                    "readme_trunc": readme_trunc,
                    "changelog": changelog,
                    "changelog_trunc": changelog_trunc,
                    "contributing": r_meta.get("contributing"),
                    "contributing_trunc": contrib_trunc if r_meta.get("contributing") else None,
                    "launch_files": list(p_data.get("launch_files") or []),
                    "msg_files": list(p_data.get("msg_files") or []),
                    "srv_files": list(p_data.get("srv_files") or []),
                    "action_files": list(p_data.get("action_files") or []),
                    "msg_definitions": dict(p_data.get("msg_definitions") or {}),
                    "srv_definitions": dict(p_data.get("srv_definitions") or {}),
                    "action_definitions": dict(p_data.get("action_definitions") or {}),
                    "plugin_definitions": dict(p_data.get("plugin_definitions") or {}),
                    "launch_summaries": dict(p_data.get("launch_summaries") or {}),
                    "uri": uri,
                    "vcs_type": vcs_type,
                    "browse_ref": version,
                    "raw_ref": ref or version,
                    "released": released,
                    "release_version": release_version,
                    "repo_status": r_spec.get("status"),
                    "stars": r_meta.get("stars"),
                    "tags": list(r_meta.get("tags") or []),
                    "repo_desc": r_meta.get("description"),
                    "last_commit_time": r_meta.get("last_commit_time"),
                }
                pkg_names_here.append(p_name)
            elif isinstance(r_p, dict) and r_p.get("package.xml"):
                pkg_xml = r_p["package.xml"]
                if release_version and ":{version}" in pkg_xml:
                    pkg_xml = pkg_xml.replace(":{version}", release_version.split("-")[0])
                pkg_path = "" if len(rel_pkgs_list) <= 1 else p_name
                b_ref = (
                    tag_tpl.replace("{package}", p_name)
                    .replace("{version}", release_version)
                    .replace("{upstream_version}", release_version.split("-")[0])
                    if tag_tpl and release_version
                    else version
                )
                r_trunc = r_p.get("truncation") or {}
                pkg_records[p_name] = {
                    "repo_name": repo_name,
                    "pkg_path": pkg_path,
                    "pkg_xml": pkg_xml,
                    "readme": r_p.get("README.md"),
                    "readme_source": "release" if r_p.get("README.md") else None,
                    "readme_trunc": r_trunc.get("README.md") if r_p.get("README.md") else None,
                    "changelog": r_p.get("CHANGELOG.rst"),
                    "changelog_trunc": r_trunc.get("CHANGELOG.rst") if r_p.get("CHANGELOG.rst") else None,
                    "contributing": None,
                    "contributing_trunc": None,
                    "launch_files": [],
                    "msg_files": [],
                    "srv_files": [],
                    "action_files": [],
                    "msg_definitions": {},
                    "srv_definitions": {},
                    "action_definitions": {},
                    "plugin_definitions": {},
                    "launch_summaries": {},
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
            "stars": r_meta.get("stars"),
            "tags": list(r_meta.get("tags") or []),
            "description": r_meta.get("description"),
            "last_commit_time": r_meta.get("last_commit_time"),
            "last_update_time": r_meta.get("last_update_time"),
            "packages": sorted(pkg_names_here),
            "has_readme": bool(r_meta.get("readme")),
            "has_contributing": bool(r_meta.get("contributing")),
            "failed_info": source_failure,
            "release_failures": release_failures,
            "links": {
                "browse_uri": urls_info["repo_browse_uri"],
                "raw_uri": urls_info["repo_raw_uri"],
            },
        }

    all_pkg_names = set(pkg_records.keys())
    parsed_packages = {}
    interface_details = {}
    total_plugins = 0
    total_iface_defs = 0
    total_launch_summaries = 0
    sys_dep_dependants: dict[str, list[str]] = {}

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
        for sdep in sys_deps:
            sys_dep_dependants.setdefault(sdep, []).append(p_name)

        deprecated_exports = [e for e in cp.exports if e.tagname == "deprecated"]
        is_deprecated = len(deprecated_exports) > 0
        deprecated_text = deprecated_exports[0].content.strip() if is_deprecated else None

        plugins = [
            {"tag": e.tagname, "plugin": e.attributes["plugin"]}
            for e in cp.exports
            if "plugin" in e.attributes
        ]
        plugin_classes = parse_plugin_definitions(rec["plugin_definitions"])
        total_plugins += len(plugin_classes)

        urls = synthesize_urls(
            rec["uri"], rec["vcs_type"], rec["browse_ref"], rec["raw_ref"],
            rec["pkg_path"], distro, p_name, eff_dist_type,
        )

        def _uri_pair(rel_p):
            is_std = (
                urls["pkg_raw_uri"]
                or "github.com" in urls["pkg_browse_uri"]
                or "gitlab" in urls["pkg_browse_uri"]
                or "bitbucket.org" in urls["pkg_browse_uri"]
            )
            return (
                f"{urls['pkg_browse_uri']}/{rel_p}" if is_std else urls["pkg_browse_uri"],
                f"{urls['pkg_raw_uri']}/{rel_p}" if urls["pkg_raw_uri"] else None,
            )

        def def_iface_entries(kind, paths, defs_map):
            nonlocal total_iface_defs
            out = []
            for p in paths:
                b_uri, r_uri = _uri_pair(p)
                definition = defs_map.get(p)
                has_def = definition is not None
                if has_def:
                    total_iface_defs += 1
                sname = short_iface_name(kind, p)
                out.append({
                    "path": p,
                    "name": sname,
                    "browse_uri": b_uri,
                    "raw_uri": r_uri,
                    "has_definition": has_def,
                })
                interface_details[f"{p_name}::{p}"] = {
                    "distro": distro,
                    "package": p_name,
                    "repo": rec["repo_name"],
                    "kind": kind,
                    "name": sname,
                    "path": p,
                    "browse_uri": b_uri,
                    "raw_uri": r_uri,
                    "definition": definition,
                    "launch_summary": None,
                }
            return out

        def launch_iface_entries(paths, summaries_map):
            nonlocal total_launch_summaries
            out = []
            for p in paths:
                b_uri, r_uri = _uri_pair(p)
                summary = summaries_map.get(p)
                has_sum = summary is not None
                if has_sum:
                    total_launch_summaries += 1
                sname = short_iface_name("launch", p)
                out.append({
                    "path": p,
                    "name": sname,
                    "browse_uri": b_uri,
                    "raw_uri": r_uri,
                    "has_summary": has_sum,
                    "format": summary["format"] if has_sum else None,
                    "arg_count": len(summary["args"]) if has_sum else 0,
                    "node_count": len(summary["nodes"]) if has_sum else 0,
                    "include_count": len(summary["includes"]) if has_sum else 0,
                })
                interface_details[f"{p_name}::{p}"] = {
                    "distro": distro,
                    "package": p_name,
                    "repo": rec["repo_name"],
                    "kind": "launch",
                    "name": sname,
                    "path": p,
                    "browse_uri": b_uri,
                    "raw_uri": r_uri,
                    "definition": None,
                    "launch_summary": summary,
                }
            return out

        r_tr = rec["readme_trunc"]
        c_tr = rec["changelog_trunc"]
        co_tr = rec["contributing_trunc"]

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
            "release_failure": (
                repo_records[rec["repo_name"]]["release_failures"].get(p_name)
                or all_release_failures_by_pkg.get(p_name)
            ),
            "core_tier": None,
            "plugins": plugins,
            "plugin_classes": plugin_classes,
            "dependencies": {
                "ros": ros_deps,
                "system": sys_deps,
                "by_tag": by_tag,
            },
            "dependants": [],
            "dependants_count": 0,
            "interfaces": {
                "msg_files": def_iface_entries("msg", rec["msg_files"], rec["msg_definitions"]),
                "srv_files": def_iface_entries("srv", rec["srv_files"], rec["srv_definitions"]),
                "action_files": def_iface_entries("action", rec["action_files"], rec["action_definitions"]),
                "launch_files": launch_iface_entries(rec["launch_files"], rec["launch_summaries"]),
            },
            "docs": {
                "has_readme": bool(rec["readme"]),
                "readme_truncated": r_tr is not None,
                "readme_kept_lines": r_tr["kept_lines"] if r_tr else None,
                "readme_total_lines": r_tr["total_lines"] if r_tr else None,
                "readme_source": rec["readme_source"],
                "has_changelog": bool(rec["changelog"]),
                "changelog_truncated": c_tr is not None,
                "changelog_kept_lines": c_tr["kept_lines"] if c_tr else None,
                "changelog_total_lines": c_tr["total_lines"] if c_tr else None,
                "has_contributing": bool(rec["contributing"]),
                "contributing_truncated": co_tr is not None,
                "contributing_kept_lines": co_tr["kept_lines"] if co_tr else None,
                "contributing_total_lines": co_tr["total_lines"] if co_tr else None,
            },
            "links": {
                "docs_uri": urls["docs_uri"],
                "browse_uri": urls["pkg_browse_uri"],
                "raw_uri": urls["pkg_raw_uri"],
            },
        }

    for p_name, p_obj in parsed_packages.items():
        for dep in p_obj["dependencies"]["ros"]:
            parsed_packages[dep]["dependants"].append(p_name)
    for p_obj in parsed_packages.values():
        p_obj["dependants"].sort()
        p_obj["dependants_count"] = len(p_obj["dependants"])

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

    rosdep_golden = {}
    if isinstance(rosdep_res, dict) and isinstance(rosdep_res.get("keys"), dict):
        for k, entry in sorted(rosdep_res["keys"].items()):
            platforms, installers, desc = extract_rosdep_summary(entry.get("resolved"))
            deps_for_k = sorted(set(sys_dep_dependants.get(k, [])))
            rosdep_golden[k] = {
                "key": k,
                "description": desc,
                "platforms": platforms,
                "installers": installers,
                "dependants": deps_for_k,
                "dependants_count": len(deps_for_k),
                "raw": entry.get("raw"),
                "resolved": entry.get("resolved"),
            }

    return {
        "distribution_type": eff_dist_type,
        "distribution_status": eff_dist_status,
        "python_version": eff_py_ver,
        "last_updated": cache_data["generated_at"],
        "package_count": len(parsed_packages),
        "repo_count": len(repo_records),
        "failed_repo_count": failed_count,
        "release_failure_count": release_failure_count,
        "has_rosdep": isinstance(rosdep_res, dict),
        "rosdep_key_count": len(rosdep_golden),
        "plugin_count": total_plugins,
        "interface_definition_count": total_iface_defs,
        "launch_summary_count": total_launch_summaries,
        "packages": parsed_packages,
        "interface_details": interface_details,
        "repos": repo_records,
        "rosdep": rosdep_golden,
    }


def generate_invalid_fixtures(base_valid):
    INVALID_DIR.mkdir(parents=True, exist_ok=True)

    # 1. v2_cache.json
    dist_repos = {
        rname: rentry["distribution"]
        for rname, rentry in base_valid["repositories"].items()
        if isinstance(rentry.get("distribution"), dict)
    }
    rel_xmls = {}
    for rentry in base_valid["repositories"].values():
        for pname, pentry in (rentry.get("packages") or {}).items():
            rel = pentry.get("release")
            if isinstance(rel, dict) and rel.get("package.xml"):
                rel_xmls[pname] = rel["package.xml"]
    v2_data = {
        "type": "cache",
        "version": 2,
        "name": "rolling",
        "distribution_file": {
            "type": "distribution",
            "version": 2,
            "release_platforms": base_valid.get("release_platforms"),
            "repositories": dist_repos,
        },
        "release_package_xmls": rel_xmls,
        "source_repo_package_xmls": {},
    }
    write_json_and_gz(v2_data, json_path=INVALID_DIR / "v2_cache.json")

    # 2. missing_config.json
    no_cfg = copy.deepcopy(base_valid)
    del no_cfg["config"]
    write_json_and_gz(no_cfg, json_path=INVALID_DIR / "missing_config.json")

    # 3. extra_top_level_key.json
    extra_top = copy.deepcopy(base_valid)
    extra_top["unexpected_extra_key"] = {"hello": "world"}
    write_json_and_gz(extra_top, json_path=INVALID_DIR / "extra_top_level_key.json")

    # 4. missing_repo_ref.json
    no_ref = copy.deepcopy(base_valid)
    del no_ref["repositories"]["rclcpp"]["metadata"]["ref"]
    write_json_and_gz(no_ref, json_path=INVALID_DIR / "missing_repo_ref.json")

    # 5. missing_package_path.json
    no_pkg_path = copy.deepcopy(base_valid)
    del no_pkg_path["repositories"]["rclcpp"]["packages"]["rclcpp"]["source"]["package_path"]
    write_json_and_gz(no_pkg_path, json_path=INVALID_DIR / "missing_package_path.json")

    # 6. empty_pkg_key.json
    empty_key = copy.deepcopy(base_valid)
    empty_key["repositories"]["rclcpp"]["packages"][""] = empty_key["repositories"]["rclcpp"]["packages"].pop("rclcpp")
    write_json_and_gz(empty_key, json_path=INVALID_DIR / "empty_pkg_key.json")

    # 7. missing_generated_at.json
    no_gen = copy.deepcopy(base_valid)
    del no_gen["generated_at"]
    write_json_and_gz(no_gen, json_path=INVALID_DIR / "missing_generated_at.json")

    # 8. invalid_distribution_repo.json
    bad_dist = copy.deepcopy(base_valid)
    del bad_dist["repositories"]["rclcpp"]["distribution"]["source"]["url"]
    write_json_and_gz(bad_dist, json_path=INVALID_DIR / "invalid_distribution_repo.json")

    # 9. invalid_truncation.json
    bad_trunc = copy.deepcopy(base_valid)
    bad_trunc["repositories"]["slam_toolbox"]["packages"]["slam_toolbox"]["source"]["truncation"]["README.md"]["total_lines"] = 0
    write_json_and_gz(bad_trunc, json_path=INVALID_DIR / "invalid_truncation.json")

    # 10. legacy_yaml_cache.yaml.gz (Format 3 YAML must be rejected)
    yaml_bytes = yaml.safe_dump(base_valid, sort_keys=False).encode("utf-8")
    (INVALID_DIR / "legacy_yaml_cache.yaml.gz").write_bytes(compress_gzip(yaml_bytes))

    # 11. invalid_release_failure_missing_failed_at.json (missing required failed_at)
    bad_rf_req = copy.deepcopy(base_valid)
    del bad_rf_req["repositories"]["tf_tools"]["release_failures"]["legacy_tf_bridge"]["failed_at"]
    write_json_and_gz(bad_rf_req, json_path=INVALID_DIR / "invalid_release_failure_missing_failed_at.json")

    # 12. invalid_release_failure_bad_pkg_key.json (violates propertyNames canonical pattern)
    bad_rf_key = copy.deepcopy(base_valid)
    bad_rf_key["repositories"]["tf_tools"]["release_failures"][""] = bad_rf_key["repositories"]["tf_tools"]["release_failures"].pop("legacy_tf_bridge")
    write_json_and_gz(bad_rf_key, json_path=INVALID_DIR / "invalid_release_failure_bad_pkg_key.json")

    # 13. invalid_release_failure_null.json (release_failures is object-only, NOT nullable)
    bad_rf_null = copy.deepcopy(base_valid)
    bad_rf_null["repositories"]["tf_tools"]["release_failures"] = None
    write_json_and_gz(bad_rf_null, json_path=INVALID_DIR / "invalid_release_failure_null.json")

    # 14. invalid_permanent_failure_retry_delta.json (must be nullable_int, not string)
    bad_perm_retry = copy.deepcopy(base_valid)
    bad_perm_retry["config"]["permanent_failure_retry_delta"] = "7d"
    write_json_and_gz(bad_perm_retry, json_path=INVALID_DIR / "invalid_permanent_failure_retry_delta.json")


def main():
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)

    dist_metas = {
        "humble": {"distribution_status": "active", "distribution_type": "ros2", "python_version": 3, "ubuntu": "jammy", "bump": 0},
        "jazzy": {"distribution_status": "active", "distribution_type": "ros2", "python_version": 3, "ubuntu": "noble", "bump": 1},
        "rolling": {"distribution_status": "rolling", "distribution_type": "ros2", "python_version": 3, "ubuntu": "noble", "bump": 2},
        "iron": {"distribution_status": "end-of-life", "distribution_type": "ros2", "python_version": 3, "ubuntu": "jammy"},
        "noetic": {"distribution_status": "end-of-life", "distribution_type": "ros1", "python_version": 3, "ubuntu": "focal"},
    }

    # Index file: explicit .json.gz on humble/rolling/iron/noetic,
    # and ONLY distribution_cache on jazzy to test _derive_extended_cache_url -> jazzy-extended-cache.json.gz!
    index_data = {
        "type": "index",
        "version": 4,
        "distributions": {
            "humble": {
                "distribution": ["humble/distribution.yaml"],
                "distribution_cache": "humble-cache.yaml.gz",
                "extended_distribution_cache": "humble-extended-cache.json.gz",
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
                "extended_distribution_cache": "rolling-extended-cache.json.gz",
                "distribution_status": "rolling",
                "distribution_type": "ros2",
                "python_version": 3,
            },
            "iron": {
                "distribution": ["iron/distribution.yaml"],
                "distribution_cache": "iron-cache.yaml.gz",
                "extended_distribution_cache": "iron-extended-cache.json.gz",
                "distribution_status": "end-of-life",
                "distribution_type": "ros2",
                "python_version": 3,
            },
            "noetic": {
                "distribution": ["noetic/distribution.yaml"],
                "distribution_cache": "noetic-cache.yaml.gz",
                "extended_distribution_cache": "noetic-extended-cache.json.gz",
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
            cache_data = build_eol_cache(distro, meta)

        validator.validate(cache_data)

        json_out = FIXTURES_DIR / f"{distro}-extended-cache.json" if distro == "rolling" else None
        gz_out = FIXTURES_DIR / f"{distro}-extended-cache.json.gz"
        raw_json = write_json_and_gz(cache_data, json_path=json_out, gz_path=gz_out)

        # Round-trip gzip & JSON check
        roundtrip_bytes = decompress_gzip(gz_out.read_bytes())
        assert roundtrip_bytes == raw_json, f"gzip roundtrip mismatch for {distro}"
        reloaded = json.loads(roundtrip_bytes.decode("utf-8"))
        validator.validate(reloaded)

        if distro == "rolling":
            rolling_cache = cache_data

        golden["distros"][distro] = compute_golden_for_distro(distro, reloaded, meta)

    (FIXTURES_DIR / "golden_expected.json").write_text(
        json.dumps(golden, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    generate_invalid_fixtures(rolling_cache)

    for inv_file in sorted(INVALID_DIR.iterdir()):
        if inv_file.suffix == ".json":
            obj = json.loads(inv_file.read_text(encoding="utf-8"))
            errors = list(validator.iter_errors(obj))
            assert errors, f"Invalid JSON fixture {inv_file.name} unexpectedly passed schema validation!"
            print(f"Verified invalid JSON fixture {inv_file.name}: {errors[0].message}")
        else:
            print(f"Verified invalid non-JSON fixture {inv_file.name}: legacy YAML Format 3")

    for distro in ("humble", "jazzy", "rolling", "iron", "noetic"):
        d_info = golden["distros"][distro]
        print(
            f"Generated {distro}: {d_info['package_count']} pkgs, {d_info['repo_count']} repos, "
            f"{d_info['failed_repo_count']} failed, {d_info['release_failure_count']} release_failures, "
            f"{d_info['plugin_count']} plugins, "
            f"{d_info['interface_definition_count']} defs, {d_info['launch_summary_count']} launch_summaries, "
            f"{d_info['rosdep_key_count']} rosdep keys"
        )


if __name__ == "__main__":
    main()
