# Python Implementation — Upstream V3 Extended Cache Wishlist Notes

While implementing the offline-capable Python MCP server strictly against `rosdistro_cache_3.schema.json` (supplementing the root `V3_CACHE_WISHLIST.md` for `ros-infrastructure/rosdistro#209`), we encountered the following concrete gaps in the V3 extended cache format:

1. **Self-Describing Distribution Metadata (`distribution_type`, `distribution_status`, `python_version`)**
   - **Observed gap**: `<distro>-extended-cache.yaml(.gz)` stores only `name` (e.g. `"noetic"`, `"rolling"`), not `distribution_type` (`"ros1"` vs `"ros2"`), `distribution_status` (`"active"`, `"rolling"`, `"end-of-life"`), or `python_version`. When loading a standalone cache file via `--cache-dir` without `index-v4.yaml`, the server cannot reliably determine `ROS_VERSION` / `ROS_PYTHON_VERSION` for REP-149 `package.xml` condition evaluation or whether to synthesize ROS 1 (`/api/<pkg>/html/`) vs ROS 2 (`/p/<pkg>/`) `docs.ros.org` URLs without hardcoding historical ROS 1 distro names.
   - **Recommendation**: Add optional top-level fields `distribution_type`, `distribution_status`, and `python_version` to the V3 cache schema (populated from `index-v4.yaml` during `rosdistro_build_cache`).

2. **Explicit `source_repo_resources` Package Key Semantics & Required `package_path`**
   - **Observed gap**: Under `$defs.repository_resources`, non-`_` keys map to `package_resources`, where real/test caches sometimes key root packages by `""` (empty string) and sometimes by package name, and `package_path` is optional. Consumers must parse `package.xml` first just to discover the true package name before merging with `release_resources[pkg_name]`.
   - **Recommendation**: Standardize non-`_` keys in `repository_resources` as canonical ROS package names (matching `release_resources`) and require `package_path` (default `""` for repo root).

3. **Recorded Matched Filenames for Cached Docs (`_readme`, `_contributing`, Package Docs)**
   - **Observed gap**: Confirming root wishlist #3 — `_readme` and `_contributing` store raw text without recording whether `.md` or `.rst` matched, forcing our URL synthesizer (`urls.py`) to apply RST content heuristics (`.. `, `` `_ ``, `::\n`) to construct `browse_uri` and `raw_uri`. Likewise, package-level resources only capture `README.md` and `CHANGELOG.rst`, missing packages that ship `README.rst` or `CHANGELOG.md`.
   - **Recommendation**: Record matched filenames alongside content (e.g., `_readme_filename`, `_contributing_filename`) and check both `.md` and `.rst` candidates at the package level.

4. **Top-Level `generated_at` / `built_at` Timestamp & Digest**
   - **Observed gap**: Confirming root wishlist #6 — there is no top-level cache build timestamp, so `list_distros.last_updated` must scan `max(_last_update_time)` across all `source_repo_resources`, which does not reflect repository removals or failed crawls.
   - **Recommendation**: Include a top-level RFC-3339 UTC `generated_at` field in the V3 cache schema.

5. **Tighter Inner Schema for `distribution_file`**
   - **Observed gap**: `rosdistro_cache_3.schema.json` currently validates `distribution_file` only as `{"type": ["object", "array"]}`. Malformed `repositories` entries (missing `url`, invalid `status_per_package`, wrong types) pass Draft 2020-12 schema validation and only surface later during ingestion.
   - **Recommendation**: Reference or inline the `distribution_file` v2 schema inside `rosdistro_cache_3.schema.json` so `--validate-only` catches distribution-level errors too.

6. **Interface Definitions, Launch Arguments, and Pluginlib XML Contents**
   - **Observed gap**: Confirming root wishlist #1, #2, #4 — `msg_files`, `srv_files`, `action_files`, and `launch_files` contain only relative paths, and `<export>/*[@plugin]` references uncached plugin XML files. Consequently, `search_interfaces` can only match interface filenames/paths rather than message field names/types, launch parameters, or pluginlib class names.
   - **Recommendation**: Optionally cache truncated `.msg`/`.srv`/`.action` contents, extracted launch `<arg>`/`DeclareLaunchArgument` metadata, and pluginlib XML exports under `CacheConfig` controls.
