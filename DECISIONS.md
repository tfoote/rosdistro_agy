# Master Decision Log

This document records the baseline architectural decisions from the initial `/grill-me` design walkthrough, Milestone 0 contract & harness decisions, autonomous implementation decisions rolled up from both the Python (`python/DECISIONS.md`) and Rust (`rust/DECISIONS.md`) teams, and key cross-implementation divergences for review.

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
- **Choice**: Strictly self-contained to the V3 extended cache at index and query time (no `rosdep` YAML cloning, no Debian/PyPI fetches, no live GitHub/StackExchange calls). Deterministically synthesize `browse_uri`, `_ref`-pinned `raw_uri`, and `docs.ros.org` links from cached metadata; log valuable missing data in `V3_CACHE_WISHLIST.md` for upstream `rosdistro#209`.
- **Alternatives Considered**: V3 cache + `rosdep` YAML; V3 cache + on-demand raw file proxy; full `index.ros.org` external API parity.
- **Rationale**: Enables true air-gapped / offline agent execution with zero external rate-limit exposure, while turning gaps into concrete upstream improvements for `rosdistro#209`.
- **Impact / Reversibility**: Core domain rule; external enrichments can be added as optional layers later if needed.

### DEC-BASE-005: Strict Draft 2020-12 Schema Contract Validation
- **Choice**: Strictly validate every ingested cache against `shared/rosdistro_cache_3.schema.json` (JSON Schema Draft 2020-12). Fail fast on `--validate-only`, `--prebuild`, and initial startup; reject invalid caches on live background refresh while keeping the last known-good snapshot live and surfacing errors on `GET /readyz`.
- **Alternatives Considered**: Graceful V2 fallback; lenient/best-effort V3 parsing ignoring schema violations.
- **Rationale**: Ensures the MCP server doubles as a strict contract validator for evolving `rosdistro#209` caches while protecting live availability during upstream errors.
- **Impact / Reversibility**: Enforced in ingestion pipeline and conformance tests.

### DEC-BASE-006: Configurable Distribution Scope
- **Choice**: Configurable via `--distros`, defaulting to active/rolling/prerelease ROS 2 distributions (`distribution_type == "ros2"` and `distribution_status` in `{"active", "rolling", "prerelease"}`) when loading from `index-v4.yaml`, or all `*-extended-cache.yaml(.gz)` files present in `--cache-dir` when no index is used. `--distros all` or explicit CSV overrides allow indexing EOL or ROS 1 distros.
- **Alternatives Considered**: Always index all ~15+ historical distros; strictly drop EOL/ROS 1 support entirely.
- **Rationale**: Keeps RAM lean and agent search focused on supported ROS 2 distros by default without locking out historical queries.
- **Impact / Reversibility**: Runtime CLI flag.

### DEC-BASE-007: Rich BM25 Full-Text + ROS-Aware Ranking (No ML Weights in v1)
- **Choice**: Multi-field BM25 full-text search with `snake_case`/`kebab-case`/`CamelCase` identifier tokenization and ROS-aware quality ranking (`released`, `dependants_count`, `_stars`, `_last_commit_time`, `core_tier`, deprecation penalty), plus structured filter, dependency graph, and interface search tools. No ML embedding weights in v1, behind a clean search abstraction for optional future hybrid RRF.
- **Alternatives Considered**: Hybrid BM25 + local ONNX embeddings in v1; simple substring filtering only.
- **Rationale**: Delivers fast, offline, reproducible agent discovery with low footprint while staying extensible.
- **Impact / Reversibility**: Search scoring module can be tuned or extended independently.

### DEC-BASE-008: MCP Surface & Minimal Ops Endpoints
- **Choice**: Expose 9 progressive-disclosure MCP Tools (primary), 5 MCP Resources, and 2 MCP Prompts, plus minimal HTTP ops routes (`GET /healthz`, `GET /readyz`). Do not expose a parallel REST API.
- **Alternatives Considered**: MCP Tools only; MCP + parallel `/api/v1/...` REST JSON API.
- **Rationale**: Tools work universally across all MCP clients while Resources/Prompts enrich capable clients without maintaining a duplicate REST surface.
- **Impact / Reversibility**: Pinned in `shared/mcp_contract.md`.

### DEC-BASE-009: Hosting & Parallel Dual-Implementation Evaluation
- **Choice**: Target long-running containers (VM / Kubernetes / Cloud Run behind a reverse proxy for TLS & rate limiting) and easy local CLI execution. Implement **both** Python (`python/`) and Rust (`rust/`) in parallel against the shared contract and compare them empirically in `COMPARISON.md`.
- **Alternatives Considered**: Implementing only Python or only Rust upfront.
- **Rationale**: Allows objective side-by-side comparison of ROS spec fidelity, build ergonomics, search quality, RSS memory, startup latency, and query tail latency.
- **Impact / Reversibility**: Repo structure with disjoint `shared/`, `python/`, and `rust/` directories.

---

## Milestone 0 Contract & Harness Decisions

### DEC-M0-001: Cache Directory Deduplication & Validate-Only File Handling
- **Choice**: In `--cache-dir` discovery mode, deduplicate `<distro>-extended-cache.yaml` and `<distro>-extended-cache.yaml.gz` per distro name, preferring uncompressed `.yaml` if both exist (matching `rosdistro._find_local_cache_file`). In `--validate-only` mode, also accept optional positional file paths (or scan `--cache-dir` for `*-extended-cache.yaml(.gz)`).
- **Alternatives Considered**: Failing on duplicate `.yaml` + `.yaml.gz` for the same distro; rejecting positional file arguments.
- **Rationale**: `rosdistro_build_cache --extended` writes both `.yaml` and `.yaml.gz` side-by-side in the same output directory, so both implementations must handle co-located pairs cleanly without duplicate distro errors.
- **Impact / Reversibility**: Specified in `shared/mcp_contract.md`.

### DEC-M0-002: Condition Context & Dependency Partitioning Without `rosdep`
- **Choice**: Evaluate REP-149 `package.xml` format 3 `condition="..."` attributes using `ROS_DISTRO=<distro>`, `ROS_VERSION=("1" if distribution_type=="ros1" else "2")`, and `ROS_PYTHON_VERSION=str(python_version or 3)`. Partition dependencies into `ros` (present as a package name in that distro) vs. `system` (absent from that distro).
- **Alternatives Considered**: Ignoring `condition` attributes; fetching `rosdep` YAML to distinguish unknown ROS packages from system deps.
- **Rationale**: Matches `rosdistro.get_package_condition_context()` and stays 100% self-contained to the V3 cache + `index-v4.yaml` metadata.
- **Impact / Reversibility**: Recorded in `shared/mcp_contract.md` and `shared/fixtures/golden_expected.json`.

### DEC-M0-003: Tool Error Semantics & JSON Payload Consistency
- **Choice**: All 9 MCP tools return serialized JSON text on success and an MCP tool error (`isError: true`) when a requested `distro`, `package`, `repo`, or enum/range argument (`direction`, `depth`, `kind`, `limit`) is invalid or missing (except `compare_package_distros`, which only errors if the package does not exist in *any* loaded distro).
- **Alternatives Considered**: Returning `{"error": ...}` with `isError: false`; throwing JSON-RPC protocol errors `-32602` for unknown package names.
- **Rationale**: Returning MCP `CallToolResult` with `isError: true` is standard across both Python `MCPServer` and Rust `rmcp`, enabling LLM agents to self-correct on typos cleanly.
- **Impact / Reversibility**: Verified by `shared/conformance/run_conformance.py`.

### DEC-M0-004: Mock HTTP Server State Restoration Between Reload Conformance Subtests (`4A` → `4B`)
- **Choice**: Restore `rolling-extended-cache.yaml.gz` on `MockDistroHttpServer` (with `etag="v1-restored"` and the original valid fixture bytes) immediately after reload subtest `4A` tears down its server and before subtest `4B` starts a fresh server with `--distros all`.
- **Alternatives Considered**: Spinning up a second independent `MockDistroHttpServer` instance for `4B`; ignoring corrupt caches on startup in `4B` (unacceptable — violates `DEC-BASE-005`).
- **Rationale**: Subtest `4A` intentionally overwrites `rolling-extended-cache.yaml.gz` on the shared mock HTTP server with `invalid/missing_config.yaml` to verify that a running server rejects corrupt hot reloads while keeping its last known-good snapshot live. Without restoring the valid fixture before `4B`, any compliant server starting fresh in `4B` correctly failed fast on the leftover corrupt payload. Restoring the mock server state fixes a genuine harness bug without weakening any contract assertion.
- **Impact / Reversibility**: 8-line fix in `shared/conformance/run_conformance.py` (`suite_index_and_hot_reload`).

### DEC-M0-005: Stateless Offset Pagination Across List-Returning MCP Tools
- **Choice**: Add `offset: int = 0` (`>= 0`), `has_more: bool`, `next_offset: int | null`, and echoed `offset`/`limit` fields to `search_packages`, `search_repos`, `search_interfaces` (also defaulting `query: str = ""` to allow enumerating all interfaces), and `get_package_dependencies` (`limit: int = 100` in `1..=500`, `offset: int = 0`, plus `forward.total_ros`/`has_more`/`next_offset` and `reverse.total_dependants`/`has_more`/`next_offset`). Enforce deterministic tie-breaking (`(score DESC, name ASC)` for packages/repos, `(score DESC, package ASC, kind ASC, path ASC)` for interfaces, `(depth ASC, name ASC)` for dependencies) and score/fetch full candidate sets before slicing so pages never duplicate or drop items.
- **Alternatives Considered**: Raising `limit` cap arbitrarily (risks blowing up LLM agent context windows on 2,000+ package distros or `std_msgs` dependants); stateful opaque server-side cursors (breaks stateless Streamable HTTP horizontal scaling).
- **Rationale**: Offset pagination with explicit `total_matches`/`has_more`/`next_offset` stays 100% stateless across HTTP replicas, preserves compact per-call context budgets, and lets agents enumerate every package, repo, interface, or dependant cleanly across calls.
- **Impact / Reversibility**: Backward-compatible additions in `shared/mcp_contract.md`, `shared/conformance/run_conformance.py`, `python/`, and `rust/`.

### DEC-M0-006: Clean-Break Switch to Format 3 JSON + Zstd (`window_log=27`) and Expanded 13-Tool / 7-Resource / 3-Prompt Contract
- **Choice**: Adopt the hardened `ros-infrastructure/rosdistro` `extended_cache_refactor` Format 3 schema (`b401eeccb388833031ae65a58038a50f0b45d828`) cleanly with JSON + Zstd (`enable_ldm=True`, `window_log=27`) and drop all Format 3 YAML backward compatibility (`*-extended-cache.yaml(.gz)`), legacy in-body `"Truncated content at N of M lines"` regex parsing, and legacy `""` package-key / missing-`package_path` shims. Keep `index-v4.yaml` as YAML (derived rules map `*-cache.yaml.gz` -> `*-extended-cache.json.zst` and `*-cache.yaml` -> `*-extended-cache.json`). Expand the canonical MCP contract (`shared/mcp_contract.md`) from 9 tools / 5 resources / 2 prompts to **13 tools** (adding `get_interface_details`, `search_plugins`, `search_system_dependencies`, `get_system_dependency`, and upgrading existing tools with `msg_definitions`/`srv_definitions`/`action_definitions`, `launch_summaries`, `plugin_definitions`, structured `_truncation`, canonical `source_package_resources`, and self-describing `distribution_type`/`distribution_status`/`python_version`), **7 resources** (adding `interface` and `system_dep` templates), and **3 prompts** (adding `compose_ros_application` and updating `find_existing_ros_packages`), plus updated BM25 indexing and conformance/benchmark suites (`shared/fixtures/`, `shared/conformance/`).
- **Alternatives Considered**: Maintaining dual Format 3 YAML + JSON parsers, `"Truncated content at N of M lines"` fallback regexes, and `""` package-key normalization shims alongside the refactored schema.
- **Rationale**: Format 3 has not shipped to production yet (`rosdistro#209`), so a clean break removes parser divergence, zstd frame-size bugs (`window_log=27` / 128 MiB window), YAML float/int rosdep key coercion issues, and duplicate validation branches before parallel Python and Rust implementation teams diverge.
- **Impact / Reversibility**: Breaking change to Format 3 fixtures and the Phase 0 MCP contract in `shared/`; Python (`python/`) and Rust (`rust/`) servers will be updated in subsequent phases to match `shared/mcp_contract.md` and pass `shared/conformance/run_conformance.py`.

---

## Python Team Decisions (Rolled Up from `python/DECISIONS.md`)

### DEC-PY-001: Official `mcp` SDK 2.x (`MCPServer`) Instead of Legacy `FastMCP` (`mcp<2`)
- **Choice**: Build on `mcp==2.3.0`'s `MCPServer` (`from mcp.server.mcpserver import MCPServer`), registering all 9 tools with `structured_output=False` returning compact JSON `TextContent`, raising `ToolError` for MCP `isError=True`, raising `ResourceNotFoundError` for missing resources/docs, mounting `/healthz` and `/readyz` via `mcp.custom_route(...)`, and serving stateless Streamable HTTP via `mcp.streamable_http_app(streamable_http_path="/mcp", json_response=True, stateless_http=True)`.
- **Alternatives Considered**: Pinning `mcp<2` to use legacy `FastMCP`; manually wiring `mcp.server.lowlevel.Server` handlers and JSON Schemas by hand.
- **Rationale**: `mcp 2.3.0` is the current PyPI SDK (and matches the conformance harness client). `MCPServer` gives native stateless Streamable HTTP, `stdio`, Pydantic argument schema generation, and clean `ToolError -> CallToolResult(is_error=True)` wire serialization without pinning deprecated v1 APIs.
- **Impact / Reversibility**: Contained in `python/src/rosdistro_mcp/server.py`; cleanly maintainable across `mcp` 2.x releases.

### DEC-PY-002: Single Self-Contained SQLite + FTS5 Snapshot File with File-or-Directory `--prebuilt-path`
- **Choice**: Compile ingested distributions into a single self-contained SQLite + FTS5 database (`index.<gen>.db` at runtime, or `--prebuilt-path` during `--prebuild`). Separate large documentation blobs (`readme`, `changelog`, `contributing`) into a dedicated `package_docs` table so `search_packages` and `get_package` never touch large doc pages. Build atomically via temp file (`PRAGMA synchronous = OFF`, `PRAGMA journal_mode = MEMORY`), finalize with `PRAGMA optimize` and `PRAGMA journal_mode = DELETE`, rename via `os.replace`, and serve read-only using `file:...?mode=ro&immutable=1` with `threading.local()` connections and 64 MiB `mmap_size`. For `--prebuilt-path`: if the target already exists as a directory, write/read `<dir>/index.db`; otherwise write/read a single SQLite file directly at `<target>`.
- **Alternatives Considered**: Always writing a directory containing `index.db` + sidecar JSON; leaving SQLite in WAL mode during read-only serving; keeping an all-in-memory Python dict + custom BM25 index.
- **Rationale**: `mode=ro&immutable=1` eliminates `-wal`/`-shm` sidecar files and lock contention across concurrent requests, minimizes Python heap RSS by letting the OS page cache back the read-only DB, delivers fast `--prebuilt-path` startup, and handles both file paths (e.g. `index.db` or conformance `index_artifact`) and directory paths transparently.
- **Impact / Reversibility**: Isolated inside `python/src/rosdistro_mcp/storage.py` behind the `SearchBackend` protocol.

### DEC-PY-003: Pre-Tokenized Identifier Columns + Safe Quoted AND-First / OR-Fallback FTS5 Queries
- **Choice**: Pre-tokenize all indexed text into space-separated normalized tokens that split `snake_case`, `kebab-case`, `/`, `.`, `CamelCase`, and letter/digit boundaries while retaining whole lowercase tokens and alphabetic prefixes before trailing digits (`PointCloud2` → `pointcloud2 pointcloud point cloud 2`). Index into three FTS5 virtual tables (`packages_fts`, `repos_fts`, `interfaces_fts`) using `tokenize='porter unicode61'`. At query time, sanitize arbitrary user strings into double-quoted FTS5 terms grouped per query word (with prefix `*` on tokens >= 4 chars), run an AND-across-groups query first, and automatically fall back to OR if AND returns zero rows.
- **Alternatives Considered**: Forwarding raw query text to FTS5 `MATCH`; always running pure OR queries; compiling a custom C FTS5 tokenizer extension.
- **Rationale**: Completely prevents FTS5 syntax errors on arbitrary LLM queries (`c++`, `-flag`, `std_msgs/Header`, quotes, colons), maximizes precision on multi-term identifier queries (`PointCloud2 LaserScan`, `lidar slam`, `behavior tree navigation`) while preserving recall on broad queries via OR fallback, and requires zero custom C extensions.
- **Impact / Reversibility**: Isolated in `python/src/rosdistro_mcp/tokenizer.py` and `python/src/rosdistro_mcp/storage.py`.

### DEC-PY-004: Pluggable `SearchScorer` Protocol with Deterministic Snapshot-Relative Recency Decay
- **Choice**: Define `SearchScorer` and `SearchBackend` protocols (`python/src/rosdistro_mcp/scoring.py`) so future local-embedding / hybrid-RRF scorers can plug in without altering MCP tools or storage schemas. `RosQualityScorer` combines weighted FTS5 `bm25(...)` with exact-name, name-token-overlap, and tag boosts, multiplied by ROS quality signals (`released`, `log1p(dependants_count)`, `log1p(stars)`, `core_tier`, and commit recency `1 / (1 + days_old / 180)`), applying a `0.35x` multiplier for `is_deprecated == True`. Anchor recency calculation to the snapshot's deterministic `reference_time` (`max(last_commit_time)` across repos, or `built_at`) rather than wall-clock time.
- **Alternatives Considered**: Anchoring recency to `datetime.now(UTC)`; pure BM25 without ROS quality signals; shipping ONNX embedding weights in v1.
- **Rationale**: Snapshot-relative `reference_time` ensures deterministic, reproducible search rankings on offline fixtures and archived caches (even those dated in the past or future), while strongly favoring active, released, well-adopted ROS packages over deprecated or noisy packages.
- **Impact / Reversibility**: Tuning weights or swapping scorers requires editing only `python/src/rosdistro_mcp/scoring.py`.

### DEC-PY-005: Transactional Staged Refresh State & Graceful Snapshot Rotation
- **Choice**: During `CacheSourceLoader.load_all()`, fetch `index-v4.yaml` and every selected distro cache (always polling distro cache URLs with `If-None-Match`/`If-Modified-Since` even if `index-v4.yaml` returns `304 Not Modified`), staging updated ETags, `Last-Modified`, mtime, SHA-256, and ingested `DistroData` in temporary dicts. Commit staged state ONLY after every selected distro passes strict Draft 2020-12 schema validation. On valid change, compile `index.<gen>.db` inside `asyncio.to_thread(...)`, atomically swap the active `SQLiteQueryStore` reference under an `RLock`, and retain one retired generation briefly before closing older DB handles and unlinking superseded temp files.
- **Alternatives Considered**: Mutating cached ETags per-distro before all distros validate; mutating a single SQLite file in place; polling on the asyncio event loop.
- **Rationale**: Ensures a corrupt cache's ETag is never committed (so upstream recovery succeeds automatically on the next poll), avoids blocking ASGI request handling during reloads, and protects in-flight queries from encountering closed SQLite connections during swaps.
- **Impact / Reversibility**: Contained in `python/src/rosdistro_mcp/loader.py` and `python/src/rosdistro_mcp/state.py`.

### DEC-PY-006: Standalone `--cache-dir` Distro Type Inference Without Reading `index-v4.yaml`
- **Choice**: Honor contract §1.2 strictly by ignoring `index-v4.yaml` during `--cache-dir` discovery. When `distribution_type` and `python_version` are not supplied by an index, infer `distribution_type = "ros1"` if the distro name is in the closed historical ROS 1 set (`boxturtle` .. `noetic`), else `"ros2"`, infer `python_version = 2` for pre-Noetic ROS 1 distros (else `3`), and set `distribution_status = "rolling"` for `rolling` (else `None`).
- **Alternatives Considered**: Opportunistically reading a sibling `index-v4.yaml` inside `--cache-dir`; assuming all `--cache-dir` caches are ROS 2.
- **Rationale**: Because ROS 1 is end-of-life with a finite set of distro names, this preserves exact REP-149 `ROS_VERSION`/`ROS_PYTHON_VERSION` condition evaluation and ROS 1 `/api/<pkg>/html/` vs. ROS 2 `/p/<pkg>/` `docs_uri` synthesis in standalone `--cache-dir` mode without violating §1.2.
- **Impact / Reversibility**: Single helper in `python/src/rosdistro_mcp/config.py`; obviated if upstream V3 caches adopt self-describing distro metadata (see `V3_CACHE_WISHLIST.md`).

### DEC-PY-007: General `distribution_file` Array Merging, Parsed `<name>` Canonicalization, and `failed_source_repos`-Only Repos
- **Choice**: Support `distribution_file` as either an object or an array of objects (matching `rosdistro_cache_3.schema.json`), derive each package's canonical name from `package.xml` `<name>` rather than the `source_repo_resources` dictionary key (which can be `""` for root packages), and synthesize `RepoRecord` entries for repositories that appear solely in `failed_source_repos`.
- **Alternatives Considered**: Assuming `distribution_file` is always a single object; keying packages strictly by `source_repo_resources` dict key.
- **Rationale**: Handles real multi-file ROS distributions, root-keyed `source_repo_resources` entries (such as the conformance hot-reload fixture), and failed-only repo lookups cleanly.
- **Impact / Reversibility**: Purely additive handling in `python/src/rosdistro_mcp/ingestion.py`.

### DEC-PY-008: Strict `stderr`-Only Logging Re-Applied Post-`MCPServer` Init & Uvicorn Access Log Disabled
- **Choice**: Re-apply `logging.basicConfig(..., stream=sys.stderr, force=True)` immediately after `MCPServer(...)` initialization (since `MCPServer.__init__` invokes `mcp`'s internal `configure_logging`), and run Uvicorn with `access_log=False` and `log_level="warning"`.
- **Alternatives Considered**: Relying on `mcp`'s default logging setup; keeping per-request Uvicorn access logs enabled.
- **Rationale**: Guarantees zero accidental `stdout` writes in `--transport stdio` mode regardless of environment packages, and removes per-request stderr formatting overhead on HTTP workloads.
- **Impact / Reversibility**: Trivial configuration in `python/src/rosdistro_mcp/server.py` and `python/src/rosdistro_mcp/cli.py`.

### DEC-PY-009: Per-Package `package.xml` Resilience Inside Strictly Schema-Validated Caches
- **Choice**: Fail fast on any Draft 2020-12 JSON Schema, gzip, or YAML error, while logging a warning to `stderr` and skipping an individual package if its embedded `package.xml` string raises `catkin_pkg.package.InvalidPackage`.
- **Alternatives Considered**: Aborting ingestion of an entire distribution if a single upstream package has a malformed `package.xml` (e.g. non-compliant email string).
- **Rationale**: Preserves strict V3 cache contract enforcement while matching `rosdistro`/`rosindex` resilience to occasional upstream `package.xml` metadata typos in live distributions.
- **Impact / Reversibility**: Isolated `try/except InvalidPackage` guard in `python/src/rosdistro_mcp/ingestion.py`.

---

## Rust Team Decisions (Rolled Up from `rust/DECISIONS.md`)

### DEC-RS-001: YAML Parsing & Anchor/Alias Resolution with `serde-saphyr` 2.2
- **Choice**: Use `serde-saphyr` (`2.2`, features `["deserialize", "huge_documents"]`) configured with `budget: None`, elevated `AliasLimits` (`max_total_replayed_events: 50_000_000`, `max_replay_stack_depth: 128`, `max_alias_expansions_per_anchor: usize::MAX`), `DuplicateKeyPolicy::LastWins`, `MergeKeyPolicy::Merge`, `strict_booleans: true`, and `leading_zero_numbers_as_strings: true`.
- **Alternatives Considered**: `yaml-rust2` (manual AST-to-JSON tree conversion); `serde_yaml_ng` (fork of deprecated `serde_yaml`); `serde-saphyr 3.0.0-rc.1` (prerelease).
- **Rationale**: `serde-saphyr 2.2` is stable, panic-free, actively maintained, directly deserializes YAML `&idNNN`/`*idNNN` anchors/aliases into `serde_json::Value`, and verified 100% clean resolution against `rolling-extended-cache.yaml` and the 3,000-package scaled fixtures. Enabling `strict_booleans` and `leading_zero_numbers_as_strings` prevents YAML 1.1 implicit coercion hazards (`yes`/`no`/`on`/`off` or leading-zero git refs/versions becoming booleans/octals) while still matching `rosdistro`'s actual data types.
- **Impact / Reversibility**: Encapsulated inside `rust/src/yaml_parse.rs`; swappable without touching any other module.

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
- **Rationale**: Implementing `ServerHandler` directly gives deterministic control over `CallToolResult::error` (`isError: true`) for out-of-range integer arguments (`limit: 0`, `limit: 101`, `depth: 4`) without JSON-RPC deserialization short-circuiting, explicit resource MIME types (`application/json`, `text/markdown`, `text/plain`), and exact resource template registration. `NeverSessionManager` guarantees true stateless horizontal scalability, and `stdio_pipes()` avoids Tokio blocking-pool thread handoffs on Linux FIFOs.
- **Impact / Reversibility**: Contained in `rust/src/mcp.rs`, `rust/src/http.rs`, and `rust/src/main.rs`.

### DEC-RS-005: Custom Tantivy 0.27 ROS Tokenizer, Zero-Doc-Store Fast Fields, and `SearchBackend` Trait
- **Choice**: Define a clean `trait SearchBackend: Send + Sync` (`rust/src/search/mod.rs`) implemented by `TantivySearchBackend` (`rust/src/search/tantivy_backend.rs`). Register two custom Tantivy tokenizers (`rust/src/search/tokenizer.rs`): `RosTextTokenizer` (splits `snake_case`, `kebab-case`, `/`, `.`, punctuation, and `CamelCase` boundaries, ASCII-folds and lowercases, emits full lowercased segment plus CamelCase subtokens and alpha prefixes of long trailing-digit tokens like `PointCloud2` → `pointcloud`, while keeping short versioned identifiers like `tf2`, `ros2`, `nav2` intact without emitting noisy standalone digit tokens) and `RosExactTokenizer` (exact lowercased identifier match). Store only a `FAST` `u64` `idx` column in Tantivy (no `STORED` fields), look up records in O(1) from `DistroCatalog`, query via per-term `DisjunctionMaxQuery` (`tie_breaker: 0.25`) + exact-name boost, and blend BM25 with ROS quality signals (`released`, `log1p(dependants_count)`, `log1p(stars)`, exponential `last_commit_time` decay, `core_tier`, and `0.35x` deprecation multiplier).
- **Alternatives Considered**: Built-in Tantivy English stemmer / `QueryParser`; storing full JSON fields inside Tantivy's doc store; skipping a `SearchBackend` trait.
- **Rationale**: Avoiding stored doc fields eliminates doc-store decompression latency and cuts `--prebuild` disk size to 1.123 MiB for 3,000 packages (p50 `search_packages` latency 2.969 ms over HTTP+MCP, 8/8 #1 canonical relevance hits). Keeping `SearchBackend` behind a trait makes plugging in a future hybrid BM25 + local ONNX embedding RRF backend additive and non-invasive.
- **Impact / Reversibility**: Isolated under `rust/src/search/`.

### DEC-RS-006: Sequential Single-Threaded Tantivy Index Builds (`15 MB` Arena Cap)
- **Choice**: Build per-distro Tantivy indexes (`packages`, `interfaces`, `repos`) sequentially using `index.writer_with_num_threads(1, 15_000_000)` and drop each `IndexWriter` immediately after `commit()`.
- **Alternatives Considered**: Parallel multi-threaded index writers across all distros concurrently.
- **Rationale**: Tantivy allocates the full writer arena upfront per active `IndexWriter`. Sequential single-threaded writes cap peak writer RAM at ~15 MB instead of 15×15 MB (~225 MB) across 5 distros while still indexing 3,000 packages in under 1 second total (cold startup 0.979 s, prebuilt steady-state RSS 43.59 MiB).
- **Impact / Reversibility**: Single constant/loop in `rust/src/search/tantivy_backend.rs`; easily tunable if very large (>20k pkg) multi-distro cold builds ever warrant parallel workers.

### DEC-RS-007: Prebuilt Directory Layout (`manifest.json` + `postcard`+`zstd` + Mmap Tantivy)
- **Choice**: Store `--prebuild` output as a directory containing `manifest.json` (format version, schema SHA-256, timestamp, distros), `snapshot.postcard.zst` (`postcard 1.2` binary serialization compressed with `zstd` level 3), and `tantivy/<distro>/{packages,interfaces,repos}` (`MmapDirectory`). Keep `CatalogSnapshot` 100% strictly typed (no `serde_json::Value` inside) so `postcard` round-trips cleanly and compactly.
- **Alternatives Considered**: Single JSON/CBOR file + rebuild Tantivy on startup; `rkyv` zero-copy archives; SQLite file.
- **Rationale**: `postcard` + `zstd` produces tiny snapshots and deserializes in milliseconds, while `MmapDirectory` maps Tantivy segments directly into memory with zero re-indexing (prebuilt startup 0.166 s including harness 150 ms `/readyz` poll cadence, 1.123 MiB total on disk for 3,000 packages, 43.59 MiB steady-state RSS).
- **Impact / Reversibility**: Isolated in `rust/src/prebuilt.rs`; `PREBUILT_FORMAT_VERSION` enables safe format migrations.

### DEC-RS-008: Lock-Free `ArcSwap` + Conditional Incremental Refresh (`ETag` / `Last-Modified` / `mtime`+`SHA-256`)
- **Choice**: Hold the active `LiveCatalog` (`CatalogSnapshot` + `Arc<dyn SearchBackend>` + `generation`) inside an `ArcSwap<Option<Arc<LiveCatalog>>>` for lock-free request hot paths, paired with `IngestionClient` caching per-URL HTTP `ETag`/`Last-Modified` headers (and per-file `mtime` + `SHA-256`) plus last-good `DistroCatalog` per distro. On background refresh, only re-parse and re-validate distros that actually changed; commit new headers/hashes and swap `ArcSwap` ONLY if all distros succeed; on any error, reject the reload, keep serving the last known-good snapshot (`HTTP 200` on `/readyz`, generation unchanged), and expose `last_refresh_status: "error"` + `last_refresh_error`.
- **Alternatives Considered**: `RwLock<LiveCatalog>`; unconditional full re-download on every tick.
- **Rationale**: `ArcSwap` guarantees zero lock contention on concurrent MCP reads while conditional HTTP `304 Not Modified` and local hash checks minimize bandwidth and CPU during periodic polling.
- **Impact / Reversibility**: Contained in `rust/src/state.rs` and `rust/src/ingest.rs`.

### DEC-RS-009: Standalone `--cache-dir` ROS 1 Distro Inference
- **Choice**: When loading from `--cache-dir` without `--index-url` (where `index-v4.yaml` must be ignored per contract §1.2), infer `distribution_type = "ros1"` for known ROS 1 distribution names (`noetic`, `melodic`, `kinetic`, `lunar`, `indigo`, `jade`, `hydro`, `groovy`, `fuerte`, `electric`, `diamondback`, `cturtle`, `boxturtle`) and `"ros2"` otherwise, with `python_version = Some(3)` and `distribution_status = None`.
- **Alternatives Considered**: Always assuming `"ros2"` in `--cache-dir` mode; opportunistically reading sibling `index-v4.yaml`.
- **Rationale**: Respects the contract rule to ignore `index-v4.yaml` in `--cache-dir` mode while still producing accurate REP-149 `$ROS_VERSION` evaluation and ROS 1 `docs.ros.org/en/<distro>/api/<pkg>/html/` URLs for standalone Noetic caches.
- **Impact / Reversibility**: Single lookup table (`ROS1_DISTROS`) in `rust/src/ingest.rs`; logged in `V3_CACHE_WISHLIST.md` for upstream V3 cache metadata.

### DEC-RS-010: Canonical Package Naming When `source_repo_resources` Uses Empty or Path Keys
- **Choice**: When iterating non-`_` package maps under `source_repo_resources.<repo>`, always derive the canonical package name from `<name>` inside parsed `package.xml`, fall back to `release_resources` by both entry key and canonical `<name>`, and treat an omitted `package_path` on an empty key `""` (or key equal to package name) as `""`.
- **Alternatives Considered**: Trusting the YAML map key under `source_repo_resources.<repo>` as the package name.
- **Rationale**: Real V3 caches and the conformance hot-reload fixture (`hot_reload_test_pkg`) use `""` as the map key for root-level single-package repos. Deriving the canonical name from `package.xml` guarantees consistent indexing and `release_resources` merging.
- **Impact / Reversibility**: Handled cleanly inside `build_distro_catalog` (`rust/src/ingest.rs`).

### DEC-RS-011: Pure-Rust TLS (`rustls`) & Distroless Non-Root Container Image
- **Choice**: Configure `reqwest 0.13` with `rustls` (no OpenSSL dependency) and package `rust/Dockerfile` as a multi-stage build producing a stripped ThinLTO binary running on `gcr.io/distroless/cc-debian12:nonroot`.
- **Alternatives Considered**: `native-tls` (OpenSSL); `debian:bookworm-slim` runtime image; fully static musl target.
- **Rationale**: `rustls` + `gcr.io/distroless/cc-debian12:nonroot` avoids OpenSSL dynamic-linking drift, minimizes image footprint and CVE surface, includes standard CA roots for HTTPS index polling, and avoids musl allocator performance regressions on Tantivy/Tokio workloads.
- **Impact / Reversibility**: Build/packaging choice in `rust/Cargo.toml` and `rust/Dockerfile`.

### DEC-RS-012: Warning Hygiene & `cargo-clippy` Environment Availability
- **Choice**: The sandbox environment provides Debian-packaged `rustc 1.96.1` / `cargo 1.96.1` (`rustfmt` installed, `cargo-clippy` not installed in `/usr/bin` and no `rustup`). Verified zero compiler warnings strictly via `RUSTFLAGS="-D warnings" cargo check --all-targets` and ran `cargo fmt --check`.
- **Alternatives Considered**: Installing `clippy` globally outside the workspace (disallowed by sandbox/scope discipline).
- **Rationale**: Respects exclusive write scope (`rust/` only) and sandbox boundaries while enforcing zero-warning strict compilation across all library, binary, and integration test targets.
- **Impact / Reversibility**: Zero impact on runtime code; `cargo clippy --all-targets -- -D warnings` can be run directly in any CI environment with `clippy` installed.

---

## Key Divergences & Review Callouts

Both implementations pass 100% of the shared black-box conformance suite (`5/5` suites) and achieve `8/8` #1 canonical search hits on the 3,000-package benchmark, but they diverge in several concrete design areas worth reviewing before choosing a primary deployment target or unifying behavior:

1. **Search Query Semantics & Quality Weighting (`DEC-PY-003`/`004` vs. `DEC-RS-005`)**
   - **Python (SQLite FTS5)** uses `porter unicode61` stemming + prefix `*` matching (`>= 4` chars) + **AND-first, OR-fallback**, combined with a heavier multiplicative quality bonus (`1 + 0.12 * quality`) and hyperbolic commit-recency decay (`1 / (1 + days / 180)` anchored to max `last_commit_time`).
   - **Rust (Tantivy)** uses non-stemming `RosTextTokenizer` + **OR (`Occur::Should`) per-term `DisjunctionMaxQuery`** (`tie_breaker = 0.25`) with a strong `6.0x` name weight and gentler quality multiplier (`1.0 + 0.25*released + 0.12*ln(1+deps) + 0.06*ln(1+stars) + ...`) plus exponential decay (`0.15 * exp(-days / 365)` anchored to `distro.last_updated`).
   - **Visible effect in 3,000-package benchmark**: On `"nav2 planner"` and `"behavior tree navigation"`, Python returns tighter, high-precision subsets (`2` and `1` results), whereas Rust surfaces exact matches #1 with wide score gaps while filling slots #2–#5 with closely related `nav2_*` / `nav_msgs` siblings. On `"pointcloud laser scan"`, Rust ranks unreleased `pointcloud_to_laserscan` **#2** right behind `sensor_msgs`, while Python's heavier `released` + `dependants` quality bonus pushes synthetic released `lidar_suite_*_msgs` ahead of `pointcloud_to_laserscan`.

2. **Prebuilt Artifact Format & Size (`DEC-PY-002` vs. `DEC-RS-007`)**
   - **Python** writes a single SQLite + FTS5 database file (accepting either a file path or a directory for `--prebuilt-path`), weighing **21.676 MiB** on disk for 3,000 packages because FTS5 duplicates pre-tokenized text + uncompressed docs in SQLite pages.
   - **Rust** writes a directory (`manifest.json` + `snapshot.postcard.zst` + zero-doc-store `MmapDirectory` Tantivy indexes), weighing **1.123 MiB** for the exact same 3,000 packages (**19.30x smaller**) and booting straight from mmap'd segments. Note that Rust strictly requires `--prebuilt-path` to be a directory (not an existing regular file).

3. **ROS `package.xml` Parser Provenance & Fault Handling (`DEC-PY-009` vs. `DEC-RS-003`)**
   - **Python** delegates to the canonical upstream `catkin_pkg` library, guaranteeing automatic fidelity if future ROS REPs extend `package.xml` (e.g., format 4), and explicitly catches `InvalidPackage` to skip malformed individual packages with a warning rather than failing the whole distro.
   - **Rust** implements a custom streaming `quick-xml` REP-127/140/149 parser + recursive-descent condition evaluator (`677 LOC`), verified to 100% golden parity against `catkin_pkg` on all 5 fixture distros — eliminating the Python runtime dependency at the cost of maintaining parser parity if upstream `package.xml` specs evolve.

4. **YAML 1.1 vs. YAML 1.2 Scalar Strictness (`validation.py` vs. `DEC-RS-001`)**
   - **Python** uses PyYAML `CSafeLoader` (YAML 1.1, identical to `rosdistro`).
   - **Rust** uses `serde-saphyr 2.2` with `strict_booleans: true` and `leading_zero_numbers_as_strings: true` to prevent YAML 1.1 implicit type-coercion bugs (`yes`/`no`, leading-zero git refs) plus elevated alias-replay budgets (`50_000_000` events). Recommend verifying both against a live full-size `rosdistro#209` rolling extended cache once published upstream.

5. **Minor Standalone `--cache-dir` Inference Difference (`DEC-PY-006` vs. `DEC-RS-009`)**
   - When `--cache-dir` is used without `--index-url` (ignoring `index-v4.yaml` per contract §1.2), both infer `distribution_type = "ros1"` for closed historical ROS 1 distros (`boxturtle`..`noetic`).
   - **Divergence**: Python also infers `python_version = 2` for pre-Noetic ROS 1 distros (e.g., `melodic`, `kinetic`) and `distribution_status = "rolling"` for `rolling`, whereas Rust sets `python_version = Some(3)` and `distribution_status = None` for all standalone `--cache-dir` distros. Both behave identically for `noetic` and all ROS 2 distros; upstream V3 cache metadata (`V3_CACHE_WISHLIST.md` #2) will eliminate this heuristic entirely.

6. **Container Packaging & Healthcheck Strategy (`python/Dockerfile` vs. `DEC-RS-011`)**
   - **Python** builds a 2-stage `python:3.13-slim` container (`libyaml-0-2`, non-root `rosdistro` user) with an embedded Docker `HEALTHCHECK` using `urllib.request`.
   - **Rust** builds a 2-stage `rust:1-slim-bookworm` → `gcr.io/distroless/cc-debian12:nonroot` container shipping a single stripped **23.23 MiB** binary linking only `libc`/`libm`/`libgcc_s` (no OpenSSL, no shell, no embedded Docker `HEALTHCHECK`; designed for Kubernetes/Cloud Run HTTP probes against `/healthz` and `/readyz`).
   - **Review action**: Neither Dockerfile was executed with `docker build` inside the sandbox; verify both on the host machine before deploying (commands provided in `README.md` and `COMPARISON.md`).
