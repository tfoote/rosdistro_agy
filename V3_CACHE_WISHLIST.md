# V3 Extended Cache Wishlist — Upstream Requests for `ros-infrastructure/rosdistro#209`

Because this MCP server is intentionally **100% self-contained to the V3 extended cache** at index and query time (no live GitHub/GitLab API calls, no repo cloning, no separate `rosdep` fetches), any metadata absent from `<distro>-extended-cache.json(.zst)` (originally `<distro>-extended-cache.yaml(.gz)`) limits what offline AI agents can discover or forces consumers to maintain brittle heuristics.

This document consolidates the baseline wishlist with concrete schema and interoperability gaps independently discovered during the Python (`python/WISHLIST_NOTES.md`) and Rust (`rust/WISHLIST_NOTES.md`) implementations across Milestone 1 and Phase 1 (v2).

> **Upstream Sync (`ros-infrastructure/rosdistro#209` + [`rosdistro#221`](https://github.com/ros-infrastructure/rosdistro/pull/221) @ `03cc2b7f`)**: **11 of 12** wishlist items have shipped (items `#1`, `#2`, `#4`, `#5`, `#6`, `#7`, `#8`, `#9` [`generated_at` + UTC timestamps], `#10`, `#11` [`.json.gz` + colocated Shape A], and `#12` [structured `truncation` without `_` prefixes]). Item **`#3`** is partially shipped (repo-level `readme_filename` & `contributing_filename` shipped in `#221`; only package-level `.md`/`.rst` doc fallback remains open).

## Prioritized Summary

| # | Requested Addition / Schema Tightening | Priority | Observed By | Upstream Area | Status (`rosdistro#221` @ `03cc2b7f`) |
|---|---|---|---|---|---|
| 1 | Interface Definition Contents (`.msg`, `.srv`, `.action`) | **P0 — Highest Agent Impact** | Baseline, Python, Rust | Cache builder + schema | **Shipped** (`msg_definitions`, `srv_definitions`, `action_definitions`) |
| 2 | Self-Describing Distribution Metadata (`distribution_type`, `distribution_status`, `python_version`) | **P0 — Offline Correctness** | Python, Rust | Cache builder + schema | **Shipped** (optional top-level `distribution_type`, `distribution_status`, `python_version`) |
| 3 | Package-Level `.md`/`.rst` Fallback & Recorded Matched Doc Filenames | **P1 — High** | Baseline, Python, Rust | Cache builder + schema | **Partially Shipped** (`metadata.readme_filename` & `contributing_filename` shipped in `#221`; package-level `.rst`/`.md` fallback still open) |
| 4 | Standardize `repositories.<repo>.packages` Keys & Require `package_path` | **P1 — High** | Python, Rust | Cache builder + schema | **Shipped** (`^[a-zA-Z0-9][a-zA-Z0-9._-]*$` keys + required `package_path`) |
| 5 | Tighter Inner JSON Schema for Repository Distribution Specs | **P1 — High** | Python, Rust | `rosdistro_cache_3.schema.json` | **Shipped** (`$defs/distribution_repository` + repo specs, colocated under `repositories.<repo>.distribution`) |
| 6 | Launch File Summary / Extracted Arguments | **P1 — High** | Baseline, Python, Rust | Cache builder + schema | **Shipped** (`launch_summaries` via `launch_parser.py`) |
| 7 | Pluginlib XML Exports | **P2 — Medium** | Baseline, Python, Rust | Cache builder + schema | **Shipped** (`plugin_definitions`) |
| 8 | Structured Truncation Metadata Instead of In-Body Sentinel Line | **P2 — Medium** | Rust | Cache builder + schema | **Shipped** (`truncation: {kept_lines, total_lines}`) |
| 9 | Top-Level `generated_at` Timestamp & UTC Normalization | **P2 — Medium** | Baseline, Python, Rust | Cache builder + schema | **Shipped** (required top-level RFC-3339 UTC `generated_at` + normalized `last_update_time` in `#221`; GitHub `_last_commit_time` branch-ref polish remains minor) |
| 10 | Companion `rosdep` Resolution Summary (Optional Pruned Section) | **P2 — Medium** | Baseline, Rust | Cache builder + schema | **Shipped** (`rosdep_resources`, with `last_update_time` in `#221`) |
| 11 | Canonical JSON Companion Format (`.json.gz`) | **P3 — Nice-to-Have** | Rust | Cache publisher / CLI | **Shipped** (Format 3 colocated Shape A JSON + RFC 1952 `.json.gz` in `#221`) |
| 12 | Consistent `truncation` Key Naming Between Package and Repo Maps | **P3 — Polish** | Rust, Python | Cache builder + schema | **Shipped** (all `_`-prefixed keys dropped in `#221`: `metadata.truncation.{readme, contributing}` and `{source,release}.truncation`) |

---

## Detailed Upstream Proposals

### 1. Interface Definition Contents (`.msg`, `.srv`, `.action`) *(P0 — Highest Agent Impact)*
- **Status**: **Shipped in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** — `$defs/source_package_resources` includes optional `msg_definitions`, `srv_definitions`, and `action_definitions` (`dict[str, str | null]`), populated from `msg_files`, `srv_files`, and `action_files`.
- **Observed by**: Baseline design, confirmed by Python & Rust teams.
- **Prior V3 state**: `source_repo_resources.<repo>.<pkg>` only recorded relative path lists (`msg_files`, `srv_files`, `action_files`), not file contents. Consequently, `search_interfaces` could only match filenames and paths, not message field names or types.
- **Why it helps agents**: Lets agents write accurate publishers, subscribers, service clients, and action clients entirely offline without hallucinating message fields or making live raw HTTP fetches (now exposed via `get_interface_details`, `search_interfaces(include_content=True)`, and `ros://distro/{distro}/package/{pkg}/interface/{kind}/{name}`).

### 2. Self-Describing Distribution Metadata (`distribution_type`, `distribution_status`, `python_version`) *(P0 — Offline Correctness)*
- **Status**: **Shipped in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** — optional top-level `distribution_type` (`"ros1"` | `"ros2"` | `null`), `distribution_status` (`"active"` | `"rolling"` | `"prerelease"` | `"end-of-life"` | `null`), and `python_version` (`integer | null`) fields added to schema and populated from `index-v4.yaml`.
- **Observed by**: Independently discovered by both Python (`DEC-PY-006`, `DEC-PY-014`) and Rust (`DEC-RS-009`) teams.
- **Prior V3 state**: `<distro>-extended-cache` originally stored only `name` (e.g. `"noetic"`, `"rolling"`), forcing standalone `--cache-dir` consumers to hardcode a closed allowlist of historical ROS 1 distro names for REP-149 conditions and ROS 1 vs. ROS 2 `docs.ros.org` links.

### 3. Package-Level Doc Filename Fallback & Recorded Matched Doc Filenames *(P1 — High)*
- **Status**: **Open** — still absent at `b401eeccb388833031ae65a58038a50f0b45d828`. Package-level `DEFAULT_SOURCE_PACKAGE_RESOURCES` still checks only exact `'README.md'` and `'CHANGELOG.rst'`, and repo-level `_readme` / `_contributing` still do not record whether the matched file was `.md`, `.rst`, or extensionless `README`.
- **Observed by**: Baseline design, re-confirmed in Phase 1 by Python (`urls.py`) and Rust (`rust/WISHLIST_NOTES.md`).
- **Current V3 state**: Repo-level metadata (`ROOT_DOC_CANDIDATES`) checks both `.md` and `.rst` for `_readme` and `_contributing`, but package-level resources miss packages using `README.rst` or `CHANGELOG.md`. Moreover, `_readme` and `_contributing` omit the matched filename, forcing deterministic `browse_uri` / `raw_uri` synthesizers to guess Markdown vs. reStructuredText heuristically (`.. `, `` `_ ``, `::\n`).
- **Requested enhancement**: Support `.md`/`.rst` candidate lists at the package level and record matched filenames alongside content (e.g., `_readme_filename`, `_contributing_filename`, or `{filename, content}` objects).
- **Why it helps agents**: Prevents silent doc omissions and guarantees 100% exact source link synthesis even when Markdown files contain RST-like substrings.

### 4. Standardize `source_repo_resources.<repo>` Package Keys & Require `package_path` *(P1 — High)*
- **Status**: **Shipped in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** — `$defs/repository_resources` enforces `patternProperties` `^[a-zA-Z0-9][a-zA-Z0-9._-]*$` (eliminating `""` keys), and `$defs/source_package_resources` requires `package_path` (`""` for repo root).
- **Observed by**: Independently discovered by both Python (`DEC-PY-007`) and Rust (`DEC-RS-010`) teams.

### 5. Tighter Inner JSON Schema for `distribution_file` *(P1 — High)*
- **Status**: **Shipped in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** — verified directly in `shared/rosdistro_cache_3.schema.json` lines 44–58 & 463–631: `$defs/distribution_file` strictly validates `type`, `version`, `release_platforms`, `tags`, and `repositories` (`$defs/distribution_repository`, `release_repository_spec`, `source_repository_spec`, `doc_repository_spec`, `status`, `status_per_package`), both as a single object and as a non-empty array (`minItems: 1`).
- **Observed by**: Independently discovered by both Python & Rust teams in Milestone 1.

### 6. Launch File Summary / Extracted Arguments *(P1 — High)*
- **Status**: **Shipped in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** — `$defs/source_package_resources` adds optional `launch_summaries` (`$defs/launch_summary`: `format`, `description`, `args`, `nodes`, `includes`), parsed statically by `launch_parser.py`.
- **Observed by**: Baseline design, confirmed by Python & Rust teams.

### 7. Pluginlib XML Exports *(P2 — Medium)*
- **Status**: **Shipped in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** — `$defs/source_package_resources` adds optional `plugin_definitions` (`dict[str, str | null]`), capturing sanitized plugin XML files discovered via `<export>/*[@plugin]` and CMake `pluginlib_export_plugin_description_file()` (now parsed and indexed via `search_plugins` and `get_package.plugin_classes`).
- **Observed by**: Baseline design, confirmed by Python & Rust teams.

### 8. Structured Truncation Metadata Instead of In-Body Sentinel Line *(P2 — Medium)*
- **Status**: **Shipped in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** — optional `_truncation` map (`{<field>: {kept_lines, total_lines}}`) added on `$defs/repository_resources`, `$defs/source_package_resources`, and `$defs/release_package_resources`, allowing complete removal of legacy in-body `"Truncated content at N of M lines"` regex matching in both servers.
- **Observed by**: Rust team (`rust/WISHLIST_NOTES.md`).

### 9. Top-Level `generated_at` / `built_at` Timestamp & Consistent `_last_commit_time` Semantics *(P2 — Medium)*
- **Status**: **Open** — still absent at `b401eeccb388833031ae65a58038a50f0b45d828`. No top-level `generated_at` / `built_at` field exists yet, and GitHub provider `_last_commit_time` still reads repo-wide `pushed_at`.
- **Observed by**: Baseline design, confirmed by Python & Rust teams.
- **Current V3 state**: There is no top-level cache build timestamp (so `list_distros.last_updated` must scan `max(_last_update_time)` across `source_repo_resources`, missing repository removals or failed crawls). Additionally, GitHub's provider populates `_last_commit_time` from repo-wide `pushed_at`, whereas `git` uses `git log -1 --format=%cI HEAD` and `gitlab` uses commit `committed_date`/`created_at`.
- **Requested enhancement**: Add a top-level RFC-3339 UTC `generated_at` / `built_at` timestamp in Format 3 cache metadata, and populate GitHub `_last_commit_time` from the resolved commit on the tracked branch/ref rather than repo-wide `pushed_at`.
- **Why it helps agents**: Provides accurate cache staleness reporting and avoids misleading maintenance-recency signals on multi-branch repositories.

### 10. Companion `rosdep` Resolution Summary (Optional Pruned Section) *(P2 — Medium)*
- **Status**: **Shipped in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** *(caveat: unpruned)* — optional top-level `rosdep_resources` map (`_last_update_time`, `sources`, `provider_state`, `keys.{raw, resolved}`) added via `rosdep_cache.py` (now indexed and queryable offline via `search_system_dependencies`, `get_system_dependency`, and `ros://distro/{distro}/system_dep/{key}`). Future optional pruning to distro-referenced keys remains a nice optimization for large caches if unpruned `rosdep_resources` grows large.
- **Observed by**: Baseline design, confirmed by Rust team.

### 11. Optional Canonical JSON Companion Format (`.json.gz` / `.json.zst`) *(P3 — Nice-to-Have)*
- **Status**: **Shipped (as clean-break replacement) in `rosdistro#209` (`b401eeccb388833031ae65a58038a50f0b45d828`)** — Format 3 replaced `.yaml`/`.yaml.gz` outright with canonical `.json` and `.json.zst` (`enable_ldm=True`, `ZSTD_WINDOW_LOG=27`). Empirically validated in `COMPARISON.md`: 3,000-package dataset grew `+44.3%` in raw uncompressed size (`7.01 → 10.11 MiB`) while *shrinking* `-11.4%` compressed on disk (`339.8 → 301.1 KiB`, `34.5x` compression ratio), and Rust cold startup actually got slightly faster (`0.979s → 0.972s`) despite indexing 5 Tantivy indexes per distro instead of 3.
- **Observed by**: Rust team (`DEC-RS-001`, `DEC-RS-013`).

### 12. Consistent `_truncation` Key Naming Between Package and Repo Maps *(P3 — Polish)*
- **Status**: **Open** — observed during Phase 1A (`DEC-PY-014`) and Phase 1B (`rust/WISHLIST_NOTES.md` #2).
- **Current V3 state**: Package-level `_truncation` maps use bare filenames (`"README.md"`, `"CHANGELOG.rst"`), whereas repo-level `_truncation` maps use leading-underscore metadata keys (`"_readme"`, `"_contributing"`).
- **Impact**: Every consumer must maintain two separate key-lookup conventions when reading truncation metadata across package and repo-root fallback paths.
- **Requested enhancement**: Keep this asymmetry prominently documented in the Format 3 schema description (or harmonize naming in a future Format 4 revision alongside item #3's structured doc objects `{filename, content, truncated, kept_lines, total_lines}`).
