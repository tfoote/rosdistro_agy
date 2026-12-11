# Rust Implementation — Upstream Format 3 Cache Wishlist Notes

All wishlist items discovered during the Rust implementation have been rolled up into the root [`V3_CACHE_WISHLIST.md`](../V3_CACHE_WISHLIST.md).

## Resolved in `rosdistro#221` (Colocated Shape A `.json.gz`)

- **Colocated Shape A JSON + RFC 1952 `.json.gz`**: Eliminates YAML 1.1 parsing on caches and removes external `zstd` dependencies completely (`flate2` handles both `.json.gz` caches and Format V3 prebuilt snapshots).
- **Self-describing distribution metadata & required `generated_at`**: Top-level `distribution_type`, `distribution_status`, `python_version`, and required RFC-3339 UTC `generated_at` keep standalone `--cache-dir` ingestion accurate and deterministic.
- **Canonical package keys, required `package_path`, and typed `distribution` specs**: Enforced upfront by offline Draft 2020-12 `jsonschema` validation.
- **Consistent bare `truncation` keys & explicit repo-root doc filenames**: Dropping leading underscores across `metadata` and `truncation` plus adding `metadata.readme_filename` / `metadata.contributing_filename` simplifies ingestion and URL synthesis.
- **Rich offline payloads**: `msg_definitions`, `srv_definitions`, `action_definitions`, `launch_summaries`, `plugin_definitions`, and `rosdep_resources` are indexed across 5 dedicated Tantivy indexes per distro.

## Remaining Upstream Opportunities

- **Package-level `.md`/`.rst` doc fallback & matched filenames** (root wishlist `#3`): Package-level resources still check only exact `README.md` and `CHANGELOG.rst`.
- **Minor polish**: Branch-ref-scoped GitHub `last_commit_time` (wishlist `#9`) and optional pruning of `rosdep_resources.keys` to distro-referenced keys (wishlist `#10`).
