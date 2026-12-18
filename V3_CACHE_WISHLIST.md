# V3 Extended Cache Wishlist — Upstream Requests for `ros-infrastructure/rosdistro#209` / `#221`

Because this MCP server is intentionally **100% self-contained to the Format 3 extended cache** at index and query time (no live GitHub/GitLab API calls, no repo cloning, no separate `rosdep` fetches), any metadata absent from `<distro>-extended-cache.json(.gz)` limits what offline AI agents can discover or forces consumers to maintain heuristics.

This document consolidates the baseline wishlist with concrete schema and interoperability gaps discovered across the Python (`python/WISHLIST_NOTES.md`) and Rust (`rust/WISHLIST_NOTES.md`) implementations.

> **Upstream Sync (`ros-infrastructure/rosdistro#209` + `extended_cache_refactor` @ `4d5bf7c3`, incl. `#221`, `#222` native `anyOf`, `#223` `release_failures`, and simplified static schema)**: **11 of 12** wishlist items have shipped (`#1`, `#2`, `#4`, `#5`, `#6`, `#7`, `#8`, `#9` [`generated_at` + UTC timestamps], `#10`, `#11` [`.json.gz` + colocated Shape A], and `#12` [structured `truncation` without `_` prefixes]). Only item **`#3`** remains partially open (repo-level `metadata.readme_filename` & `metadata.contributing_filename` shipped in `#221`; package-level `.md`/`.rst` doc candidate fallback remains open).

## Prioritized Summary

| # | Requested Addition / Schema Tightening | Priority | Observed By | Upstream Area | Status (`extended_cache_refactor` @ `4d5bf7c3`) |
|---|---|---|---|---|---|
| 1 | Interface Definition Contents (`.msg`, `.srv`, `.action`) | **P0 — Highest Agent Impact** | Baseline, Python, Rust | Cache builder + schema | **Shipped** (`msg_definitions`, `srv_definitions`, `action_definitions`) |
| 2 | Self-Describing Distribution Metadata (`distribution_type`, `distribution_status`, `python_version`) | **P0 — Offline Correctness** | Python, Rust | Cache builder + schema | **Shipped** (optional top-level `distribution_type`, `distribution_status`, `python_version`) |
| 3 | Package-Level `.md`/`.rst` Fallback & Recorded Matched Doc Filenames | **P1 — High** | Baseline, Python, Rust | Cache builder + schema | **Partially Shipped** (`metadata.readme_filename` & `contributing_filename` shipped in `#221`; package-level `.rst`/`.md` fallback still open) |
| 4 | Standardize `repositories.<repo>.packages` Keys & Require `package_path` | **P1 — High** | Python, Rust | Cache builder + schema | **Shipped** (`^[a-zA-Z0-9][a-zA-Z0-9._-]*$` keys + required `package_path`) |
| 5 | Tighter Inner JSON Schema for Repository Distribution Specs | **P1 — High** | Python, Rust | `rosdistro_cache_3.schema.json` | **Shipped** (`$defs/distribution_repository` + repo specs, colocated under `repositories.<repo>.distribution`) |
| 6 | Launch File Summary / Extracted Arguments | **P1 — High** | Baseline, Python, Rust | Cache builder + schema | **Shipped** (`launch_summaries` via `launch_parser.py`) |
| 7 | Pluginlib XML Exports | **P2 — Medium** | Baseline, Python, Rust | Cache builder + schema | **Shipped** (`plugin_definitions`) |
| 8 | Structured Truncation Metadata Instead of In-Body Sentinel Line | **P2 — Medium** | Rust | Cache builder + schema | **Shipped** (`truncation: {kept_lines, total_lines}`) |
| 9 | Top-Level `generated_at` Timestamp & UTC Normalization | **P2 — Medium** | Baseline, Python, Rust | Cache builder + schema | **Shipped** (required top-level RFC-3339 UTC `generated_at` + normalized `last_update_time` in `#221`; GitHub branch-ref `last_commit_time` polish remains minor) |
| 10 | Companion `rosdep` Resolution Summary (Optional Pruned Section) | **P2 — Medium** | Baseline, Rust | Cache builder + schema | **Shipped** (`rosdep_resources`, with `last_update_time` in `#221`; optional pruning remains a future optimization) |
| 11 | Canonical JSON Wire Format (`.json.gz`) | **P3 — Nice-to-Have** | Rust | Cache publisher / CLI | **Shipped** (Format 3 colocated Shape A JSON + RFC 1952 `.json.gz` in `#221`) |
| 12 | Consistent `truncation` Key Naming Between Package and Repo Maps | **P3 — Polish** | Rust, Python | Cache builder + schema | **Shipped** (all `_`-prefixed keys dropped in `#221`: `metadata.truncation.{readme, contributing}` and `{source,release}.truncation`) |

---

## Detailed Status

### 1. Interface Definition Contents (`.msg`, `.srv`, `.action`) *(P0 — Shipped)*
- **Status**: **Shipped** (`rosdistro#209` / `#221`) — `$defs/source_package_resources` includes optional `msg_definitions`, `srv_definitions`, and `action_definitions` (`dict[str, str | null]`), populated from `msg_files`, `srv_files`, and `action_files`.
- **Consumer benefit**: Enables offline inspection and full-text search of message, service, and action schemas via `get_interface_details`, `search_interfaces(include_content=True)`, and `ros://distro/{distro}/package/{pkg}/interface/{kind}/{name}`.

### 2. Self-Describing Distribution Metadata (`distribution_type`, `distribution_status`, `python_version`) *(P0 — Shipped)*
- **Status**: **Shipped** (`rosdistro#209` / `#221`) — optional top-level `distribution_type` (`"ros1"` | `"ros2"` | `null`), `distribution_status` (`"active"` | `"rolling"` | `"prerelease"` | `"end-of-life"` | `null`), and `python_version` (`integer | null`) fields populated from `index-v4.yaml`.
- **Consumer benefit**: Standalone `--cache-dir` consumers get accurate REP-149 `package.xml` condition evaluation and ROS 1 vs. ROS 2 `docs.ros.org` URLs without relying on heuristics when caches populate these fields.

### 3. Package-Level `.md`/`.rst` Doc Fallback & Recorded Matched Doc Filenames *(P1 — Partially Shipped)*
- **Status**: **Partially Shipped** — `rosdistro#221` added `metadata.readme_filename` and `metadata.contributing_filename`, eliminating RST heuristics whenever those repo-root metadata fields are populated.
- **Remaining gap**: Package-level `source_package_resources` and `release_package_resources` still check only exact `'README.md'` and `'CHANGELOG.rst'`, missing packages that ship `README.rst` or `CHANGELOG.md` without recording the matched package-level filename.
- **Requested enhancement**: Support `.md`/`.rst` candidate lists at the package level and record matched filenames alongside content (or `{filename, content}` objects).

### 4. Standardize `repositories.<repo>.packages` Keys & Require `package_path` *(P1 — Shipped)*
- **Status**: **Shipped** (`rosdistro#209` / `#221`) — `$defs/repository_entry` enforces canonical package keys (`^[a-zA-Z0-9][a-zA-Z0-9._-]*$`) under `repositories.<repo>.packages`, and `$defs/source_package_resources` requires `package_path` (`""` for repo root).

### 5. Tighter Inner JSON Schema for Repository Distribution Specs *(P1 — Shipped)*
- **Status**: **Shipped** (`rosdistro#209` / `#221`) — `$defs/distribution_repository` (colocated under `repositories.<repo>.distribution`) strictly validates `source`, `doc`, `release`, `status`, `status_description`, and `status_per_package`, alongside top-level `release_platforms` and `tags`.

### 6. Launch File Summary / Extracted Arguments *(P1 — Shipped)*
- **Status**: **Shipped** (`rosdistro#209` / `#221`) — `$defs/source_package_resources` includes optional `launch_summaries` (`$defs/launch_summary`: `format`, `description`, `args`, `nodes`, `includes`).

### 7. Pluginlib XML Exports *(P2 — Shipped)*
- **Status**: **Shipped** (`rosdistro#209` / `#221`) — `$defs/source_package_resources` includes optional `plugin_definitions` (`dict[str, str | null]`), parsed and indexed via `search_plugins` and `get_package.plugin_classes`.

### 8. Structured Truncation Metadata Instead of In-Body Sentinel Line *(P2 — Shipped)*
- **Status**: **Shipped** (`rosdistro#209` / `#221`) — optional `truncation` map (`{<field>: {kept_lines, total_lines}}`) on `$defs/repository_metadata`, `$defs/source_package_resources`, and `$defs/release_package_resources`, completely removing in-body truncation sentinel regexes.

### 9. Top-Level `generated_at` Timestamp & UTC Normalization *(P2 — Shipped, Minor Follow-Up)*
- **Status**: **Shipped** (`rosdistro#221`) — required top-level RFC-3339 UTC `generated_at` timestamp and UTC-normalized `last_update_time` fields (`metadata.last_update_time`, `rosdep_resources.last_update_time`), allowing `list_distros.last_updated` to read `generated_at` directly without scanning repositories.
- **Minor remaining polish**: Confirm GitHub's `last_commit_time` provider uses the resolved commit timestamp on the tracked branch/ref rather than repo-wide `pushed_at`.

### 10. Companion `rosdep` Resolution Summary *(P2 — Shipped, Optional Pruning Follow-Up)*
- **Status**: **Shipped** (`rosdistro#209` / `#221`) — optional top-level `rosdep_resources` map (`last_update_time`, `sources`, `provider_state`, `keys.{raw, resolved}`), indexed offline via `search_system_dependencies`, `get_system_dependency`, and `ros://distro/{distro}/system_dep/{key}`. Optional pruning to distro-referenced keys remains a future size optimization if unpruned caches grow large.

### 11. Canonical JSON + Gzip Wire Format (`.json.gz`) *(P3 — Shipped)*
- **Status**: **Shipped** (`rosdistro#221`) — Format 3 uses colocated Shape A JSON compressed with standard RFC 1952 gzip (`.json` / `.json.gz`), eliminating YAML 1.1 parsing ambiguity and removing external zstd runtime dependencies from both Python and Rust.

### 12. Consistent `truncation` Key Naming Between Package and Repo Maps *(P3 — Shipped)*
- **Status**: **Shipped** (`rosdistro#221`) — leading underscores were dropped across `repository_metadata` and `truncation`, aligning `metadata.truncation.{readme, contributing}` and `{source,release}.truncation.{"README.md", "CHANGELOG.rst"}` on bare keys.
