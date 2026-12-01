# V3 Extended Cache Wishlist — Upstream Requests for `ros-infrastructure/rosdistro#209`

Because this MCP server is intentionally **100% self-contained to the V3 extended cache** at index and query time (no external GitHub API calls, no repo cloning, no separate `rosdep` fetches), any metadata absent from `<distro>-extended-cache.yaml(.gz)` limits what agents can discover offline. Below are the highest-leverage upstream additions for `rosdistro` PR #209 (and follow-up PRs):

1. **Interface Definition Contents (`.msg`, `.srv`, `.action`)** *(Highest Agent Impact)*
   - **Current V3 state**: `source_repo_resources.<repo>.<pkg>` only records relative path lists (`msg_files`, `srv_files`, `action_files`), not file contents.
   - **Requested enhancement**: Optionally cache sanitized/truncated interface file contents (e.g., a map `{"msg/LaserScan.msg": "std_msgs/Header header\n..."}` or a companion `interface_definitions` map governed by `max_lines` in `CacheConfig`).
   - **Why it helps agents**: Lets agents write accurate publishers, subscribers, service clients, and action clients entirely offline without hallucinating message fields or making live raw HTTP fetches.

2. **Launch File Summary / Arguments**
   - **Current V3 state**: `launch_files` only stores relative paths (unlike legacy `rosindex`, which parsed XML launch `<arg>`, `<node>`, and `<include>` tags from local clones).
   - **Requested enhancement**: Cache truncated launch file contents or extracted launch arguments (`<arg>` / `DeclareLaunchArgument` name, default value, and description).
   - **Why it helps agents**: Enables agents to compose and parameterize existing launch files cleanly rather than rewriting launch files from scratch.

3. **Package-Level Doc Filename Fallback & Matched Filename Metadata**
   - **Current V3 state**: Repo-level metadata (`ROOT_DOC_CANDIDATES`) checks both `.md` and `.rst` for `_readme` and `_contributing`, but package-level `DEFAULT_PACKAGE_RESOURCES` / `DEFAULT_SOURCE_PACKAGE_RESOURCES` only checks exact `'README.md'` and `'CHANGELOG.rst'` (missing `README.rst` and `CHANGELOG.md`). Moreover, `_readme` and `_contributing` do not store which filename/extension matched, forcing downstream renderers (`rosindex/_scripts/discovery.py`) to guess Markdown vs. reStructuredText heuristically.
   - **Requested enhancement**: Support `.md`/`.rst` candidate lists at the package level and record matched filenames (e.g., `_readme_filename`, `_contributing_filename`, or `{filename, content}` objects).
   - **Why it helps agents**: Avoids silently missing documentation on packages that use `README.rst` or `CHANGELOG.md` and eliminates format guessing.

4. **Pluginlib XML Exports**
   - **Current V3 state**: `<export><nav2_core plugin="${prefix}/global_planner_plugin.xml"/>` declarations exist in `package.xml`, but the referenced plugin description XML files are not cached.
   - **Requested enhancement**: Cache sanitized contents of plugin XML files referenced via `<export>/*[@plugin]`.
   - **Why it helps agents**: Allows agents to discover concrete plugin class names, base types, and descriptions across `nav2`, `moveit`, `ros2_control`, and `rviz` ecosystems offline.

5. **Companion `rosdep` Resolution Summary (Optional Pruned Section)**
   - **Current V3 state**: V3 cache does not include `rosdep` mappings. An offline server can infer that `eigen` or `libopencv-dev` is a non-ROS dependency (because it is not a package in `distribution_file`), but cannot report its Ubuntu `apt` or Python `pip` package names.
   - **Requested enhancement**: Optionally embed a pruned `rosdep_resolutions` section covering only the external dependency keys referenced by packages in that distribution (for active target platforms).
   - **Why it helps agents**: Gives agents actionable install commands (`apt` / `pip`) for system dependencies in offline environments.

6. **Top-Level `built_at` Timestamp & Consistent `_last_commit_time` Semantics**
   - **Current V3 state**: There is no top-level cache generation timestamp (consumers fall back to HTTP `Last-Modified`, file mtime, or max `_last_update_time`). Additionally, GitHub's provider populates `_last_commit_time` from repo `pushed_at` (repo-wide push timestamp), whereas `git` uses `git log -1 --format=%cI HEAD` and `gitlab` uses commit `committed_date`/`created_at`.
   - **Requested enhancement**: Add a top-level `generated_at` / `built_at` ISO-8601 timestamp in V3 cache metadata, and populate GitHub `_last_commit_time` from the resolved commit on the tracked branch/ref rather than repo-wide `pushed_at`.
   - **Why it helps agents**: Provides accurate cache staleness reporting and avoids misleading maintenance-recency signals on multi-branch repositories.
