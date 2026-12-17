---
name: ros-compose
description: >-
  Architect and compose a multi-package ROS or ROS 2 robotics application by discovering
  existing packages, verifying exact .msg/.srv/.action definitions, inspecting static
  launch arguments and nodes, selecting pluginlib extensions, and checking rosdep system
  dependencies via the ros MCP server. Use when designing a robot stack, wiring nodes
  and launch files, or integrating multiple ROS subsystems.
---

# Compose a ROS Robotics System

Turn a robotics system requirement into an architecture grounded in verified ROS packages, exact message/service/action contracts, launch file parameters, and `pluginlib` plugins.

## Step 1: Decompose Into Subsystems & Confirm Distro

1. Call `list_distros` and lock in the target ROS distribution and OS platform (e.g., Ubuntu `noble` for Jazzy, `jammy` for Humble, or whatever `release_platforms` reports for a custom fork).
2. Break the user's goal into concrete functional blocks (e.g., sensor drivers, TF/URDF robot description, localization/SLAM, navigation/motion planning, control, perception, behavior orchestration, bringup).

## Step 2: Map Each Subsystem to Existing Packages

For each subsystem:
1. Run `search_packages(query, distro, exclude_deprecated=true)` (starting with `released_only=true`, widening to source-only if no released option exists).
2. Call `get_package(package, distro)` on chosen packages to confirm interfaces, launch files, and exported `plugin_classes`.
3. For extensible frameworks (Nav2, `ros2_control`, MoveIt, RViz, Gazebo), run `search_plugins(query, base_class_type, distro)` to pick exact `pluginlib` class names (`name` / `type` / `library_path`).

## Step 3: Verify Every Interface & Launch Contract

Never guess message fields, action goals/feedback/results, or launch argument names from training data:

1. **Topics, services, actions**: Call `get_interface_details(package, path, distro)` (e.g., `sensor_msgs` + `msg/LaserScan.msg`, `nav2_msgs` + `action/NavigateToPose.action`) to read the exact verbatim `definition`.
2. **Launch composition**: For any launch file where `has_summary == true` in `get_package`, call `get_interface_details(package, path, distro)` to inspect its `launch_summary` (`format`, `args` with `name`/`default`/`choices`, `nodes` with `package`/`executable`/`plugin`, and `includes`).
3. **Dependencies & system libs**: Call `get_package_dependencies(package, distro, direction="forward", depth=2)` and check non-trivial system deps with `get_system_dependency(key, os_name, os_version, distro)` to confirm target OS availability (`apt`, `pip`, etc.).

## Step 4: Produce a Verified System Blueprint

Deliver an implementation-ready blueprint containing:

1. **Subsystem-to-Package Table**: Subsystem, chosen ROS package, repo, release status, license, and role.
2. **Verified Dataflow & Contracts**: Exact topics/services/actions with full interface types (`<pkg>/<kind>/<Name>`) and key fields verified via `get_interface_details`.
3. **Pluginlib Wiring**: Exact `base_class_type` and plugin `name`/`type` strings verified via `search_plugins`.
4. **Launch Bringup Plan**: Upstream launch files to include and their verified launch arguments (`args` + defaults) from `launch_summaries`.
5. **Next Step to Build**: Offer to pull the selected packages and scaffold `package.xml`, `.repos`, and launch/node files (see the `ros-pull-module` skill).
