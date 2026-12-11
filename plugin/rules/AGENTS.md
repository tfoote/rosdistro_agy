# ROS Distro Discovery Routing

This plugin provides the local `ros` MCP server backed by ROS Distro Format 3 extended caches (upstream ROS or a user-configured custom `rosdistro` fork).

When the user asks to design, build, integrate, migrate, or debug a ROS or ROS 2 robotics system, follow these rules:

1. **Discover before inventing**: Before writing custom ROS nodes, `.msg`/`.srv`/`.action` definitions, launch files, `pluginlib` plugins, or `package.xml` dependencies, query the `ros` MCP server to check what maintained packages, interfaces, and plugins already exist in the target ROS distribution.
2. **Confirm the target ROS distribution**: Call `list_distros` (and check workspace cues like `ROS_DISTRO`, devcontainer/Dockerfiles, or existing `package.xml` files) so lookups match the user's actual distro (e.g., `humble`, `jazzy`, `kilted`, `rolling`, or a custom fork distro).
3. **Verify exact contracts instead of relying on training memory**:
   - Use `get_interface_details` to read exact `.msg`, `.srv`, `.action` field definitions and static `launch_summaries` before generating publisher/subscriber/action/launch code.
   - Use `search_plugins` to find exact `pluginlib` class names and `base_class_type` contracts.
   - Use `get_system_dependency` to resolve exact `rosdep` keys for the target OS/version.
4. **Prefer healthy ecosystem packages**: Check `released`, `is_deprecated`, `dependants_count`, `stars`, `last_commit_time`, and `licenses` via `get_package` / `compare_package_distros` before recommending or pulling a package.
5. **Load the matching skill for multi-step workflows**:
   - `ros-discover` — searching and vetting packages, repos, interfaces, plugins, or system dependencies.
   - `ros-compose` — architecting a multi-package ROS robotics application with verified topic/action/launch/plugin contracts.
   - `ros-pull-module` — pulling chosen packages into a workspace via binary deps (`package.xml` + `rosdep`/`apt`) or source overlays (`.repos` + `vcs import`).
   - `ros-configure-fork` — configuring, validating, or switching custom `rosdistro` forks, local cache directories, or named fork profiles.
