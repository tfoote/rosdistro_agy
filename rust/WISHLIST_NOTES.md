# Rust Implementation Notes on Format 3 Extended Cache Gaps (`rosdistro#209`)

## Adopted in Format 3 JSON + Zstandard Schema Upgrade

Most high-leverage interoperability gaps identified during Milestone 1B have now been cleanly resolved in the updated Format 3 schema (`shared/rosdistro_cache_3.schema.json`):
- **Resolved**: Self-describing top-level `distribution_type`, `distribution_status`, and `python_version` fields enable offline standalone `--cache-dir` evaluation of REP-149 conditions and ROS 1 vs ROS 2 `docs.ros.org` links without heuristics.
- **Resolved**: Canonical package keys under `source_repo_resources.<repo>` with required `package_path` eliminate empty-key (`""`) disambiguation shims.
- **Resolved**: Structured `_truncation` maps (`kept_lines` / `total_lines`) eliminate brittle regex matching on synthetic truncation footer lines.
- **Resolved**: Clean break to `.json` / `.json.zst` (long-distance Zstandard `window_log=27`) eliminates YAML 1.1 alias-bomb complexity and accelerates cold ingestion dramatically.
- **Resolved**: Interface definitions (`msg_definitions`, `srv_definitions`, `action_definitions`), `launch_summaries`, `plugin_definitions`, and `rosdep_resources` are now first-class cache fields.

## Remaining Upstream Opportunities

1. **Schema Validation for `distribution_file` Internals**
   - **Observation**: `rosdistro_cache_3.schema.json` validates `distribution_file` as `"type": ["object", "array"]` with `minItems: 1`, leaving `repositories.<repo>.{source,doc,release,status,status_per_package}` and `release_platforms` unvalidated at the JSON Schema layer.
   - **Impact**: Malformed `repositories` entries slip past `--validate-only` and only surface during downstream ingestion.
   - **Suggestion**: Add a `$defs/distribution_file` schema definition covering `repositories` and `release_platforms`.

2. **Consistent `_truncation` Key Naming Between Package and Repo Maps**
   - **Observation**: Package-level `_truncation` uses bare filenames (`"README.md"`, `"CHANGELOG.rst"`), whereas repo-level `_truncation` uses leading-underscore keys (`"_readme"`, `"_contributing"`).
   - **Impact**: Consumers must keep two separate key-lookup conventions when extracting truncation metadata across package and repo fallback paths.
   - **Suggestion**: Document this asymmetry clearly (already captured in `shared/rosdistro_cache_3.schema.json` and `shared/mcp_contract.md`), or consider harmonizing in a future format revision.

3. **Actual Matched Doc Filenames for Repo-Root Fallback**
   - **Observation**: Repo-level `_readme` and `_contributing` store text content without recording whether the upstream file was `.md`, `.rst`, or extensionless `README`.
   - **Impact**: Deterministic `browse_uri` / `raw_uri` synthesis still relies on lightweight RST heuristic detection to choose between `README.rst`/`README.md` and `CONTRIBUTING.rst`/`CONTRIBUTING.md`.
   - **Suggestion**: Optional `_readme_filename` / `_contributing_filename` metadata keys would make link synthesis 100% exact even for Markdown files containing RST-like substrings.
