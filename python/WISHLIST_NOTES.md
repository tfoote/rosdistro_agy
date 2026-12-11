# Python Implementation — Upstream Format 3 Cache Wishlist Notes

All wishlist items discovered during the Python implementation have been rolled up into the root [`V3_CACHE_WISHLIST.md`](../V3_CACHE_WISHLIST.md).

## Resolved in `rosdistro#221` (Colocated Shape A `.json.gz`)

- **Self-describing distribution metadata**: Optional top-level `distribution_type`, `distribution_status`, and `python_version` fields remove reliance on ROS 1 distro allowlist heuristics whenever populated.
- **Canonical package keys & required `package_path`**: Enforced by `$defs/repository_entry` and `$defs/source_package_resources`.
- **Repo-root doc filenames**: `metadata.readme_filename` and `metadata.contributing_filename` allow exact `browse_uri` / `raw_uri` synthesis for repo-root docs without RST heuristics whenever populated.
- **Required top-level `generated_at`**: `list_distros.last_updated` reads `generated_at` directly without scanning repositories.
- **Typed distribution repo schema**: `$defs/distribution_repository` and repo specs are validated directly by Draft 2020-12 before ingestion.
- **Rich offline payloads**: `msg_definitions`, `srv_definitions`, `action_definitions`, `launch_summaries`, `plugin_definitions`, `rosdep_resources`, and bare `truncation` maps are all first-class fields.

## Remaining Upstream Gap

- **Package-level `.md`/`.rst` doc fallback & matched filenames** (root wishlist `#3`): Package-level `source_package_resources` and `release_package_resources` still capture only exact `README.md` and `CHANGELOG.rst` filenames, omitting packages that ship `README.rst` or `CHANGELOG.md`.
