# Rust Implementation Notes on V3 Extended Cache Gaps (`rosdistro#209`)

While implementing the Rust MCP server strictly against `shared/rosdistro_cache_3.schema.json` and `shared/mcp_contract.md` (with zero external network calls at index/query time), we confirmed the high-leverage gaps already listed in root `V3_CACHE_WISHLIST.md` (interface `.msg`/`.srv`/`.action` contents, launch file args, package-level `.rst`/`.md` doc fallback & matched filenames, pluginlib XML exports, pruned `rosdep` mappings, and top-level `built_at` + consistent `_last_commit_time`) and observed several additional schema/interoperability opportunities from a strongly-typed non-Python consumer perspective:

1. **Embed Distribution Metadata Inside `<distro>-extended-cache.yaml(.gz)`**
   - **Observation**: The V3 cache carries `name: <distro>`, but omits `distribution_type` (`ros1` vs `ros2`), `distribution_status` (`active`, `rolling`, `prerelease`, `end-of-life`), and `python_version`.
   - **Impact**: When a server loads a standalone `--cache-dir` offline (without `index-v4.yaml`), it cannot deterministically know `ROS_VERSION` or `ROS_PYTHON_VERSION` for REP-149 `package.xml` condition evaluation or choose ROS 1 (`.../api/<pkg>/html/`) vs ROS 2 (`.../p/<pkg>/`) `docs.ros.org` links without maintaining a hardcoded ROS 1 distro name allowlist.
   - **Suggestion**: Add an optional `distribution_metadata: {type, status, python_version}` object to the V3 cache top-level schema.

2. **Standardize `source_repo_resources.<repo>` Package Entry Keys**
   - **Observation**: Package map keys inside `source_repo_resources.<repo>` can be the canonical package name, a relative directory path, or even `""` (empty string for root-level single-package repos), whereas `release_resources` and `status_per_package` are keyed strictly by canonical `<name>` from `package.xml`.
   - **Impact**: Consumers must parse `package.xml` first before merging `release_resources` and `status_per_package`, complicating streaming/typed deserialization.
   - **Suggestion**: Guarantee that non-`_` keys under `source_repo_resources.<repo>` are always canonical package names, with `package_path` always storing the relative path (`""` for root).

3. **Structured Truncation Metadata Instead of Sentinel Footer Line**
   - **Observation**: Cached `README.md`, `CHANGELOG.rst`, `_readme`, and `_contributing` embed a literal final line (`Truncated content at N of M lines`) inside the document body.
   - **Impact**: Consumers must regex-match the final line to set `truncated: true`, and LLM agents reading raw Markdown/RST receive a non-source sentinel line appended to documentation.
   - **Suggestion**: Store truncation status out-of-band (e.g., `_truncation: {readme: {kept_lines: 100, total_lines: 185}}`) or use a structured doc object `{content, filename, truncated, total_lines}`.

4. **Schema Validation for `distribution_file` Internals**
   - **Observation**: `rosdistro_cache_3.schema.json` currently validates `distribution_file` only as `"type": ["object", "array"]`, leaving `repositories.<repo>.{source,doc,release,status,status_per_package}` and `release_platforms` unvalidated at the JSON Schema layer.
   - **Impact**: Malformed `repositories` entries slip past `--validate-only` and only surface during downstream ingestion.
   - **Suggestion**: Add a `$defs/distribution_file` schema definition covering `repositories` and `release_platforms`.

5. **Optional Canonical JSON Companion Format (`.json.gz` / `.json.zst`)**
   - **Observation**: V3 caches heavily use YAML 1.1 anchors/aliases (`&idNNN`/`*idNNN`) for deduplication across `release_resources` and `source_repo_resources`. Non-Python YAML parsers require elevated alias-replay limits and careful YAML 1.1 vs 1.2 scalar-typing settings (`yes`/`no`/`on`/`off`, leading-zero numeric git refs/tags), and YAML parsing dominates cold startup CPU time compared to JSON.
   - **Suggestion**: Offer an optional `.json.gz` or `.json.zst` output alongside `.yaml.gz` (compressed with zstd/gzip, repeated strings already deduplicate tightly in the compression window with zero alias-bomb complexity).
