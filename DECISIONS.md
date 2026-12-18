# Master Decision Log

This document records the baseline architectural decisions from the initial `/grill-me` design walkthrough, shared contract & harness decisions (`DEC-M0-*`), autonomous implementation decisions rolled up from both the Python (`python/DECISIONS.md`) and Rust (`rust/DECISIONS.md`) implementations across Format 3 colocated Shape A (`.json.gz`, 13 tools / 7 resources / 3 prompts, stateless pagination), and key cross-implementation divergences for review.

---

## Shared Baseline Decisions (from `/grill-me`)

### DEC-BASE-001: Deployment & Access Model
- **Choice**: Public remote web service (unauthenticated, read-only) that is also Docker/self-hostable against custom `rosdistro` indexes and local cache directories.
- **Alternatives Considered**: Remote-only hosted service; authenticated per-team private service; local-first CLI only.
- **Rationale**: Mirrors `index.ros.org`'s public read-only utility while supporting private/offline custom `rosdistro` setups.
- **Impact / Reversibility**: Architectural; reflected in dual transport (`http` + `stdio`) and configurable `--index-url` / `--cache-dir`.

### DEC-BASE-002: Transport & Session Model
- **Choice**: Stateless Streamable HTTP (`/mcp`, primary) plus optional `--transport stdio` CLI mode for local/offline agents.
- **Alternatives Considered**: Stateless HTTP only; stateful Streamable HTTP with server-initiated SSE session state.
- **Rationale**: Stateless Streamable HTTP scales horizontally behind a reverse proxy without sticky sessions, while `stdio` lets local agents spawn the server directly offline.
- **Impact / Reversibility**: Core transport contract in `shared/mcp_contract.md`.

### DEC-BASE-003: Data Ingestion & Zero-Downtime Refresh
- **Choice**: Single service supporting both remote `index-v4.yaml` URLs (HTTP `ETag` / `Last-Modified` conditional polling) and local V3 cache directories (mtime + SHA-256), swapping snapshots atomically with zero downtime, plus optional `--prebuild` / `--prebuilt-path` for fast container startup.
- **Alternatives Considered**: Decoupled offline indexer + thin web server only; local directory only; remote HTTP polling only.
- **Rationale**: Handles both centralized web hosting and local/CI usage in one binary/package while guaranteeing zero downtime during updates.
- **Impact / Reversibility**: Core ingestion lifecycle; `--refresh-interval 0` disables polling.

### DEC-BASE-004: 100% Offline Self-Containment to V3 Cache
- **Choice**: Strictly self-contained to the Format 3 extended cache at index and query time (no `rosdep` YAML cloning, no Debian/PyPI fetches, no live GitHub/StackExchange calls). Deterministically synthesize `browse_uri`, `ref`-pinned `raw_uri`, and `docs.ros.org` links from cached metadata; log valuable missing data in `V3_CACHE_WISHLIST.md` for upstream `rosdistro#209` / `#221`.
- **Alternatives Considered**: V3 cache + `rosdep` YAML; V3 cache + on-demand raw file proxy; full `index.ros.org` external API parity.
- **Rationale**: Enables true air-gapped / offline agent execution with zero external rate-limit exposure, while turning gaps into concrete upstream improvements for `rosdistro#209`.
- **Impact / Reversibility**: Core domain rule; external enrichments can be added as optional layers later if needed.

### DEC-BASE-005: Strict Draft 2020-12 Schema Contract Validation
- **Choice**: Strictly validate every ingested cache against `shared/rosdistro_cache_3.schema.json` (JSON Schema Draft 2020-12). Fail fast on `--validate-only`, `--prebuild`, and initial startup; reject invalid caches on live background refresh while keeping the last known-good snapshot live and surfacing errors on `GET /readyz`.
- **Alternatives Considered**: Graceful V2 fallback; lenient/best-effort V3 parsing ignoring schema violations.
- **Rationale**: Ensures the MCP server doubles as a strict contract validator for evolving `rosdistro#209` caches while protecting live availability during upstream errors.
- **Impact / Reversibility**: Enforced in ingestion pipeline and conformance tests.

### DEC-BASE-006: Configurable Distribution Scope
- **Choice**: Configurable via `--distros`, defaulting to active/rolling/prerelease ROS 2 distributions (`distribution_type == "ros2"` and `distribution_status` in `{"active", "rolling", "prerelease"}`) when loading from `index-v4.yaml`, or all `*-extended-cache.json(.gz)` files present in `--cache-dir` when no index is used. `--distros all` or explicit CSV overrides allow indexing EOL or ROS 1 distros.
- **Alternatives Considered**: Always index all ~15+ historical distros; strictly drop EOL/ROS 1 support entirely.
- **Rationale**: Keeps RAM lean and agent search focused on supported ROS 2 distros by default without locking out historical queries.
- **Impact / Reversibility**: Runtime CLI flag.

### DEC-BASE-007: Rich BM25 Full-Text + ROS-Aware Ranking (No ML Weights in v1/v2)
- **Choice**: Multi-field BM25 full-text search with `snake_case`/`kebab-case`/`CamelCase`/`::` identifier tokenization and ROS-aware quality ranking (`released`, `dependants_count`, `stars`, `last_commit_time`, `core_tier`, deprecation penalty), plus structured filter, dependency graph, interface, pluginlib, and system-dependency tools. No ML embedding weights, behind a clean search abstraction for optional future hybrid RRF.
- **Alternatives Considered**: Hybrid BM25 + local ONNX embeddings upfront; simple substring filtering only.
- **Rationale**: Delivers fast, offline, reproducible agent discovery with low footprint while staying extensible.
- **Impact / Reversibility**: Search scoring module can be tuned or extended independently.

### DEC-BASE-008: MCP Surface & Minimal Ops Endpoints
- **Choice**: Expose progressive-disclosure MCP Tools (originally 9; expanded to 13 in `DEC-M0-006`), MCP Resources (originally 5; expanded to 7), and MCP Prompts (originally 2; expanded to 3), plus minimal HTTP ops routes (`GET /healthz`, `GET /readyz`). Do not expose a parallel REST API.
- **Alternatives Considered**: MCP Tools only; MCP + parallel `/api/v1/...` REST JSON API.
- **Rationale**: Tools work universally across all MCP clients while Resources/Prompts enrich capable clients without maintaining a duplicate REST surface.
- **Impact / Reversibility**: Pinned in `shared/mcp_contract.md`.

### DEC-BASE-009: Hosting & Parallel Dual-Implementation Evaluation
- **Choice**: Target long-running containers (VM / Kubernetes / Cloud Run behind a reverse proxy for TLS & rate limiting) and easy local CLI execution. Implement **both** Python (`python/`) and Rust (`rust/`) in parallel against the shared contract and compare them empirically in `COMPARISON.md`.
- **Alternatives Considered**: Implementing only Python or only Rust upfront.
- **Rationale**: Allows objective side-by-side comparison of ROS spec fidelity, build ergonomics, search quality, RSS memory, startup latency, and query tail latency.
- **Impact / Reversibility**: Repo structure with disjoint `shared/`, `python/`, and `rust/` directories.

---

## Milestone 0 & Phase 0 Contract / Harness Decisions

### DEC-M0-001: Cache Directory Deduplication & Validate-Only File Handling
- **Choice**: In `--cache-dir` discovery mode, deduplicate `<distro>-extended-cache.json` and `<distro>-extended-cache.json.gz` per distro name, preferring uncompressed `.json` if both exist (matching `rosdistro._find_local_cache_file`). In `--validate-only` mode, also accept optional positional file paths (or scan `--cache-dir`).
- **Alternatives Considered**: Failing on duplicate uncompressed + compressed pairs for the same distro; rejecting positional file arguments.
- **Rationale**: `rosdistro_build_cache --extended` writes uncompressed and compressed caches side-by-side in the same output directory, so both implementations must handle co-located pairs cleanly without duplicate distro errors.
- **Impact / Reversibility**: Specified in `shared/mcp_contract.md`.

### DEC-M0-002: Condition Context & Dependency Partitioning Without External `rosdep` Fetches
- **Choice**: Evaluate REP-149 `package.xml` format 3 `condition="..."` attributes using `ROS_DISTRO=<distro>`, `ROS_VERSION=("1" if distribution_type=="ros1" else "2")`, and `ROS_PYTHON_VERSION=str(python_version or 3)`. Partition dependencies into `ros` (present as a package name in that distro) vs. `system` (absent from that distro).
- **Alternatives Considered**: Ignoring `condition` attributes; fetching live `rosdep` YAML externally to distinguish unknown ROS packages from system deps.
- **Rationale**: Matches `rosdistro.get_package_condition_context()` and stays 100% self-contained to the Format 3 cache + `index-v4.yaml` metadata (now augmented with cached `rosdep_resources` inside Format 3 caches).
- **Impact / Reversibility**: Recorded in `shared/mcp_contract.md` and `shared/fixtures/golden_expected.json`.

### DEC-M0-003: Tool Error Semantics & JSON Payload Consistency
- **Choice**: All MCP tools return serialized JSON text on success and an MCP tool error (`isError: true`) when a requested `distro`, `package`, `repo`, interface `path`, rosdep `key`, or enum/range/pagination argument (`direction`, `depth`, `kind`, `limit`, `offset`, `dependants_limit`, `dependants_offset`) is invalid or missing (except `compare_package_distros`, which only errors if the package does not exist in *any* loaded distro).
- **Alternatives Considered**: Returning `{"error": ...}` with `isError: false`; throwing JSON-RPC protocol errors `-32602` for unknown entity names.
- **Rationale**: Returning MCP `CallToolResult` with `isError: true` is standard across both Python `MCPServer` and Rust `rmcp`, enabling LLM agents to self-correct on typos cleanly.
- **Impact / Reversibility**: Verified by `shared/conformance/run_conformance.py`.

### DEC-M0-004: Mock HTTP Server State Restoration Between Reload Conformance Subtests (`4A` → `4B`)
- **Choice**: Restore the valid `rolling` cache on `MockDistroHttpServer` (with `etag="v1-restored"` and the original valid fixture bytes) immediately after reload subtest `4A` tears down its server and before subtest `4B` starts a fresh server with `--distros all`.
- **Alternatives Considered**: Spinning up a second independent `MockDistroHttpServer` instance for `4B`; ignoring corrupt caches on startup in `4B` (unacceptable — violates `DEC-BASE-005`).
- **Rationale**: Subtest `4A` intentionally overwrites the `rolling` cache on the shared mock HTTP server with an invalid fixture to verify that a running server rejects corrupt hot reloads while keeping its last known-good snapshot live. Without restoring the valid fixture before `4B`, any compliant server starting fresh in `4B` correctly failed fast on the leftover corrupt payload.
- **Impact / Reversibility**: Fixed in `shared/conformance/run_conformance.py` (`suite_index_and_hot_reload`).

### DEC-M0-005: Stateless Offset Pagination Across List-Returning MCP Tools
- **Choice**: Add `offset: int = 0` (`>= 0`), `has_more: bool`, `next_offset: int | null`, and echoed `offset`/`limit` fields to `search_packages`, `search_repos`, `search_interfaces` (also defaulting `query: str = ""` to allow enumerating all interfaces), `search_plugins`, `search_system_dependencies`, `get_system_dependency` (`dependants_limit`/`dependants_offset`), and `get_package_dependencies` (`limit: int = 100` in `1..=500`, `offset: int = 0`, plus `forward.total_ros`/`has_more`/`next_offset` and `reverse.total_dependants`/`has_more`/`next_offset`). Enforce deterministic tie-breaking and score/fetch full candidate sets before slicing so pages never duplicate or drop items.
- **Alternatives Considered**: Raising `limit` cap arbitrarily (risks blowing up LLM agent context windows on 2,000+ package distros or `std_msgs` dependants); stateful opaque server-side cursor tokens (breaks stateless Streamable HTTP horizontal scaling).
- **Rationale**: Offset pagination with explicit `total_matches`/`has_more`/`next_offset` stays 100% stateless across HTTP replicas, preserves compact per-call context budgets, cuts tail latency on high-fan-out dependency graphs, and lets agents enumerate every entity cleanly across calls.
- **Impact / Reversibility**: Verified end-to-end across both Python and Rust in `shared/conformance/run_conformance.py`.

### DEC-M0-006: Clean-Break Switch to Format 3 JSON + Zstd (`window_log=27`) and Expanded 13-Tool / 7-Resource / 3-Prompt Contract
- **Choice**: Adopt the hardened `ros-infrastructure/rosdistro` `extended_cache_refactor` Format 3 schema (`b401eeccb388833031ae65a58038a50f0b45d828`) cleanly with JSON + Zstd (`enable_ldm=True`, `window_log=27`) and drop all Format 3 YAML backward compatibility (`*-extended-cache.yaml(.gz)`), legacy in-body `"Truncated content at N of M lines"` regex parsing, and legacy `""` package-key / missing-`package_path` shims. Keep `index-v4.yaml` as YAML (derived rules map `*-cache.yaml.gz` -> `*-extended-cache.json.zst` and `*-cache.yaml` -> `*-extended-cache.json`). Expand the canonical MCP contract (`shared/mcp_contract.md`) from 9 tools / 5 resources / 2 prompts to **13 tools** (adding `get_interface_details`, `search_plugins`, `search_system_dependencies`, `get_system_dependency`, and upgrading existing tools with `msg_definitions`/`srv_definitions`/`action_definitions`, `launch_summaries`, `plugin_definitions`, structured `_truncation`, canonical `source_package_resources`, and self-describing `distribution_type`/`distribution_status`/`python_version`), **7 resources** (adding `interface` and `system_dep` templates), and **3 prompts** (adding `compose_ros_application` and updating `find_existing_ros_packages`), plus updated BM25 indexing and conformance/benchmark suites (`shared/fixtures/`, `shared/conformance/`).
- **Alternatives Considered**: Maintaining dual Format 3 YAML + JSON parsers, `"Truncated content at N of M lines"` fallback regexes, and `""` package-key normalization shims alongside the refactored schema.
- **Rationale**: Format 3 has not shipped to production yet (`rosdistro#209`), so a clean break removes parser divergence, zstd frame-size bugs (`window_log=27` / 128 MiB window), YAML float/int rosdep key coercion issues, and duplicate validation branches.
- **Impact / Reversibility**: Fully implemented in both `python/` and `rust/`; both pass 5/5 black-box v2 conformance suites. *(Wire format & colocated layout superseded by `DEC-M0-007`.)*

### DEC-M0-007: Sync to `rosdistro#221` Colocated Shape A Schema & RFC 1952 `.json.gz`
- **Choice**: Adopt `ros-infrastructure/rosdistro#221` (`03cc2b7f8b58de236d3bf74ef4a0c5ae934aeb2c`, landing into `extended_cache_refactor`) cleanly across `shared/`, `python/`, and `rust/`:
  - Switch Format 3 wire format from `.json.zst` to `.json.gz` (standard RFC 1952 gzip, using Python stdlib `gzip` and Rust `flate2::read::MultiGzDecoder`), dropping the Python `zstandard` dependency and updating `_derive_extended_cache_url` (`*-cache.yaml.gz` -> `*-extended-cache.json.gz`, `*.yaml.gz` -> `*-extended.json.gz`). Reject `.json.zst` and `.yaml(.gz)` explicitly.
  - Adopt the repository-centric colocated Shape A schema (`repositories.<repo>.{distribution, metadata, packages, source_failure}`, `packages.<pkg>.{release, source}`, top-level `release_platforms` / `tags`, required RFC-3339 UTC `generated_at`, bare `truncation` keys without leading underscores, `rosdep_resources.last_update_time`).
  - Use top-level `generated_at` for `list_distros.last_updated`, prefer `metadata.readme_filename` / `metadata.contributing_filename` over RST heuristics in doc URL synthesis, handle cross-repo moved/split packages deterministically (source repo owns canonical package record while merging cross-repo release fallback data), and detect HTTP gzip by magic bytes (`\x1f\x8b`) to support CDNs that transparently set `Content-Encoding: gzip`.
- **Alternatives Considered**: Keeping dual `.json.zst` + `.json.gz` or split + colocated Format 3 ingestion paths.
- **Rationale**: Format 3 is still pre-production (`rosdistro#209`/`#221`), so a clean break keeps both implementations lean, eliminates the `zstandard` Python dependency, and improves DEFLATE compression while simplifying repo-centric ingestion.
- **Impact / Reversibility**: Updated verbatim schema, fixtures, conformance suite, Python, and Rust implementations.

### DEC-M0-008: Remove Remaining Legacy Format 3 Shims, Direct Shape A Fixtures & Rust Prebuilt Format V3 (`postcard`+`gzip`)
- **Choice**: Remove remaining pre-`#221` schema fallbacks and `zstd` remnants cleanly across `shared/`, `python/`, and `rust/`:
  - Drop legacy underscore-prefixed repo ignore keys (`_ignored`, `_rosindex_ignore`), honoring only `ignored` and `rosindex_ignore`.
  - Read `list_distros.last_updated` strictly from required top-level `generated_at` (failing fast if missing/empty instead of scanning repository `last_update_time` or falling back to `loaded_at`).
  - Read interface path lists (`launch_files`, `msg_files`, `srv_files`, `action_files`) strictly from `source` package resources rather than falling back to `release` package resources.
  - Refactor `shared/fixtures/generate_fixtures.py` to construct colocated Shape A directly (removing the old split-schema dicts and `_colocate_repositories` converter).
  - Switch Rust `--prebuild` snapshot compression from `zstd` (`snapshot.postcard.zst`, `PREBUILT_FORMAT_VERSION = 2`) to `flate2` `zlib-rs` gzip (`snapshot.postcard.gz`, `PREBUILT_FORMAT_VERSION = 3`), removing `zstd` / `zstd-safe` / `zstd-sys` completely from `rust/Cargo.toml` and `rust/Cargo.lock`.
- **Alternatives Considered**: Keeping pre-`#221` fallbacks for hypothetical non-conformant caches; retaining the `zstd` C dependency solely for Rust prebuilt snapshots.
- **Rationale**: Format 3 has not shipped to production yet, so eliminating dead pre-`#221` shims keeps both servers strictly faithful to `rosdistro_cache_3.schema.json`, simplifies fixture maintenance, and drops C `zstd-sys` compilation from Rust builds.
- **Impact / Reversibility**: Applied across `shared/mcp_contract.md`, `shared/fixtures/generate_fixtures.py`, `python/`, and `rust/`.

### DEC-M0-009: Sync to `extended_cache_refactor` @ `72162247` (`rosdistro#222` Native `anyOf`, `rosdistro#223` `release_failures`, `rosdistro#224` DEB822 `Release` Note)
- **Choice**: Sync verbatim `rosdistro_cache_3.schema.json` from `ros-infrastructure/rosdistro` `extended_cache_refactor` @ `72162247` across `shared/`, `python/`, and `rust/`, and update both servers and the canonical contract (`shared/mcp_contract.md`):
  - **Native `anyOf` nullable objects (`rosdistro#222` / `1b155c0b`)**: All 8 nullable object properties now use `"anyOf": [{"$ref": ...}, {"type": "null"}]` upstream. Remove Python's now-obsolete compile-time `_optimize_disjoint_nullable_oneof` schema rewriter and compile `Draft202012Validator(self.schema)` directly while keeping nullable leaf-error unwrapping.
  - **Per-package `release_failures` (`rosdistro#223` / `d32ec286`)**: Ingest optional `repositories.<repo>.release_failures` (`$defs/failed_release_entry`: `{url, version, tag, failed_at, permanent, error}` normalized with `null` for omitted optional keys, sorted by package name). Expose `release_failure_count` on `list_distros` and `search_repos`, `release_failures` on `get_repo`, and `release_failure` on `get_package` (preferring owner repo, else cross-repo fallback for moved/split packages). Synthesize VCS checkout fields for `release_failures`-only repositories when `distribution` and `source_failure` are absent.
  - **Prebuilt schema/format version bumps**: Bump Python `INDEX_SCHEMA_VERSION` (`"2"` -> `"3"`) and `PREBUILT_FORMAT_VERSION` (`2` -> `3`), and Rust `PREBUILT_FORMAT_VERSION` (`3` -> `4`), cleanly invalidating older prebuilt artifacts alongside the new `schema_sha256`.
  - **DEB822 `Release` publishing manifest (`rosdistro#224` / `e34d9ab0`)**: Local `--cache-dir` discovery already ignores sibling `Release` files (scanning strictly `*-extended-cache.json(.gz)`), and remote HTTP polling continues using standard per-URL `If-None-Match` (`ETag`) / `If-Modified-Since` (`Last-Modified`) conditional requests so all hosting backends (GitHub Pages, `raw.githubusercontent.com`, `ros.org`, local HTTP servers) work uniformly without speculative extra `404` probes.
- **Alternatives Considered**: Ignoring `release_failures` during ingestion after syncing the schema; retaining Python's compile-time `oneOf`->`anyOf` rewriter; adding speculative HTTP `Release` manifest fetches ahead of `index-v4.yaml` polling.
- **Rationale**: Strict `additionalProperties: false` on `$defs/repository_entry` makes syncing `release_failures` mandatory for validating upstream caches, and surfacing normalized `release_failures` / `release_failure` lets agents diagnose broken release tags or invalid release `package.xml` files offline alongside `source_failure`.
- **Impact / Reversibility**: Applied symmetrically across `shared/`, `python/`, and `rust/` with 100% golden and black-box conformance parity.

### DEC-M0-010: Adopt Simplified Static Format 3 Schema (`extended_cache_refactor` @ `4d5bf7c3`)
- **Choice**: Sync verbatim the simplified 277-line static `src/rosdistro/rosdistro_cache_3.schema.json` from `ros-infrastructure/rosdistro` `extended_cache_refactor` @ `4d5bf7c3` across `shared/`, `python/`, and `rust/`:
  - **Refactored core `$defs` (`156f08eb`, `dabe59b1`, `92612eb6`)**: Adopt reusable primitive defs (`nullable_string`, `nullable_int`, `nullable_bool`, `nullable_string_list`, `repo_status`), `vcs_repository_base` composed via `allOf` in `doc_repository_spec` / `release_repository_spec` / `source_repository_spec`, consolidated `resource_option` (replacing `metadata_option`), and scanner-owned keys delegated to `source_package_resources.additionalProperties` (`string | array | object | null`) and `repository_metadata.additionalProperties: true`.
  - **New `config.permanent_failure_retry_delta` (`305e7641`)**: Support the new `nullable_int` config option (default `604800` in shared fixtures) and cover it with positive and negative validation tests.
  - **Optional release-resource failure coexistence (`4b0219fd`)**: Explicitly test and guarantee that a release-only package with both cached `packages.<pkg>.release["package.xml"]` and `repositories.<repo>.release_failures.<pkg>` is indexed normally with `release_failure` attached.
  - **Defensive scanner-field parsing**: Harden Python ingestion and launch-summary search tokenization (`ingestion.py`, `storage.py`) to match Rust's runtime type guards (`ingest.rs`, `tantivy_backend.rs`) so custom third-party scanner keys or unexpected JSON shapes on scanner-owned keys never cause unhandled exceptions.
  - **Zero prebuilt format bump required**: Neither Rust `CatalogSnapshot` (`PREBUILT_FORMAT_VERSION = 4`) nor Python SQLite DDL (`INDEX_SCHEMA_VERSION = "3"`, `PREBUILT_FORMAT_VERSION = 3`) changes structurally; the new `schema_sha256` (`2c4cf5bc...`) automatically invalidates stale `--data-dir` prebuilt caches.
- **Alternatives Considered**: Generating and bundling a dynamically composed `ResourceRegistry.build_json_schema()` artifact instead of the canonical static schema file.
- **Rationale**: Tracking `src/rosdistro/rosdistro_cache_3.schema.json` verbatim preserves a 1:1 upstream file sync, allows third-party pluggable scanners without breaking `--validate-only`, and pairs cleanly with defensive runtime type checks in both servers.
- **Impact / Reversibility**: Applied across `shared/`, `python/`, and `rust/`; reversible if a stricter composed schema is ever desired via `--schema-path`.

---

## Python Team Decisions (Rolled Up from `python/DECISIONS.md`)

### DEC-PY-001: Official `mcp` SDK 2.x (`MCPServer`) Instead of Legacy `FastMCP` (`mcp<2`)
- **Choice**: Build on `mcp==2.3.0`'s `MCPServer` (`from mcp.server.mcpserver import MCPServer`), registering all tools (9 in v1; 13 in v2) with `structured_output=False` returning compact JSON `TextContent`, raising `ToolError` for MCP `isError=True`, raising `ResourceNotFoundError` for missing resources/docs, mounting `/healthz` and `/readyz` via `mcp.custom_route(...)`, and serving stateless Streamable HTTP via `mcp.streamable_http_app(streamable_http_path="/mcp", json_response=True, stateless_http=True)`.
- **Alternatives Considered**: Pinning `mcp<2` to use legacy `FastMCP`; manually wiring `mcp.server.lowlevel.Server` handlers and JSON Schemas by hand.
- **Rationale**: `mcp 2.3.0` is the current PyPI SDK (and matches the conformance harness client). `MCPServer` gives native stateless Streamable HTTP, `stdio`, Pydantic argument schema generation, and clean `ToolError -> CallToolResult(is_error=True)` wire serialization without pinning deprecated v1 APIs.
- **Impact / Reversibility**: Contained in `python/src/rosdistro_mcp/server.py`; cleanly maintainable across `mcp` 2.x releases.

### DEC-PY-002: Single Self-Contained SQLite + FTS5 Snapshot File with File-or-Directory `--prebuilt-path`
- **Choice**: Compile ingested distributions into a single self-contained SQLite + FTS5 database (`index.<gen>.db` at runtime, or `--prebuilt-path` during `--prebuild`). Separate large documentation blobs (`readme`, `changelog`, `contributing`) into a dedicated `package_docs` table so `search_packages` and `get_package` never touch large doc pages. Build atomically via temp file (`PRAGMA synchronous = OFF`, `PRAGMA journal_mode = MEMORY`), finalize with `PRAGMA optimize` and `PRAGMA journal_mode = DELETE`, rename via `os.replace`, and serve read-only using `file:...?mode=ro&immutable=1` with `threading.local()` connections and 64 MiB `mmap_size`. For `--prebuilt-path`: if the target already exists as a directory, write/read `<dir>/index.db`; otherwise write/read a single SQLite file directly at `<target>`.
- **Alternatives Considered**: Always writing a directory containing `index.db` + sidecar JSON; leaving SQLite in WAL mode during read-only serving; keeping an all-in-memory Python dict + custom BM25 index.
- **Rationale**: `mode=ro&immutable=1` eliminates `-wal`/`-shm` sidecar files and lock contention across concurrent requests, minimizes Python heap RSS by letting the OS page cache back the read-only DB, delivers fast `--prebuilt-path` startup, and handles both file paths (e.g. `index.db` or conformance `index_artifact`) and directory paths transparently.
- **Impact / Reversibility**: Isolated inside `python/src/rosdistro_mcp/storage.py` behind the `SearchBackend` protocol (extended to schema v2 in `DEC-PY-012`).

### DEC-PY-003: Pre-Tokenized Identifier Columns + Safe Quoted AND-First / OR-Fallback FTS5 Queries
- **Choice**: Pre-tokenize all indexed text into space-separated normalized tokens that split `snake_case`, `kebab-case`, `/`, `.`, `::`, `CamelCase`, and letter/digit boundaries while retaining whole lowercase tokens and alphabetic prefixes before trailing digits (`PointCloud2` → `pointcloud2 pointcloud point cloud 2`). Index into FTS5 virtual tables (`packages_fts`, `repos_fts`, `interfaces_fts`, plus `plugins_fts` and `rosdeps_fts` in v2) using `tokenize='porter unicode61'`. At query time, sanitize arbitrary user strings into double-quoted FTS5 terms grouped per query word (with prefix `*` on tokens >= 4 chars), run an AND-across-groups query first, and automatically fall back to OR if AND returns zero rows.
- **Alternatives Considered**: Forwarding raw query text to FTS5 `MATCH`; always running pure OR queries; compiling a custom C FTS5 tokenizer extension.
- **Rationale**: Completely prevents FTS5 syntax errors on arbitrary LLM queries (`c++`, `-flag`, `std_msgs/Header`, quotes, colons), maximizes precision on multi-term identifier queries (`PointCloud2 LaserScan`, `lidar slam`, `behavior tree navigation`) while preserving recall on broad queries via OR fallback, and requires zero custom C extensions.
- **Impact / Reversibility**: Isolated in `python/src/rosdistro_mcp/tokenizer.py` and `python/src/rosdistro_mcp/storage.py`.

### DEC-PY-004: Pluggable `SearchScorer` Protocol with Deterministic Snapshot-Relative Recency Decay
- **Choice**: Define `SearchScorer` and `SearchBackend` protocols (`python/src/rosdistro_mcp/scoring.py`) so future local-embedding / hybrid-RRF scorers can plug in without altering MCP tools or storage schemas. `RosQualityScorer` combines weighted FTS5 `bm25(...)` with exact-name, name-token-overlap, and tag boosts, multiplied by ROS quality signals (`released`, `log1p(dependants_count)`, `log1p(stars)`, `core_tier`, and commit recency `1 / (1 + days_old / 180)`), applying a `0.35x` multiplier for `is_deprecated == True`. Anchor recency calculation to the snapshot's deterministic `reference_time` (`max(last_commit_time)` across repos, or `built_at`) rather than wall-clock time.
- **Alternatives Considered**: Anchoring recency to `datetime.now(UTC)`; pure BM25 without ROS quality signals; shipping ONNX embedding weights upfront.
- **Rationale**: Snapshot-relative `reference_time` ensures deterministic, reproducible search rankings on offline fixtures and archived caches (even those dated in the past or future), while strongly favoring active, released, well-adopted ROS packages over deprecated or noisy packages.
- **Impact / Reversibility**: Tuning weights or swapping scorers requires editing only `python/src/rosdistro_mcp/scoring.py`.

### DEC-PY-005: Transactional Staged Refresh State & Graceful Snapshot Rotation
- **Choice**: During `CacheSourceLoader.load_all()`, fetch `index-v4.yaml` and every selected distro cache (always polling distro cache URLs with `If-None-Match`/`If-Modified-Since` even if `index-v4.yaml` returns `304 Not Modified`), staging updated ETags, `Last-Modified`, mtime, SHA-256, and ingested `DistroData` in temporary dicts. Commit staged state ONLY after every selected distro passes strict Draft 2020-12 schema validation. On valid change, compile `index.<gen>.db` inside `asyncio.to_thread(...)`, atomically swap the active `SQLiteQueryStore` reference under an `RLock`, and retain one retired generation briefly before closing older DB handles and unlinking superseded temp files.
- **Alternatives Considered**: Mutating cached ETags per-distro before all distros validate; mutating a single SQLite file in place; polling on the asyncio event loop.
- **Rationale**: Ensures a corrupt cache's ETag is never committed (so upstream recovery succeeds automatically on the next poll), avoids blocking ASGI request handling during reloads, and protects in-flight queries from encountering closed SQLite connections during swaps.
- **Impact / Reversibility**: Contained in `python/src/rosdistro_mcp/loader.py` and `python/src/rosdistro_mcp/state.py`.

### DEC-PY-006: Standalone `--cache-dir` Distro Type Inference Without Reading `index-v4.yaml`
- **Choice**: Honor contract §1.2 strictly by ignoring `index-v4.yaml` during `--cache-dir` discovery. When `distribution_type` and `python_version` are not supplied by the cache JSON or an index, infer `distribution_type = "ros1"` if the distro name is in the closed historical ROS 1 set (`boxturtle` .. `noetic`), else `"ros2"`, infer `python_version = 2` for pre-Noetic ROS 1 distros (else `3`), and set `distribution_status = "rolling"` for `rolling` (else `None`).
- **Alternatives Considered**: Opportunistically reading a sibling `index-v4.yaml` inside `--cache-dir`; assuming all `--cache-dir` caches are ROS 2.
- **Rationale**: Preserves exact REP-149 `ROS_VERSION`/`ROS_PYTHON_VERSION` condition evaluation and ROS 1 `/api/<pkg>/html/` vs. ROS 2 `/p/<pkg>/` `docs_uri` synthesis even if a Format 3 cache omits the optional top-level metadata fields.
- **Impact / Reversibility**: Fallback in `python/src/rosdistro_mcp/config.py`; superseded whenever Format 3 caches include self-describing metadata (`DEC-PY-014`).

### DEC-PY-007: Colocated Shape A Repository Ingestion, Cross-Repo Moved-Package Merging & Failed-Only Repos
- **Choice**: Ingest `repositories.<repo>.{distribution, metadata, packages, source_failure, release_failures}` directly per `rosdistro#221`/`#223` (`DEC-M0-007`, `DEC-M0-009`), merging cross-repo moved/split packages deterministically (source repo owns canonical package record while merging release fallback `package.xml`/`README.md`/`CHANGELOG.rst` and propagating cross-repo `release_failure`), normalizing `source_failure` and `release_failures` optional fields to `null`, and synthesizing `RepoRecord` entries for repositories that carry only `source_failure` or `release_failures`. *(Supersedes v1/v2 `distribution_file` array merging and `failed_source_repos` handling.)*
- **Alternatives Considered**: Keeping split-layout compatibility alongside colocated Shape A.
- **Rationale**: Matches `rosdistro_cache_3.schema.json` directly with zero split-schema compatibility shims.
- **Impact / Reversibility**: Contained in `python/src/rosdistro_mcp/ingestion.py`.

### DEC-PY-008: Strict `stderr`-Only Logging Re-Applied Post-`MCPServer` Init & Uvicorn Access Log Disabled
- **Choice**: Re-apply `logging.basicConfig(..., stream=sys.stderr, force=True)` immediately after `MCPServer(...)` initialization (since `MCPServer.__init__` invokes `mcp`'s internal `configure_logging`), and run Uvicorn with `access_log=False` and `log_level="warning"`.
- **Alternatives Considered**: Relying on `mcp`'s default logging setup; keeping per-request Uvicorn access logs enabled.
- **Rationale**: Guarantees zero accidental `stdout` writes in `--transport stdio` mode regardless of environment packages, and removes per-request stderr formatting overhead on HTTP workloads.
- **Impact / Reversibility**: Trivial configuration in `python/src/rosdistro_mcp/server.py` and `python/src/rosdistro_mcp/cli.py`.

### DEC-PY-009: Per-Package `package.xml` Resilience Inside Strictly Schema-Validated Caches
- **Choice**: Fail fast on any Draft 2020-12 JSON Schema, gzip, or JSON parse error, while logging a warning to `stderr` and skipping an individual package if its embedded `package.xml` string raises `catkin_pkg.package.InvalidPackage`.
- **Alternatives Considered**: Aborting ingestion of an entire distribution if a single upstream package has a malformed `package.xml` (e.g. non-compliant email string).
- **Rationale**: Preserves strict Format 3 cache contract enforcement while matching `rosdistro`/`rosindex` resilience to occasional upstream `package.xml` metadata typos in live distributions.
- **Impact / Reversibility**: Isolated `try/except InvalidPackage` guard in `python/src/rosdistro_mcp/ingestion.py`.

### DEC-PY-010: Full-Set Scoring Prior to Stateless Offset Slicing & Lazy Page Materialization
- **Choice**: Score and deterministically sort all matching candidates for a distro (`search_packages`, `search_repos`, `search_interfaces`, `search_plugins`, `search_system_dependencies`) or full BFS graph (`get_package_dependencies`) before applying `[offset : offset + limit]` slicing, without any premature SQLite/FTS5 `LIMIT` cap, and materialize JSON response payloads only for the returned slice.
- **Alternatives Considered**: Pushing a capped SQL `LIMIT` into FTS5 queries; stateful server-side cursor tokens.
- **Rationale**: Keeps the HTTP transport 100% stateless, guarantees exact `total_matches` / `total_ros` / `total_dependants`, ensures zero duplicates or gaps when paging through deep offsets (`0..100`, `100..200`, `300+`), and preserves low per-query latency via lazy JSON deserialization on non-page rows.
- **Impact / Reversibility**: Contained in `python/src/rosdistro_mcp/storage.py`.

### DEC-PY-011: Stdlib Gzip Decompression, Magic-Byte HTTP Detection & Verbatim Native `anyOf` Schema Validation *(Supersedes v2 Zstandard Decoder)*
- **Choice**: Decode Format 3 `.json` and `.json.gz` payloads strictly via Python stdlib `gzip` (dropping the external `zstandard` dependency per `DEC-M0-007`), explicitly rejecting Zstandard magic bytes (`\x28\xb5\x2f\xfd`) and YAML Format 3 caches while retaining `PyYAML` `CSafeLoader` solely for `index-v4.yaml`. Auto-detect HTTP gzip by `\x1f\x8b` magic bytes to tolerate transparent CDN `Content-Encoding: gzip` decoding, compile the verbatim upstream Draft 2020-12 schema directly (which uses native `anyOf` for all 8 nullable object properties as of `rosdistro#222` / `DEC-M0-009`, removing the earlier compile-time `oneOf`->`anyOf` rewriter), and unwrap nullable error wrappers to report the specific leaf JSONPath.
- **Alternatives Considered**: Keeping `zstandard` for older Format 3 drafts; retaining the redundant compile-time `oneOf`->`anyOf` rewriter after upstream `rosdistro#222` landed.
- **Rationale**: Removes external native compression dependencies, enforces the `rosdistro#221` clean break to `.json.gz`, and keeps validation zero-overhead and verbatim against upstream `rosdistro_cache_3.schema.json`.
- **Impact / Reversibility**: Isolated in `python/src/rosdistro_mcp/validation.py` and `python/pyproject.toml`.

### DEC-PY-012: SQLite Schema v3 with Separate Blob Tables for Interface Definitions, Launch Summaries, and Rosdep Raw Rules
- **Choice**: Maintain `INDEX_SCHEMA_VERSION = "3"` (`PREBUILT_FORMAT_VERSION = 3`, bumped from `"2"`/`2` in `DEC-M0-009` to add `release_failure_count`, `release_failures_json`, and `release_failure_json` columns). Store large payloads (`interface_contents.definition`, `interface_contents.launch_summary_json`, `rosdep_raw.raw_json`) in dedicated sidecar tables separate from summary rows (`interfaces`, `rosdeps`), and add dedicated FTS5 virtual tables `plugins_fts` and `rosdeps_fts` plus enriched `content_tokens` in `interfaces_fts` and `packages_fts` (capped per-package at `16,000` chars).
- **Alternatives Considered**: Storing interface definitions and launch summary JSON inline on `interfaces`; searching plugins and rosdeps with SQL `LIKE` scans.
- **Rationale**: Keeps `search_interfaces(include_content=False)`, `get_package`, and `search_system_dependencies` hot paths completely free of large blob I/O, lazily hydrating `interface_contents` only for the returned page when `include_content=True` or on `get_interface_details`, while giving sub-10 ms BM25 search across interface fields, launch args/nodes, plugin classes, and OS package names.
- **Impact / Reversibility**: Internal SQLite schema versioned via `meta.schema_version = "3"`.

### DEC-PY-013: Stdlib `xml.etree.ElementTree` Pluginlib Parser with Per-File Resilience
- **Choice**: Parse `plugin_definitions` XML strings using stdlib `xml.etree.ElementTree` supporting both root `<library>` and `<class_libraries><library>`, defaulting missing/empty `<class name>` to `type`, collapsing `<description>` whitespace, sorting by `(xml_path, base_class_type, name, type)`, and logging a warning + skipping individual malformed XML files rather than failing entire distro ingestion.
- **Alternatives Considered**: Adding an external `lxml` dependency; aborting entire distro startup on one upstream malformed plugin XML.
- **Rationale**: Zero extra native dependency, 100% deterministic parity with `shared/fixtures/golden_expected.json` and Rust `quick-xml`, and consistent with `DEC-PY-009`'s resilience for embedded XML strings inside strictly schema-validated caches.
- **Impact / Reversibility**: Self-contained helper `parse_plugin_definitions` in `python/src/rosdistro_mcp/ingestion.py`.

### DEC-PY-014: Strict Shape A Metadata Rules & Self-Describing Distro Metadata Priority
- **Choice**: Read bare `truncation` maps (`metadata.truncation.{readme, contributing}` and `{source,release}.truncation.{"README.md", "CHANGELOG.rst"}`) with zero legacy truncation sentinel regexes, require non-empty top-level `generated_at` for `list_distros.last_updated`, read `ignored`/`rosindex_ignore` without underscore prefixes, and read interface path lists strictly from `source` package resources (`DEC-M0-007`, `DEC-M0-008`). Resolve `distribution_type`, `distribution_status`, and `python_version` in priority order: Format 3 cache JSON top-level fields -> `index-v4.yaml` metadata -> closed ROS 1 set heuristic.
- **Alternatives Considered**: Retaining pre-`#221` `_truncation`, `_ignored`, `generated_at` fallback scan, or release-side interface path shims.
- **Rationale**: Keeps ingestion strictly aligned with `rosdistro_cache_3.schema.json` and eliminates dead compatibility branches.
- **Impact / Reversibility**: Contained in `python/src/rosdistro_mcp/ingestion.py` and `python/src/rosdistro_mcp/loader.py`.

### DEC-PY-015: Static Template MIME Type on `ros://distro/{distro}/package/{pkg}/interface/{kind}/{name}` in `mcp 2.3.0`
- **Choice**: Register resource template `ros://distro/{distro}/package/{pkg}/interface/{kind}/{name}` with `mime_type="text/plain"`, returning raw `.msg`/`.srv`/`.action` definition text or serialized `launch_summary` JSON string, and raising `ResourceNotFoundError` when the interface or its cached definition/summary is absent.
- **Alternatives Considered**: Forking `MCPServer._resource_manager` to dynamically override per-URI MIME types on a single template.
- **Rationale**: In `mcp 2.3.0`, `@mcp.resource` templates take a single static `mime_type` and require handlers to return `str | bytes`. Returning raw text for `.msg`/`.srv`/`.action` and compact JSON text for `launch` satisfies all MCP clients and conformance checks cleanly without monkey-patching SDK internals.
- **Impact / Reversibility**: Single decorator in `python/src/rosdistro_mcp/server.py`; easily upgraded if a future `mcp` 2.x release allows returning `ReadResourceContents` directly from template functions.

---

## Rust Team Decisions (Rolled Up from `rust/DECISIONS.md`)

### DEC-RS-001: Index YAML Parsing with `serde-saphyr` 2.2 *(Scoped to `index-v4.yaml` in v2 via `DEC-RS-013`)*
- **Choice**: Originally used `serde-saphyr` (`2.2`, `["deserialize", "huge_documents"]`) for Format 3 YAML caches + `index-v4.yaml`; in v2 (`DEC-RS-013`), dropped `huge_documents` and retained `serde-saphyr` (`["deserialize"]`) exclusively for `index-v4.yaml` (and v2/v3 index YAML) parsing with `strict_booleans: true` and `leading_zero_numbers_as_strings: true`.
- **Alternatives Considered**: `yaml-rust2`; `serde_yaml_ng`; `serde-saphyr 3.0.0-rc.1`.
- **Rationale**: Stable, panic-free, actively maintained YAML parser preventing YAML 1.1 implicit scalar coercion hazards.
- **Impact / Reversibility**: Encapsulated inside `rust/src/yaml_parse.rs` (`21 LOC`).

### DEC-RS-002: Strictly Offline Draft 2020-12 JSON Schema Validation (`jsonschema` 0.64)
- **Choice**: Use `jsonschema = { version = "0.64", default-features = false }` compiled with `Draft::Draft202012`, embedding a verbatim copy of `shared/rosdistro_cache_3.schema.json` in `rust/schemas/rosdistro_cache_3.schema.json` via `include_str!` (overridable via `--schema-path`). Validate the parsed `serde_json::Value` before typed catalog extraction.
- **Alternatives Considered**: Enabling `jsonschema`'s default features (`resolve-http`, `resolve-file`); validating via custom Rust structs alone.
- **Rationale**: Disabling default features removes any possibility of runtime network schema fetching (guaranteeing 100% offline execution) and eliminates redundant HTTP/TLS dependencies inside the validator, while Draft 2020-12 enforces `additionalProperties: false`, `patternProperties`, and `$defs` rules identically to Python's `Draft202012Validator`.
- **Impact / Reversibility**: Isolated in `rust/src/schema.rs`; schema updates only require refreshing `rust/schemas/rosdistro_cache_3.schema.json` or passing `--schema-path`.

### DEC-RS-003: Native `quick-xml` 0.42 REP-127/140/149 `package.xml` Parser & Condition Evaluator
- **Choice**: Implement a zero-copy streaming `quick-xml 0.42` parser in `rust/src/package_xml.rs` paired with a dedicated recursive-descent lexer/parser for REP-149 `condition="..."` expressions (`$VAR`, `==`, `!=`, `<`, `<=`, `>`, `>=`, `and`, `or`, parentheses, single/double-quoted and unquoted literals, undefined variables evaluating to `""`). Handle format 1 `<run_depend>` expansion to both `build_export_depend` and `exec_depend`, format 2 `<depend>`, format 3 conditions on dependencies and `<export>` children, `Event::GeneralRef` XML entity/char-ref decoding, nested XHTML inside `<description>`, and empty `<deprecated/>`.
- **Alternatives Considered**: `roxmltree` DOM parser; `serde`-based XML deserialization (`quick-xml` serde feature).
- **Rationale**: Streaming `quick-xml` handles mixed content in `<description>`, duplicate tags in document order (`<license>`, `<maintainer>`, `<export>/*[@plugin]`), and REP-149 conditional filtering with minimal allocations and 100% field-by-field parity against `catkin_pkg` in `shared/fixtures/golden_expected.json`.
- **Impact / Reversibility**: Self-contained in `rust/src/package_xml.rs` with dedicated unit & golden parity tests.

### DEC-RS-004: Official `rmcp` 3.12 SDK Direct `ServerHandler` + Stateless Streamable HTTP & Non-Blocking `stdio_pipes`
- **Choice**: Implement `rmcp::ServerHandler` directly on `RosDistroMcpServer` (`rust/src/mcp.rs`) with `schemars 1.2` tool input schemas. Serve `/mcp` via `rmcp::transport::streamable_http_server::StreamableHttpService` backed by `NeverSessionManager` with `legacy_session_mode: false` and `json_response: true`. Configure `allowed_hosts` adaptively: keep loopback DNS-rebinding protection for `127.0.0.1`/`localhost`/`::1`, add `--host` for explicit non-loopback binds, and disable `Host` allowlisting when binding to `0.0.0.0`/`::` behind container ingress/reverse proxies. For `--transport stdio`, use `rmcp::transport::io::stdio_pipes()` and direct all `tracing_subscriber` output strictly to `std::io::stderr`.
- **Alternatives Considered**: Using `#[tool_router]`/`#[prompt_router]` proc macros; stateful `LocalSessionManager`; blocking `tokio::io::stdin/stdout`.
- **Rationale**: Implementing `ServerHandler` directly gives deterministic control over `CallToolResult::error` (`isError: true`) for out-of-range integer arguments (`limit: 0`, `limit: 101`, `depth: 4`, negative `offset`), dynamic per-kind MIME types on resource reads (`application/json` for `launch` vs. `text/plain` for `msg`/`srv`/`action`), and exact resource template registration. `NeverSessionManager` guarantees true stateless horizontal scalability, and `stdio_pipes()` avoids Tokio blocking-pool thread handoffs on Linux FIFOs.
- **Impact / Reversibility**: Contained in `rust/src/mcp.rs`, `rust/src/http.rs`, and `rust/src/main.rs`.

### DEC-RS-005: Custom Tantivy 0.27 ROS Tokenizer, Zero-Doc-Store Fast Fields, and `SearchBackend` Trait
- **Choice**: Define a clean `trait SearchBackend: Send + Sync` (`rust/src/search/mod.rs`) implemented by `TantivySearchBackend` (`rust/src/search/tantivy_backend.rs`). Register two custom Tantivy tokenizers (`rust/src/search/tokenizer.rs`): `RosTextTokenizer` (splits `snake_case`, `kebab-case`, `/`, `.`, `::`, punctuation, and `CamelCase` boundaries, ASCII-folds and lowercases, emits full lowercased segment plus CamelCase subtokens and alpha prefixes of long trailing-digit tokens like `PointCloud2` → `pointcloud`, while keeping short versioned identifiers like `tf2`, `ros2`, `nav2` intact without emitting noisy standalone digit tokens) and `RosExactTokenizer` (exact lowercased identifier match). Store only a `FAST` `u64` `idx` column in Tantivy (no `STORED` fields), look up records in O(1) from `DistroCatalog`, query via per-term `DisjunctionMaxQuery` (`tie_breaker: 0.25`) + exact-name boost, and blend BM25 with ROS quality signals (`released`, `log1p(dependants_count)`, `log1p(stars)`, exponential `last_commit_time` decay, `core_tier`, and `0.35x` deprecation multiplier).
- **Alternatives Considered**: Built-in Tantivy English stemmer / `QueryParser`; storing full JSON fields inside Tantivy's doc store; skipping a `SearchBackend` trait.
- **Rationale**: Avoiding stored doc fields eliminates doc-store decompression latency and keeps `--prebuild` disk size to `1.466 MiB` for 3,000 enriched v2 packages (`2.517 ms` p50 `search_packages` latency over HTTP+MCP, 8/8 #1 canonical relevance hits). Keeping `SearchBackend` behind a trait makes plugging in a future hybrid BM25 + local ONNX embedding RRF backend additive and non-invasive.
- **Impact / Reversibility**: Isolated under `rust/src/search/` (expanded to 5 per-distro indexes in `DEC-RS-016`).

### DEC-RS-006: Sequential Single-Threaded Tantivy Index Builds (`15 MB` Arena Cap)
- **Choice**: Build per-distro Tantivy indexes (`packages`, `interfaces`, `repos`, `plugins`, `rosdeps`) sequentially using `index.writer_with_num_threads(1, 15_000_000)` and drop each `IndexWriter` immediately after `commit()`.
- **Alternatives Considered**: Parallel multi-threaded index writers across all distros concurrently.
- **Rationale**: Tantivy allocates the full writer arena upfront per active `IndexWriter`. Sequential single-threaded writes cap peak writer RAM at ~15 MB instead of 25×15 MB across 5 distros while still indexing 3,000 enriched packages in under 1 second total (cold startup `0.972 s`, prebuilt steady-state RSS `45.52 MiB`).
- **Impact / Reversibility**: Single constant/loop in `rust/src/search/tantivy_backend.rs`; easily tunable if very large (>20k pkg) multi-distro cold builds ever warrant parallel workers.

### DEC-RS-007: Prebuilt Directory Layout Format V4 (`manifest.json` + `postcard`+`gzip` + Mmap Tantivy)
- **Choice**: Store `--prebuild` output (`PREBUILT_FORMAT_VERSION = 4`, bumped from `3` in `DEC-M0-009` when adding `FailedReleaseInfo` / `release_failures` / `release_failure_count` to `CatalogSnapshot`) as a directory containing `manifest.json` (format version, schema SHA-256, timestamp, distros), `snapshot.postcard.gz` (`postcard 1.2` binary serialization compressed with `flate2` `zlib-rs` gzip), and `tantivy/<distro>/{packages,interfaces,repos,plugins,rosdeps}` (`MmapDirectory`). Keep `CatalogSnapshot` 100% strictly typed (no `serde_json::Value` inside) so `postcard` round-trips cleanly and compactly. *(Supersedes Format V1/V2 `snapshot.postcard.zst` per `DEC-M0-008` and V3 per `DEC-M0-009`.)*
- **Alternatives Considered**: Keeping `zstd` (`snapshot.postcard.zst`) solely for prebuilt snapshots; single JSON/CBOR file + rebuild Tantivy on startup; `rkyv` zero-copy archives; SQLite file.
- **Rationale**: `postcard` + `flate2` gzip produces compact snapshots and deserializes in milliseconds while eliminating the `zstd` / `zstd-safe` / `zstd-sys` C dependency tree completely, and `MmapDirectory` maps Tantivy segments directly into memory with zero re-indexing.
- **Impact / Reversibility**: Isolated in `rust/src/prebuilt.rs`; `PREBUILT_FORMAT_VERSION = 4` cleanly rejects stale V1/V2/V3 prebuilt directories.

### DEC-RS-008: Lock-Free `ArcSwap` + Conditional Incremental Refresh (`ETag` / `Last-Modified` / `mtime`+`SHA-256`)
- **Choice**: Hold the active `LiveCatalog` (`CatalogSnapshot` + `Arc<dyn SearchBackend>` + `generation`) inside an `ArcSwap<Option<Arc<LiveCatalog>>>` for lock-free request hot paths, paired with `IngestionClient` caching per-URL HTTP `ETag`/`Last-Modified` headers (and per-file `mtime` + `SHA-256`) plus last-good `DistroCatalog` per distro. On background refresh, only re-parse and re-validate distros that actually changed; commit new headers/hashes and swap `ArcSwap` ONLY if all distros succeed; on any error, reject the reload, keep serving the last known-good snapshot (`HTTP 200` on `/readyz`, generation unchanged), and expose `last_refresh_status: "error"` + `last_refresh_error`.
- **Alternatives Considered**: `RwLock<LiveCatalog>`; unconditional full re-download on every tick.
- **Rationale**: `ArcSwap` guarantees zero lock contention on concurrent MCP reads while conditional HTTP `304 Not Modified` and local hash checks minimize bandwidth and CPU during periodic polling.
- **Impact / Reversibility**: Contained in `rust/src/state.rs` and `rust/src/ingest.rs`.

### DEC-RS-009: Standalone `--cache-dir` ROS 1 Distro Inference *(Fallback Only in v2)*
- **Choice**: When loading from `--cache-dir` without `--index-url` (where `index-v4.yaml` must be ignored per contract §1.2) AND a Format 3 cache omits the optional self-describing top-level fields, infer `distribution_type = "ros1"` for known ROS 1 distribution names (`noetic`..`boxturtle`) and `"ros2"` otherwise. In v2, cache JSON top-level `distribution_type`, `distribution_status`, and `python_version` take highest priority per contract §3.1.
- **Alternatives Considered**: Always assuming `"ros2"` in `--cache-dir` mode; opportunistically reading sibling `index-v4.yaml`.
- **Rationale**: Respects the contract rule to ignore `index-v4.yaml` in `--cache-dir` mode while prioritizing self-describing Format 3 metadata whenever present.
- **Impact / Reversibility**: Contained in `rust/src/ingest.rs`.

### DEC-RS-010: Canonical Package Naming *(Superseded by Format 3 Schema in `DEC-RS-013`)*
- **Choice**: In v1, derived canonical names from `package.xml` to tolerate empty `""` map keys and omitted `package_path`. In v2 (`DEC-M0-006` / `DEC-RS-013`), `rosdistro_cache_3.schema.json` strictly enforces canonical non-empty package keys (`^[a-zA-Z0-9][a-zA-Z0-9._-]*$`) and required `package_path` before ingestion, removing legacy empty-key shims.
- **Impact / Reversibility**: Simplified inside `rust/src/ingest.rs`.

### DEC-RS-011: Pure-Rust TLS (`rustls`) & Distroless Non-Root Container Image
- **Choice**: Configure `reqwest 0.13` with `rustls` (no OpenSSL dependency) and package `rust/Dockerfile` as a multi-stage build producing a stripped ThinLTO binary running on `gcr.io/distroless/cc-debian12:nonroot`.
- **Alternatives Considered**: `native-tls` (OpenSSL); `debian:bookworm-slim` runtime image; fully static musl target.
- **Rationale**: `rustls` + `gcr.io/distroless/cc-debian12:nonroot` avoids OpenSSL dynamic-linking drift (`ldd` links only `libc`/`libm`/`libgcc_s`), minimizes image footprint and CVE surface, includes standard CA roots for HTTPS index polling, and avoids musl allocator performance regressions on Tantivy/Tokio workloads.
- **Impact / Reversibility**: Build/packaging choice in `rust/Cargo.toml` and `rust/Dockerfile`.

### DEC-RS-012: Warning Hygiene & `cargo-clippy` Environment Availability
- **Choice**: The sandbox environment provides Debian-packaged `rustc 1.96.1` / `cargo 1.96.1` (`rustfmt` installed, `cargo-clippy` not installed in `/usr/bin` and no `rustup`). Verified zero compiler warnings strictly via `RUSTFLAGS="-D warnings" cargo check --all-targets` and ran `cargo fmt --check`.
- **Alternatives Considered**: Installing `clippy` globally outside the workspace (disallowed by sandbox/scope discipline).
- **Rationale**: Respects exclusive write scope (`rust/` only) and sandbox boundaries while enforcing zero-warning strict compilation across all library, binary, and integration test targets.
- **Impact / Reversibility**: Zero impact on runtime code; `cargo clippy --all-targets -- -D warnings` can be run directly in any CI environment with `clippy` installed.

### DEC-RS-013: Format 3 Clean Break to JSON + Gzip (`flate2` `zlib-rs`) and Zero `zstd` Dependency *(Supersedes v2 Zstandard Decoder)*
- **Choice**: Decode Format 3 caches strictly as `.json` or `.json.gz` in `rust/src/cache_format.rs` via `flate2::read::MultiGzDecoder` (`zlib-rs` backend) into `serde_json::from_slice`, explicitly rejecting `.yaml`/`.yaml.gz`/`.yml`/`.yml.gz`/`.zst` extensions and Zstandard magic bytes (`[0x28, 0xB5, 0x2F, 0xFD]`). Drop `zstd` completely from `Cargo.toml` (switching prebuilt snapshots to `flate2` gzip in `DEC-RS-007` / `DEC-M0-008`), and retain `serde-saphyr` (`["deserialize"]`) exclusively for `index-v4.yaml` parsing in `rust/src/yaml_parse.rs`.
- **Alternatives Considered**: Keeping Format 3 YAML or `.json.zst` fallback alongside `.json.gz`; keeping `zstd` solely for prebuilt snapshots.
- **Rationale**: Matches `rosdistro#221` and `shared/mcp_contract.md` clean-break rules, removes C `zstd-sys` compilation, and unifies all compression/decompression on pure-Rust `flate2` + `zlib-rs`.
- **Impact / Reversibility**: Isolated in `rust/src/cache_format.rs`, `rust/src/prebuilt.rs`, and `rust/src/yaml_parse.rs`.

### DEC-RS-014: Native Streaming `quick-xml` Pluginlib XML Parser (`rust/src/plugin_xml.rs`)
- **Choice**: Implement a dedicated streaming `quick-xml 0.42` parser in `rust/src/plugin_xml.rs` handling both `<library path="...">` root elements and `<class_libraries><library path="...">...</library></class_libraries>`, trimming attributes, defaulting missing/blank `name` to `type`, collapsing `<description>` whitespace with entity/char-ref decoding, sorting deterministically by `(xml_path, base_class_type, name, type)`, and logging a `tracing::warn!` while skipping malformed XML entries rather than aborting ingestion.
- **Alternatives Considered**: DOM XML parsing (`roxmltree`); failing the entire distro ingestion on malformed upstream plugin XML.
- **Rationale**: Reuses the existing `quick-xml` dependency with zero new crates, matches contract §3.4 verbatim, and isolates upstream malformed plugin XMLs gracefully.
- **Impact / Reversibility**: Self-contained in `rust/src/plugin_xml.rs` (`241 LOC`) with unit and golden parity tests.

### DEC-RS-015: Compact JSON Strings for Postcard-Safe `launch_summary` & `rosdep` Exact Fidelity
- **Choice**: Store cached `launch_summary` (`FlatInterfaceRecord.launch_summary_json: Option<String>`) and rosdep mappings (`RosdepRecord.raw_json: Option<String>`, `RosdepRecord.resolved_json: String`) as compact JSON strings inside `CatalogSnapshot` rather than `serde_json::Value` or lossy typed structs, parsing on demand for tool responses and OS/version filtering (`filter_rosdep_resolved` / `rosdep_has_non_null_rule`).
- **Alternatives Considered**: Converting `CatalogSnapshot` prebuilt serialization from `postcard` to JSON/MessagePack; modeling polymorphic `launch_summary` and `rosdep.resolved` with custom typed enums.
- **Rationale**: `postcard` does not support self-describing `serde_json::Value` (`deserialize_any`), and exact upstream key presence/omission (e.g., `launch_summary.args[*]` omitting `"choices"` when absent while emitting `"description": null`, and polymorphic `rosdep.resolved` specs including explicit `null` OS-version masks) must round-trip with 100% fidelity. Storing canonical compact JSON strings keeps `CatalogSnapshot` 100% `postcard`-serializable with near-zero gzip overhead and exact JSON equality on `get_interface_details` and `get_system_dependency`.
- **Impact / Reversibility**: Encapsulated inside `rust/src/model.rs`, `rust/src/ingest.rs`, `rust/src/search/mod.rs`, and `rust/src/mcp.rs`.

### DEC-RS-016: Dedicated 5-Index Per-Distro Tantivy Layout (`packages`, `interfaces`, `repos`, `plugins`, `rosdeps`)
- **Choice**: Maintain 5 per-distro Tantivy `MmapDirectory` indexes (`packages`, `interfaces`, `repos`, `plugins`, `rosdeps`). Enrich `packages` with `interface_content` (flattened definitions + launch summaries) and `plugin_classes`, enrich `interfaces` with `content` (definition text or flattened launch summary), and retain sequential single-threaded 15 MB writer arenas + zero stored fields (`FAST` `u64` `idx` only) across all 5 indexes. *(Prebuilt format version subsequently bumped to `PREBUILT_FORMAT_VERSION = 3` when switching from `zstd` to `gzip` in `DEC-RS-007` / `DEC-M0-008`.)*
- **Alternatives Considered**: Reusing a single shared Tantivy index across entity types with a discriminator field.
- **Rationale**: Dedicated per-entity indexes preserve clean BM25 IDF statistics per domain (so large package READMEs never distort short rosdep key or plugin class IDF scores) while zero stored fields keep prebuilt disk footprint minimal.
- **Impact / Reversibility**: Contained in `rust/src/prebuilt.rs` and `rust/src/search/tantivy_backend.rs`.

---

## Key Divergences & Review Callouts

Both implementations pass 100% of the shared black-box conformance suite (`5/5` suites covering 13 tools, 7 resources, 3 prompts, pagination, and strict `.json`/`.json.gz` Format 3 colocated Shape A validation) and achieve `8/8` #1 canonical search hits on the 3,000-package `.json.gz` benchmark (see [`COMPARISON.md`](COMPARISON.md) for current empirical metrics). Key design divergences to review:

1. **Search Query Semantics, Enriched BM25 & Quality Weighting (`DEC-PY-003`/`004`/`012` vs. `DEC-RS-005`/`016`)**
   - **Python (SQLite FTS5 v2)** uses `porter unicode61` stemming + prefix `*` matching (`>= 4` chars) + **AND-first, OR-fallback** across 5 FTS5 tables (capping enriched package `content_tokens` at `16,000` chars), combined with a heavier multiplicative quality bonus (`1 + 0.12 * quality`) and hyperbolic commit-recency decay (`1 / (1 + days / 180)`).
   - **Rust (Tantivy)** uses non-stemming `RosTextTokenizer` + **OR (`Occur::Should`) per-term `DisjunctionMaxQuery`** (`tie_breaker = 0.25`) across 5 dedicated per-distro Tantivy indexes with a strong `6.0x` name weight and gentler quality multiplier (`1.0 + 0.25*released + 0.12*ln(1+deps) + 0.06*ln(1+stars) + ...`) plus exponential decay (`0.15 * exp(-days / 365)`).
   - **Visible effect on the 3,000-package benchmark**: Enriched plugin-XML indexing expands Python's `"nav2 planner"` results to surface `nav_suite_*_core` packages exporting `nav2_core::GlobalPlanner`. On `"pointcloud laser scan"` and `"differential drive controller"`, Rust delivers stronger #2 recall (`pointcloud_to_laserscan` #2 despite `released: false`, and `controller_interface` #2), whereas Python's heavier `released` + `dependants` quality bonus ranks synthetic released packages above unreleased `pointcloud_to_laserscan`.

2. **Prebuilt Artifact Format, Versioning & Size (`DEC-PY-002`/`012` vs. `DEC-RS-007`/`015`/`016`)**
   - **Python** writes a single SQLite schema v3 database file (`meta.schema_version = "3"`, `PREBUILT_FORMAT_VERSION = 3`, accepting either a file or directory for `--prebuilt-path`), separating `package_docs`, `interface_contents`, and `rosdep_raw` into dedicated blob tables so search hot paths stay lean.
   - **Rust** writes a Prebuilt Format V4 directory (`PREBUILT_FORMAT_VERSION = 4`: `manifest.json` + `snapshot.postcard.gz` using `flate2` gzip alongside 5 zero-doc-store `MmapDirectory` Tantivy indexes per distro) and boots straight from mmap'd segments. Rust strictly requires `--prebuilt-path` to be a directory.

3. **Interface Resource Template MIME Type (`DEC-PY-015` vs. `DEC-RS-004`)**
   - Contract §5 item 6 specifies `ros://distro/{distro}/package/{pkg}/interface/{kind}/{name}` returns `text/plain` for `msg`/`srv`/`action` and `application/json` for `launch`.
   - **Rust** implements `rmcp::ServerHandler::read_resource` directly and dynamically emits `application/json` for `launch` and `text/plain` for `msg`/`srv`/`action`.
   - **Python** uses `mcp` 2.x's `@mcp.resource` template decorator, which accepts only a single static `mime_type="text/plain"` (while still returning valid compact JSON text for `launch` summaries). Both pass conformance, but clients strictly switching on `mimeType` for launch resources will observe exact dynamic MIME types only on Rust until `mcp` 2.x supports per-read MIME overrides on templates.

4. **Gzip Compression & Zero `zstd` Dependency Footprint (`DEC-PY-011` vs. `DEC-RS-013`)**
   - **Python** uses stdlib `gzip` exclusively (zero external compression libraries; `8` direct runtime dependencies in `pyproject.toml`).
   - **Rust** uses pure-Rust `flate2` (`zlib-rs` backend) for both `.json.gz` Format 3 caches and `snapshot.postcard.gz` prebuilt artifacts, eliminating `zstd` / `zstd-safe` / `zstd-sys` completely (`25` direct runtime dependencies in `Cargo.toml`).

5. **ROS XML Parsers & Malformed-Payload Isolation (`DEC-PY-009`/`013` vs. `DEC-RS-003`/`014`)**
   - **Python** pairs official `catkin_pkg` (`package.xml`) with stdlib `xml.etree.ElementTree` (`plugin_definitions`), minimizing custom ROS spec maintenance.
   - **Rust** pairs two zero-copy streaming `quick-xml 0.42` parsers (`package_xml.rs` + `plugin_xml.rs`), achieving 100% golden parity with zero Python dependency at the cost of tracking any future upstream `package.xml` format 4 changes manually.

6. **Self-Describing Metadata Closed the Standalone `--cache-dir` Divergence (`DEC-PY-014` / `DEC-RS-009`)**
   - Because Format 3 caches embed top-level `distribution_type`, `distribution_status`, and `python_version`, both Python and Rust resolve identical distro metadata directly from standalone `--cache-dir` JSON caches without relying on heuristics. The minor pre-Noetic Python 2 heuristic difference (`DEC-PY-006` vs. `DEC-RS-009`) only triggers if a custom cache omits those optional fields.

7. **Container Packaging & Runtime Defaults (`python/Dockerfile` vs. `rust/Dockerfile`)**
   - Both Dockerfiles configure `ENV ROSDISTRO_MCP_HOST=0.0.0.0` and `ROSDISTRO_MCP_PORT=8000` and run as non-root. `rust/Dockerfile` fixes Cargo fingerprint invalidation and verifies `--help` in the builder stage before copying the stripped binary (linking only `libc`, `libm`, `libgcc_s`) into `gcr.io/distroless/cc-debian12:nonroot`.
