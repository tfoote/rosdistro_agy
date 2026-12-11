---
name: ros-discover
description: >-
  Search and evaluate existing ROS and ROS 2 packages, repositories, message/service/action
  interfaces, pluginlib plugins, and rosdep system dependencies via the ros MCP server.
  Use when choosing libraries or packages for a robotics capability, checking if a ROS
  package is maintained or released in a target distro, or comparing package availability
  across distributions.
---

# Discover and Vet ROS Ecosystem Packages

Use the `ros` MCP server to find maintained packages, standard interfaces, `pluginlib` extensions, and system dependencies in the configured ROS distribution (or custom `rosdistro` fork) before building anything custom.

## Step 1: Confirm Target Distribution

1. Call `list_distros` to see all loaded distributions, their `distribution_type` (`ros1`/`ros2`), `distribution_status`, `release_platforms`, and `has_rosdep` availability.
2. Match the distro to the user's request or workspace environment (`ROS_DISTRO`, Dockerfile/devcontainer, or existing `package.xml`). If unspecified, state which distro you are querying (typically `jazzy`, `humble`, or `rolling`).

## Step 2: Search Across the Right Index Surface

Pick the narrowest tool for what the user needs:

- **Packages by capability**: `search_packages(query, distro, ...)`
  - Filter noise with `released_only=true`, `exclude_deprecated=true`, `build_type`, `license`, `core_tier`, or capability flags (`has_msgs`, `has_srvs`, `has_actions`, `has_launch`, `has_plugins`).
  - Use `offset` and `limit` when `has_more` is `true` rather than assuming the first page is exhaustive.
- **Interfaces & launch files**: `search_interfaces(query, distro, kind)` where `kind` is `"msg"`, `"srv"`, `"action"`, or `"launch"`.
  - Pass `include_content=true` only when inspecting a small result set; otherwise inspect specific hits with `get_interface_details(package, path, distro)`.
- **Pluginlib extensions**: `search_plugins(query, base_class_type, package, distro)` to discover drop-in planners, controllers, behaviors, or drivers implementing a base interface (e.g., `base_class_type="nav2_core::GlobalPlanner"` or `controller_interface`).
- **Repositories**: `search_repos(query, distro, tag, status, released_only)` when evaluating a multi-package stack or organization repo.
- **OS / Python system dependencies (`rosdep`)**: `search_system_dependencies(query, os_name, os_version, installer, used_only, distro)` and `get_system_dependency(key, os_name, os_version, distro)`.

## Step 3: Vet Top Candidates

For the top 2–4 candidates, inspect health and fit before recommending:

1. **`get_package(package, distro)`**: Check `released`, `release_version`, `is_deprecated` / `deprecated`, `licenses`, `maintainers`, `build_type`, `core_tier`, `dependants_count`, `repo_metadata.status`, `repo_metadata.stars`, `repo_metadata.last_commit_time`, and listed `interfaces` / `plugin_classes`.
2. **`compare_package_distros(package)`**: Verify availability, version drift, and deprecation across all loaded distros.
3. **`get_package_dependencies(package, distro, direction="both", depth=1)`**: Check forward ROS + system dependencies and reverse dependants (high reverse dependants signals ecosystem adoption).
4. **`get_package_docs(package, distro, include_readme=true)`**: Read the cached README to confirm usage patterns and hardware/sensor requirements. Note `readme.truncated`, `kept_lines`, and `total_lines`; cite `readme.browse_uri` if the full README is needed.

## Output Format

Present a concise recommendation comparing candidates on:
- Package name, repo, version, and distro availability
- Health signals (released vs. source-only, deprecation, commit recency, stars/dependants, license)
- Key interfaces, launch files, or `pluginlib` classes it provides
- Clear recommendation (and whether to proceed with `ros-compose` or `ros-pull-module`)
