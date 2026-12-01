# V3 Extended Cache Wishlist — Upstream Requests for `ros-infrastructure/rosdistro#209`

Because this MCP server is intentionally **100% self-contained to the V3 extended cache** at index and query time (no live GitHub/GitLab API calls, no repo cloning, no separate `rosdep` fetches), any metadata absent from `<distro>-extended-cache.yaml(.gz)` limits what offline AI agents can discover or forces consumers to maintain brittle heuristics.

This document consolidates the baseline wishlist with concrete schema and interoperability gaps independently discovered during the Python (`python/WISHLIST_NOTES.md`) and Rust (`rust/WISHLIST_NOTES.md`) implementations.

## Prioritized Summary

| # | Requested Addition / Schema Tightening | Priority | Observed By | Upstream Area |
|---|---|---|---|---|
| 1 | Interface Definition Contents (`.msg`, `.srv`, `.action`) | **P0 — Highest Agent Impact** | Baseline, Python, Rust | Cache builder + schema |
| 2 | Self-Describing Distribution Metadata (`distribution_type`, `distribution_status`, `python_version`) | **P0 — Offline Correctness** | Python, Rust | Cache builder + schema |
| 3 | Package-Level `.md`/`.rst` Fallback & Recorded Matched Doc Filenames | **P1 — High** | Baseline, Python, Rust | Cache builder + schema |
| 4 | Standardize `source_repo_resources.<repo>` Package Keys & Require `package_path` | **P1 — High** | Python, Rust | Cache builder + schema |
| 5 | Tighter Inner JSON Schema for `distribution_file` | **P1 — High** | Python, Rust | `rosdistro_cache_3.schema.json` |
| 6 | Launch File Summary / Extracted Arguments | **P1 — High** | Baseline, Python, Rust | Cache builder + schema |
| 7 | Pluginlib XML Exports | **P2 — Medium** | Baseline, Python, Rust | Cache builder + schema |
| 8 | Structured Truncation Metadata Instead of In-Body Sentinel Line | **P2 — Medium** | Rust | Cache builder + schema |
| 9 | Top-Level `generated_at` / `built_at` Timestamp & Consistent `_last_commit_time` | **P2 — Medium** | Baseline, Python, Rust | Cache builder + schema |
| 10 | Companion `rosdep` Resolution Summary (Optional Pruned Section) | **P2 — Medium** | Baseline, Rust | Cache builder + schema |
| 11 | Optional Canonical JSON Companion Format (`.json.gz` / `.json.zst`) | **P3 — Nice-to-Have** | Rust | Cache publisher / CLI |

---

## Detailed Upstream Proposals

### 1. Interface Definition Contents (`.msg`, `.srv`, `.action`) *(P0 — Highest Agent Impact)*
- **Observed by**: Baseline design, confirmed by Python & Rust teams.
- **Current V3 state**: `source_repo_resources.<repo>.<pkg>` only records relative path lists (`msg_files`, `srv_files`, `action_files`), not file contents. Consequently, `search_interfaces` can only match filenames and paths, not message field names or types.
- **Requested enhancement**: Optionally cache sanitized/truncated interface file contents (e.g., a map `{"msg/LaserScan.msg": "std_msgs/Header header\n..."}` or a companion `interface_definitions` map governed by `max_lines` in `CacheConfig`).
- **Why it helps agents**: Lets agents write accurate publishers, subscribers, service clients, and action clients entirely offline without hallucinating message fields or making live raw HTTP fetches.

### 2. Self-Describing Distribution Metadata (`distribution_type`, `distribution_status`, `python_version`) *(P0 — Offline Correctness)*
- **Observed by**: Independently discovered by both Python (`DEC-PY-006`) and Rust (`DEC-RS-009`) teams.
- **Current V3 state**: `<distro>-extended-cache.yaml(.gz)` stores only `name` (e.g. `"noetic"`, `"rolling"`), omitting `distribution_type` (`"ros1"` vs. `"ros2"`), `distribution_status` (`"active"`, `"rolling"`, `"prerelease"`, `"end-of-life"`), and `python_version`.
- **Impact**: When loading a standalone cache file offline via `--cache-dir` without `index-v4.yaml`, consumers cannot deterministically evaluate REP-149 `ROS_VERSION` / `ROS_PYTHON_VERSION` conditions or decide between ROS 1 (`/api/<pkg>/html/`) and ROS 2 (`/p/<pkg>/`) `docs.ros.org` URLs without hardcoding a closed allowlist of historical ROS 1 distro names.
- **Requested enhancement**: Add optional top-level fields (`distribution_type`, `distribution_status`, `python_version`, or a `distribution_metadata: {type, status, python_version}` object) populated from `index-v4.yaml` during `rosdistro_build_cache`.

### 3. Package-Level Doc Filename Fallback & Recorded Matched Filenames *(P1 — High)*
- **Observed by**: Baseline design, confirmed by Python (`urls.py`) & Rust (`urls.rs`) teams.
- **Current V3 state**: Repo-level metadata (`ROOT_DOC_CANDIDATES`) checks both `.md` and `.rst` for `_readme` and `_contributing`, but package-level `DEFAULT_PACKAGE_RESOURCES` / `DEFAULT_SOURCE_PACKAGE_RESOURCES` only checks exact `'README.md'` and `'CHANGELOG.rst'` (silently missing packages using `README.rst` or `CHANGELOG.md`). Moreover, `_readme` and `_contributing` do not store which filename/extension matched, forcing downstream URL synthesizers and renderers to guess Markdown vs. reStructuredText heuristically (`.. `, `` `_ ``, `::\n`).
- **Requested enhancement**: Support `.md`/`.rst` candidate lists at the package level and record matched filenames alongside content (e.g., `_readme_filename`, `_contributing_filename`, or `{filename, content}` objects).
- **Why it helps agents**: Prevents silent doc omissions and guarantees accurate `browse_uri` / `raw_uri` links without heuristic guessing.

### 4. Standardize `source_repo_resources.<repo>` Package Keys & Require `package_path` *(P1 — High)*
- **Observed by**: Independently discovered by both Python (`DEC-PY-007`) and Rust (`DEC-RS-010`) teams.
- **Current V3 state**: Under `$defs.repository_resources`, non-`_` keys map to `package_resources`, but real and test caches use inconsistent keys (sometimes canonical package name, sometimes relative directory path, and sometimes `""` for root-level single-package repos), while `package_path` is optional. Meanwhile `release_resources` and `status_per_package` are keyed strictly by canonical `<name>` from `package.xml`.
- **Impact**: Every consumer must parse `package.xml` before it can even join a source package with `release_resources` or `status_per_package`, complicating streaming and strongly-typed deserialization.
- **Requested enhancement**: Guarantee that non-`_` keys under `source_repo_resources.<repo>` are always canonical ROS package names (matching `release_resources`), and require `package_path` (using `""` for repo root).

### 5. Tighter Inner JSON Schema for `distribution_file` *(P1 — High)*
- **Observed by**: Independently discovered by both Python & Rust teams.
- **Current V3 state**: `rosdistro_cache_3.schema.json` currently validates `distribution_file` only as `{"type": ["object", "array"]}`, leaving `repositories.<repo>.{source, doc, release, status, status_per_package}` and `release_platforms` completely unvalidated at the JSON Schema layer.
- **Impact**: Malformed `repositories` entries (missing `url`, invalid `status_per_package`, wrong types) pass `--validate-only` and only surface later during ingestion.
- **Requested enhancement**: Reference or inline a `$defs/distribution_file` v2 schema inside `rosdistro_cache_3.schema.json` so strict Draft 2020-12 validation catches distribution-level errors too.

### 6. Launch File Summary / Extracted Arguments *(P1 — High)*
- **Observed by**: Baseline design, confirmed by Python & Rust teams.
- **Current V3 state**: `launch_files` only stores relative paths (unlike legacy `rosindex`, which parsed XML launch `<arg>`, `<node>`, and `<include>` tags from local clones).
- **Requested enhancement**: Cache truncated launch file contents or extracted launch arguments (`<arg>` / `DeclareLaunchArgument` name, default value, and description).
- **Why it helps agents**: Enables agents to compose and parameterize existing launch files cleanly rather than rewriting launch files from scratch.

### 7. Pluginlib XML Exports *(P2 — Medium)*
- **Observed by**: Baseline design, confirmed by Python & Rust teams.
- **Current V3 state**: `<export><nav2_core plugin="${prefix}/global_planner_plugin.xml"/>` declarations exist in `package.xml`, but the referenced plugin description XML files are not cached.
- **Requested enhancement**: Cache sanitized contents of plugin XML files referenced via `<export>/*[@plugin]`.
- **Why it helps agents**: Allows agents to discover concrete plugin class names, base types, and descriptions across `nav2`, `moveit`, `ros2_control`, and `rviz` ecosystems offline.

### 8. Structured Truncation Metadata Instead of In-Body Sentinel Line *(P2 — Medium)*
- **Observed by**: Rust team (`rust/WISHLIST_NOTES.md`).
- **Current V3 state**: Cached `README.md`, `CHANGELOG.rst`, `_readme`, and `_contributing` append a literal final line (`Truncated content at N of M lines`) inside the document text.
- **Impact**: Consumers must regex-match the final line to compute `truncated: true`, and LLM agents reading raw Markdown/RST receive a synthetic non-source sentinel line appended to documentation.
- **Requested enhancement**: Store truncation state out-of-band (e.g. `_truncation: {readme: {kept_lines: 100, total_lines: 185}}`) or use structured doc objects `{filename, content, truncated, total_lines}` (combining cleanly with item #3).

### 9. Top-Level `generated_at` / `built_at` Timestamp & Consistent `_last_commit_time` Semantics *(P2 — Medium)*
- **Observed by**: Baseline design, confirmed by Python & Rust teams.
- **Current V3 state**: There is no top-level cache build timestamp (so `list_distros.last_updated` must scan `max(_last_update_time)` across `source_repo_resources`, missing repository removals or failed crawls). Additionally, GitHub's provider populates `_last_commit_time` from repo-wide `pushed_at`, whereas `git` uses `git log -1 --format=%cI HEAD` and `gitlab` uses commit `committed_date`/`created_at`.
- **Requested enhancement**: Add a top-level RFC-3339 UTC `generated_at` / `built_at` timestamp in V3 cache metadata, and populate GitHub `_last_commit_time` from the resolved commit on the tracked branch/ref rather than repo-wide `pushed_at`.
- **Why it helps agents**: Provides accurate cache staleness reporting and avoids misleading maintenance-recency signals on multi-branch repositories.

### 10. Companion `rosdep` Resolution Summary (Optional Pruned Section) *(P2 — Medium)*
- **Observed by**: Baseline design, confirmed by Rust team.
- **Current V3 state**: V3 caches do not include `rosdep` mappings. An offline server can infer that `eigen` or `libopencv-dev` is a non-ROS dependency (absent from `distribution_file`), but cannot report its Ubuntu `apt` or Python `pip` package names.
- **Requested enhancement**: Optionally embed a pruned `rosdep_resolutions` section covering only external dependency keys referenced by packages in that distribution (for active target platforms).
- **Why it helps agents**: Gives agents actionable install commands (`apt` / `pip`) for system dependencies in offline environments.

### 11. Optional Canonical JSON Companion Format (`.json.gz` / `.json.zst`) *(P3 — Nice-to-Have)*
- **Observed by**: Rust team (`DEC-RS-001`, `rust/WISHLIST_NOTES.md`).
- **Current V3 state**: V3 caches rely heavily on YAML 1.1 anchors/aliases (`&idNNN`/`*idNNN`) for deduplication across `release_resources` and `source_repo_resources`. Non-Python YAML parsers require elevated alias-replay limits and careful YAML 1.1 vs. 1.2 scalar handling (`yes`/`no`/`on`/`off`, leading-zero numeric refs/tags), and YAML parsing dominates cold startup CPU time compared to JSON.
- **Requested enhancement**: Publish an optional `.json.gz` or `.json.zst` companion alongside `.yaml.gz` (under zstd/gzip compression, repeated strings deduplicate tightly in the compression window with zero alias-bomb complexity and much faster cold parsing across all languages).
