# V3 Extended Cache Wishlist — Upstream Requests for `ros-infrastructure/rosdistro#209`

Because this MCP server is intentionally **100% self-contained to the V3 extended cache** at index and query time (no live GitHub/GitLab API calls, no repo cloning, no separate `rosdep` fetches), any metadata absent from `<distro>-extended-cache.json(.zst)` (originally `<distro>-extended-cache.yaml(.gz)`) limits what offline AI agents can discover or forces consumers to maintain brittle heuristics.

This document consolidates the baseline wishlist with concrete schema and interoperability gaps independently discovered during the Python (`python/WISHLIST_NOTES.md`) and Rust (`rust/WISHLIST_NOTES.md`) implementations.

> **Upstream Sync (`ros-infrastructure/rosdistro#209`, branch `extended_cache_refactor` @ `b401eeccb388833031ae65a58038a50f0b45d828`)**: **9 of 11** wishlist items have shipped upstream (items `#1`, `#2`, `#4`, `#5`, `#6`, `#7`, `#8`, `#10`, `#11`). Only items **`#3`** and **`#9`** remain open.

## Prioritized Summary

| # | Requested Addition / Schema Tightening | Priority | Observed By | Upstream Area | Status (`rosdistro#209` @ `b401eeccb`) |
|---|---|---|---|---|---|
| 1 | Interface Definition Contents (`.msg`, `.srv`, `.action`) | **P0 — Highest Agent Impact** | Baseline, Python, Rust | Cache builder + schema | **Shipped** (`msg_definitions`, `srv_definitions`, `action_definitions`) |
| 2 | Self-Describing Distribution Metadata (`distribution_type`, `distribution_status`, `python_version`) | **P0 — Offline Correctness** | Python, Rust | Cache builder + schema | **Shipped** (optional top-level `distribution_type`, `distribution_status`, `python_version`) |
| 3 | Package-Level `.md`/`.rst` Fallback & Recorded Matched Doc Filenames | **P1 — High** | Baseline, Python, Rust | Cache builder + schema | **Open** |
| 4 | Standardize `source_repo_resources.<repo>` Package Keys & Require `package_path` | **P1 — High** | Python, Rust | Cache builder + schema | **Shipped** (`^[a-zA-Z0-9][a-zA-Z0-9._-]*$` keys + required `package_path`) |
| 5 | Tighter Inner JSON Schema for `distribution_file` | **P1 — High** | Python, Rust | `rosdistro_cache_3.schema.json` | **Shipped** (`$defs/distribution_file`) |
| 6 | Launch File Summary / Extracted Arguments | **P1 — High** | Baseline, Python, Rust | Cache builder + schema | **Shipped** (`launch_summaries` via `launch_parser.py`) |
| 7 | Pluginlib XML Exports | **P2 — Medium** | Baseline, Python, Rust | Cache builder + schema | **Shipped** (`plugin_definitions`) |
| 8 | Structured Truncation Metadata Instead of In-Body Sentinel Line | **P2 — Medium** | Rust | Cache builder + schema | **Shipped** (`_truncation: {kept_lines, total_lines}`) |
| 9 | Top-Level `generated_at` / `built_at` Timestamp & Consistent `_last_commit_time` | **P2 — Medium** | Baseline, Python, Rust | Cache builder + schema | **Open** |
| 10 | Companion `rosdep` Resolution Summary (Optional Pruned Section) | **P2 — Medium** | Baseline, Rust | Cache builder + schema | **Shipped** (`rosdep_resources`, unpruned) |
| 11 | Optional Canonical JSON Companion Format (`.json.gz` / `.json.zst`) | **P3 — Nice-to-Have** | Rust | Cache publisher / CLI | **Shipped** (Format 3 replaced YAML with `.json` / `.json.zst`, `window_log=27`) |

---

## Detailed Upstream Proposals

### 1. Interface Definition Contents (`.msg`, `.srv`, `.action`) *(P0 — Highest Agent Impact)*
- **Status**: **Shipped in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** — `$defs/source_package_resources` includes optional `msg_definitions`, `srv_definitions`, and `action_definitions` (`dict[str, str]`, sanitized/truncated), populated from `msg_files`, `srv_files`, and `action_files`.
- **Observed by**: Baseline design, confirmed by Python & Rust teams.
- **Prior V3 state**: `source_repo_resources.<repo>.<pkg>` only recorded relative path lists (`msg_files`, `srv_files`, `action_files`), not file contents. Consequently, `search_interfaces` could only match filenames and paths, not message field names or types.
- **Requested enhancement**: Optionally cache sanitized/truncated interface file contents (e.g., a map `{"msg/LaserScan.msg": "std_msgs/Header header\n..."}` or a companion `interface_definitions` map governed by `max_lines` in `CacheConfig`).
- **Why it helps agents**: Lets agents write accurate publishers, subscribers, service clients, and action clients entirely offline without hallucinating message fields or making live raw HTTP fetches.

### 2. Self-Describing Distribution Metadata (`distribution_type`, `distribution_status`, `python_version`) *(P0 — Offline Correctness)*
- **Status**: **Shipped in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** — optional top-level `distribution_type` (`"ros1"` | `"ros2"`), `distribution_status` (`"active"` | `"rolling"` | `"prerelease"` | `"end-of-life"`), and `python_version` (`"2"` | `"3"`) fields added to schema and populated from `index-v4.yaml` via `get_package_condition_context()`.
- **Observed by**: Independently discovered by both Python (`DEC-PY-006`) and Rust (`DEC-RS-009`) teams.
- **Prior V3 state**: `<distro>-extended-cache` originally stored only `name` (e.g. `"noetic"`, `"rolling"`), omitting `distribution_type`, `distribution_status`, and `python_version`.
- **Impact**: When loading a standalone cache file offline via `--cache-dir` without `index-v4.yaml`, consumers could not deterministically evaluate REP-149 `ROS_VERSION` / `ROS_PYTHON_VERSION` conditions or decide between ROS 1 (`/api/<pkg>/html/`) and ROS 2 (`/p/<pkg>/`) `docs.ros.org` URLs without hardcoding a closed allowlist of historical ROS 1 distro names.
- **Requested enhancement**: Add optional top-level fields (`distribution_type`, `distribution_status`, `python_version`, or a `distribution_metadata: {type, status, python_version}` object) populated from `index-v4.yaml` during `rosdistro_build_cache`.

### 3. Package-Level Doc Filename Fallback & Recorded Matched Doc Filenames *(P1 — High)*
- **Status**: **Open** — still absent at `b401eeccb388833031ae65a58038a50f0b45d828`. Package-level `DEFAULT_SOURCE_PACKAGE_RESOURCES` still checks only exact `'README.md'` and `'CHANGELOG.rst'`, and `_readme` / `_contributing` still do not record which filename matched.
- **Observed by**: Baseline design, confirmed by Python (`urls.py`) & Rust (`urls.rs`) teams.
- **Current V3 state**: Repo-level metadata (`ROOT_DOC_CANDIDATES`) checks both `.md` and `.rst` for `_readme` and `_contributing`, but package-level `DEFAULT_PACKAGE_RESOURCES` / `DEFAULT_SOURCE_PACKAGE_RESOURCES` only checks exact `'README.md'` and `'CHANGELOG.rst'` (silently missing packages using `README.rst` or `CHANGELOG.md`). Moreover, `_readme` and `_contributing` do not store which filename/extension matched, forcing downstream URL synthesizers and renderers to guess Markdown vs. reStructuredText heuristically (`.. `, `` `_ ``, `::\n`).
- **Requested enhancement**: Support `.md`/`.rst` candidate lists at the package level and record matched filenames alongside content (e.g., `_readme_filename`, `_contributing_filename`, or `{filename, content}` objects).
- **Why it helps agents**: Prevents silent doc omissions and guarantees accurate `browse_uri` / `raw_uri` links without heuristic guessing.

### 4. Standardize `source_repo_resources.<repo>` Package Keys & Require `package_path` *(P1 — High)*
- **Status**: **Shipped in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** — `$defs/repository_resources` enforces `patternProperties` `^[a-zA-Z0-9][a-zA-Z0-9._-]*$` (eliminating `""` keys), and `$defs/source_package_resources` requires `package_path` (`""` for repo root).
- **Observed by**: Independently discovered by both Python (`DEC-PY-007`) and Rust (`DEC-RS-010`) teams.
- **Prior V3 state**: Under `$defs.repository_resources`, non-`_` keys inconsistently used `""` or relative paths and omitted `package_path`, forcing consumers to parse `package.xml` before joining with `release_resources` or `status_per_package`.
- **Requested enhancement**: Guarantee that non-`_` keys under `source_repo_resources.<repo>` are always canonical ROS package names (matching `release_resources`), and require `package_path` (using `""` for repo root).

### 5. Tighter Inner JSON Schema for `distribution_file` *(P1 — High)*
- **Status**: **Shipped in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** — `$defs/distribution_file` strictly validates `repositories` (`doc`, `release`, `source`, `status`, `status_per_package`, `tags`), `release_platforms`, `type`, and `version`.
- **Observed by**: Independently discovered by both Python & Rust teams.
- **Prior V3 state**: `rosdistro_cache_3.schema.json` validated `distribution_file` only as `{"type": ["object", "array"]}`, leaving `repositories` and `release_platforms` unvalidated at the JSON Schema layer.
- **Requested enhancement**: Reference or inline a `$defs/distribution_file` v2 schema inside `rosdistro_cache_3.schema.json` so strict Draft 2020-12 validation catches distribution-level errors too.

### 6. Launch File Summary / Extracted Arguments *(P1 — High)*
- **Status**: **Shipped in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** — `$defs/source_package_resources` adds optional `launch_summaries` parsed statically by `launch_parser.py` (extracting `format`, `arguments`, `nodes`, `includes`).
- **Observed by**: Baseline design, confirmed by Python & Rust teams.
- **Prior V3 state**: `launch_files` only stored relative paths (unlike legacy `rosindex`, which parsed XML launch `<arg>`, `<node>`, and `<include>` tags from local clones).
- **Requested enhancement**: Cache truncated launch file contents or extracted launch arguments (`<arg>` / `DeclareLaunchArgument` name, default value, and description).
- **Why it helps agents**: Enables agents to compose and parameterize existing launch files cleanly rather than rewriting launch files from scratch.

### 7. Pluginlib XML Exports *(P2 — Medium)*
- **Status**: **Shipped in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** — `$defs/source_package_resources` adds optional `plugin_definitions` (`dict[str, str]`, sanitized plugin XML contents discovered via `<export>/*[@plugin]` and CMake `pluginlib_export_plugin_description_file()`).
- **Observed by**: Baseline design, confirmed by Python & Rust teams.
- **Prior V3 state**: `<export><nav2_core plugin="${prefix}/global_planner_plugin.xml"/>` declarations existed in `package.xml`, but the referenced plugin description XML files were not cached.
- **Requested enhancement**: Cache sanitized contents of plugin XML files referenced via `<export>/*[@plugin]`.
- **Why it helps agents**: Allows agents to discover concrete plugin class names, base types, and descriptions across `nav2`, `moveit`, `ros2_control`, and `rviz` ecosystems offline.

### 8. Structured Truncation Metadata Instead of In-Body Sentinel Line *(P2 — Medium)*
- **Status**: **Shipped in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** — optional `_truncation` map (`{<field>: {kept_lines, total_lines}}`) added on both `$defs/repository_resources` (keys `_readme`, `_contributing`) and `$defs/source_package_resources` (keys `README.md`, `CHANGELOG.rst`), replacing in-body sentinel lines.
- **Observed by**: Rust team (`rust/WISHLIST_NOTES.md`).
- **Prior V3 state**: Cached `README.md`, `CHANGELOG.rst`, `_readme`, and `_contributing` appended a literal final line (`Truncated content at N of M lines`) inside the document text.
- **Requested enhancement**: Store truncation state out-of-band (e.g. `_truncation: {readme: {kept_lines: 100, total_lines: 185}}`) or use structured doc objects `{filename, content, truncated, total_lines}` (combining cleanly with item #3).

### 9. Top-Level `generated_at` / `built_at` Timestamp & Consistent `_last_commit_time` Semantics *(P2 — Medium)*
- **Status**: **Open** — still absent at `b401eeccb388833031ae65a58038a50f0b45d828`. No top-level `generated_at` / `built_at` field exists yet, and GitHub provider `_last_commit_time` still reads repo-wide `pushed_at`.
- **Observed by**: Baseline design, confirmed by Python & Rust teams.
- **Current V3 state**: There is no top-level cache build timestamp (so `list_distros.last_updated` must scan `max(_last_update_time)` across `source_repo_resources`, missing repository removals or failed crawls). Additionally, GitHub's provider populates `_last_commit_time` from repo-wide `pushed_at`, whereas `git` uses `git log -1 --format=%cI HEAD` and `gitlab` uses commit `committed_date`/`created_at`.
- **Requested enhancement**: Add a top-level RFC-3339 UTC `generated_at` / `built_at` timestamp in V3 cache metadata, and populate GitHub `_last_commit_time` from the resolved commit on the tracked branch/ref rather than repo-wide `pushed_at`.
- **Why it helps agents**: Provides accurate cache staleness reporting and avoids misleading maintenance-recency signals on multi-branch repositories.

### 10. Companion `rosdep` Resolution Summary (Optional Pruned Section) *(P2 — Medium)*
- **Status**: **Shipped in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** *(caveat: unpruned)* — optional top-level `rosdep_resources` map added (`rosdep_cache.py`, with stringified JSON-compatible dict keys), populated across configured rosdep sources rather than pruned to distro-referenced keys.
- **Observed by**: Baseline design, confirmed by Rust team.
- **Prior V3 state**: V3 caches did not include `rosdep` mappings. An offline server could infer that `eigen` or `libopencv-dev` is a non-ROS dependency, but could not report Ubuntu `apt` or Python `pip` package names.
- **Requested enhancement**: Optionally embed a pruned `rosdep_resolutions` section covering external dependency keys referenced by packages in that distribution (for active target platforms).
- **Why it helps agents**: Gives agents actionable install commands (`apt` / `pip`) for system dependencies in offline environments.

### 11. Optional Canonical JSON Companion Format (`.json.gz` / `.json.zst`) *(P3 — Nice-to-Have)*
- **Status**: **Shipped (as replacement) in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** — Format 3 replaced `.yaml`/`.yaml.gz` outright with canonical `.json` and `.json.zst` (`enable_ldm=True`, `ZSTD_WINDOW_LOG=27`, derived via `index.py`).
- **Observed by**: Rust team (`DEC-RS-001`, `rust/WISHLIST_NOTES.md`).
- **Prior V3 state**: V3 caches relied heavily on YAML 1.1 anchors/aliases (`&idNNN`/`*idNNN`), requiring elevated alias-replay limits and YAML 1.1/1.2 scalar normalization across languages.
- **Requested enhancement**: Publish `.json.gz` or `.json.zst` alongside (or replacing) `.yaml.gz` so strings deduplicate in the compression window with zero alias-bomb complexity and much faster cold parsing across all languages.
