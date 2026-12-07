# Python Implementation Decision Log (`python/`)

This document records every non-obvious autonomous engineering decision made while implementing the Python ROS Distro V3 Extended Cache MCP Server (`rosdistro-mcp`).

---

### DEC-PY-001: Official `mcp` SDK 2.x (`MCPServer`) Instead of Legacy `FastMCP` (`mcp<2`)
- **Choice**: Build on `mcp==2.3.0`'s `MCPServer` (`from mcp.server.mcpserver import MCPServer`), registering all 9 tools with `structured_output=False` returning compact JSON `TextContent`, raising `ToolError` for MCP `isError=True`, raising `ResourceNotFoundError` for missing resources/docs, mounting `/healthz` and `/readyz` via `mcp.custom_route(...)`, and serving stateless Streamable HTTP via `mcp.streamable_http_app(streamable_http_path="/mcp", json_response=True, stateless_http=True)`.
- **Alternatives Considered**: Pinning `mcp<2` to use legacy `FastMCP`; manually wiring `mcp.server.lowlevel.Server` handlers and JSON Schemas by hand.
- **Rationale**: `mcp 2.3.0` is the current PyPI SDK (and matches the conformance harness client). `MCPServer` gives native stateless Streamable HTTP, `stdio`, Pydantic argument schema generation, and clean `ToolError -> CallToolResult(is_error=True)` wire serialization without pinning deprecated v1 APIs.
- **Impact / Reversibility**: Contained in `src/rosdistro_mcp/server.py`; cleanly maintainable across `mcp` 2.x releases.

### DEC-PY-002: Single Self-Contained SQLite + FTS5 Snapshot File with File-or-Directory `--prebuilt-path`
- **Choice**: Compile ingested distributions into a single self-contained SQLite + FTS5 database (`index.<gen>.db` at runtime, or `--prebuilt-path` during `--prebuild`). Separate large documentation blobs (`readme`, `changelog`, `contributing`) into a dedicated `package_docs` table so `search_packages` and `get_package` never touch large doc pages. Build atomically via temp file (`PRAGMA synchronous = OFF`, `PRAGMA journal_mode = MEMORY`), finalize with `PRAGMA optimize` and `PRAGMA journal_mode = DELETE`, rename via `os.replace`, and serve read-only using `file:...?mode=ro&immutable=1` with `threading.local()` connections and 64 MiB `mmap_size`. For `--prebuilt-path`: if the target already exists as a directory, write/read `<dir>/index.db`; otherwise write/read a single SQLite file directly at `<target>`.
- **Alternatives Considered**: Always writing a directory containing `index.db` + sidecar JSON; leaving SQLite in WAL mode during read-only serving; keeping an all-in-memory Python dict + custom BM25 index.
- **Rationale**: `mode=ro&immutable=1` eliminates `-wal`/`-shm` sidecar files and lock contention across concurrent requests, minimizes Python heap RSS by letting the OS page cache back the read-only DB, delivers instant `--prebuilt-path` startup, and handles both file paths (e.g. `index.db` or conformance `index_artifact`) and directory paths transparently.
- **Impact / Reversibility**: Isolated inside `src/rosdistro_mcp/storage.py` behind the `SearchBackend` protocol.

### DEC-PY-003: Pre-Tokenized Identifier Columns + Safe Quoted AND-First / OR-Fallback FTS5 Queries
- **Choice**: Pre-tokenize all indexed text into space-separated normalized tokens that split `snake_case`, `kebab-case`, `/`, `.`, `CamelCase`, and letter/digit boundaries while retaining whole lowercase tokens and alphabetic prefixes before trailing digits (`PointCloud2` -> `pointcloud2 pointcloud point cloud 2`). Index into three FTS5 virtual tables (`packages_fts`, `repos_fts`, `interfaces_fts`) using `tokenize='porter unicode61'`. At query time, sanitize arbitrary user strings into double-quoted FTS5 terms grouped per query word (with prefix `*` on tokens >= 4 chars), run an AND-across-groups query first, and automatically fall back to OR if AND returns zero rows.
- **Alternatives Considered**: Forwarding raw query text to FTS5 `MATCH`; always running pure OR queries; compiling a custom C FTS5 tokenizer extension.
- **Rationale**: Completely prevents FTS5 syntax errors on arbitrary LLM queries (`c++`, `-flag`, `std_msgs/Header`, quotes, colons), maximizes precision on multi-term identifier queries (`PointCloud2 LaserScan`, `lidar slam`, `behavior tree navigation`) while preserving recall on broad queries via OR fallback, and requires zero custom C extensions.
- **Impact / Reversibility**: Isolated in `src/rosdistro_mcp/tokenizer.py` and `src/rosdistro_mcp/storage.py`.

### DEC-PY-004: Pluggable `SearchScorer` Protocol with Deterministic Snapshot-Relative Recency Decay
- **Choice**: Define `SearchScorer` and `SearchBackend` protocols (`src/rosdistro_mcp/scoring.py`) so future local-embedding / hybrid-RRF scorers can plug in without altering MCP tools or storage schemas. `RosQualityScorer` combines weighted FTS5 `bm25(...)` with exact-name, name-token-overlap, and tag boosts, multiplied by ROS quality signals (`released`, `log1p(dependants_count)`, `log1p(stars)`, `core_tier`, and commit recency `1 / (1 + days_old / 180)`), applying a `0.35x` multiplier for `is_deprecated == True`. Anchor recency calculation to the snapshot's deterministic `reference_time` (`max(last_commit_time)` across repos, or `built_at`) rather than wall-clock time.
- **Alternatives Considered**: Anchoring recency to `datetime.now(UTC)`; pure BM25 without ROS quality signals; shipping ONNX embedding weights in v1.
- **Rationale**: Snapshot-relative `reference_time` ensures deterministic, reproducible search rankings on offline fixtures and archived caches (even those dated in the past or future), while strongly favoring active, released, well-adopted ROS packages over deprecated or noisy packages.
- **Impact / Reversibility**: Tuning weights or swapping scorers requires editing only `src/rosdistro_mcp/scoring.py`.

### DEC-PY-005: Transactional Staged Refresh State & Graceful Snapshot Rotation
- **Choice**: During `CacheSourceLoader.load_all()`, fetch `index-v4.yaml` and every selected distro cache (always polling distro cache URLs with `If-None-Match`/`If-Modified-Since` even if `index-v4.yaml` returns `304 Not Modified`), staging updated ETags, `Last-Modified`, mtime, SHA-256, and ingested `DistroData` in temporary dicts. Commit staged state ONLY after every selected distro passes strict Draft 2020-12 schema validation. On valid change, compile `index.<gen>.db` inside `asyncio.to_thread(...)`, atomically swap the active `SQLiteQueryStore` reference under an `RLock`, and retain one retired generation briefly before closing older DB handles and unlinking superseded temp files.
- **Alternatives Considered**: Mutating cached ETags per-distro before all distros validate; mutating a single SQLite file in place; polling on the asyncio event loop.
- **Rationale**: Ensures a corrupt cache's ETag is never committed (so upstream recovery succeeds automatically on the next poll), avoids blocking ASGI request handling during reloads, and protects in-flight queries from encountering closed SQLite connections during swaps.
- **Impact / Reversibility**: Contained in `src/rosdistro_mcp/loader.py` and `src/rosdistro_mcp/state.py`.

### DEC-PY-006: Standalone `--cache-dir` Distro Type Inference Without Reading `index-v4.yaml`
- **Choice**: Honor contract §1.2 strictly by ignoring `index-v4.yaml` during `--cache-dir` discovery. When `distribution_type` and `python_version` are not supplied by an index, infer `distribution_type = "ros1"` if the distro name is in the closed historical ROS 1 set (`boxturtle` .. `noetic`), else `"ros2"`, and infer `python_version = 2` for pre-Noetic ROS 1 distros, else `3`.
- **Alternatives Considered**: Opportunistically reading a sibling `index-v4.yaml` inside `--cache-dir`; assuming all `--cache-dir` caches are ROS 2.
- **Rationale**: Because ROS 1 is end-of-life with a finite set of distro names, this preserves exact REP-149 `ROS_VERSION`/`ROS_PYTHON_VERSION` condition evaluation and ROS 1 `/api/<pkg>/html/` vs ROS 2 `/p/<pkg>/` `docs_uri` synthesis in standalone `--cache-dir` mode without violating §1.2.
- **Impact / Reversibility**: Single helper in `src/rosdistro_mcp/config.py`; obviated if upstream V3 caches adopt self-describing distro metadata (see `WISHLIST_NOTES.md`).

### DEC-PY-007: General `distribution_file` Array Merging, Parsed `<name>` Canonicalization, and `failed_source_repos`-Only Repos
- **Choice**: Support `distribution_file` as either an object or an array of objects (matching `rosdistro_cache_3.schema.json`), derive each package's canonical name from `package.xml` `<name>` rather than the `source_repo_resources` dictionary key (which can be `""` for root packages), and synthesize `RepoRecord` entries for repositories that appear solely in `failed_source_repos`.
- **Alternatives Considered**: Assuming `distribution_file` is always a single object; keying packages strictly by `source_repo_resources` dict key.
- **Rationale**: Handles real multi-file ROS distributions, root-keyed `source_repo_resources` entries (such as the conformance hot-reload fixture), and failed-only repo lookups cleanly.
- **Impact / Reversibility**: Purely additive handling in `src/rosdistro_mcp/ingestion.py`.

### DEC-PY-008: Strict `stderr`-Only Logging Re-Applied Post-`MCPServer` Init & Uvicorn Access Log Disabled
- **Choice**: Re-apply `logging.basicConfig(..., stream=sys.stderr, force=True)` immediately after `MCPServer(...)` initialization (since `MCPServer.__init__` invokes `mcp`'s internal `configure_logging`), and run Uvicorn with `access_log=False` and `log_level="warning"`.
- **Alternatives Considered**: Relying on `mcp`'s default logging setup; keeping per-request Uvicorn access logs enabled.
- **Rationale**: Guarantees zero accidental `stdout` writes in `--transport stdio` mode regardless of environment packages, and removes per-request stderr formatting overhead on HTTP workloads.
- **Impact / Reversibility**: Trivial configuration in `src/rosdistro_mcp/server.py` and `src/rosdistro_mcp/cli.py`.

### DEC-PY-009: Per-Package `package.xml` Resilience Inside Strictly Schema-Validated Caches
- **Choice**: Fail fast on any Draft 2020-12 JSON Schema, gzip, or YAML error, while logging a warning to `stderr` and skipping an individual package if its embedded `package.xml` string raises `catkin_pkg.package.InvalidPackage`.
- **Alternatives Considered**: Aborting ingestion of an entire distribution if a single upstream package has a malformed `package.xml` (e.g. non-compliant email string).
- **Rationale**: Preserves strict V3 cache contract enforcement while matching `rosdistro`/`rosindex` resilience to occasional upstream `package.xml` metadata typos in live distributions.
- **Impact / Reversibility**: Isolated `try/except InvalidPackage` guard in `src/rosdistro_mcp/ingestion.py`.

### DEC-PY-010: Full-Set Scoring Prior to Stateless Offset Slicing & Lazy Page Materialization
- **Choice**: Score and deterministically sort all matching candidates for a distro (`search_packages`, `search_repos`, `search_interfaces`, `search_plugins`, `search_system_dependencies`) or full BFS graph (`get_package_dependencies`) before applying `[offset : offset + limit]` slicing, without any premature SQLite/FTS5 `LIMIT` cap, and materialize JSON response payloads only for the returned slice.
- **Alternatives Considered**: Pushing a capped SQL `LIMIT` into FTS5 queries; stateful server-side cursor tokens.
- **Rationale**: Keeps the HTTP transport 100% stateless, guarantees exact `total_matches` / `total_ros` / `total_dependants`, ensures zero duplicates or gaps when paging through deep offsets (`0..100`, `100..200`, `300+`), and preserves low per-query latency via lazy JSON deserialization on non-page rows.
- **Impact / Reversibility**: Contained in `src/rosdistro_mcp/storage.py`.

### DEC-PY-011: Dual-Path Zstandard Decompression (`compression.zstd` on Python 3.14+ / `zstandard` on < 3.14) with 128+ MiB Window Limit
- **Choice**: Prefer Python 3.14+ stdlib `compression.zstd` (`window_log_max=27`), falling back to `zstandard` (`max_window_size = 1 << 28` via `stream_reader`) on Python 3.11–3.13 (`zstandard>=0.22.0; python_version < '3.14'`). Strictly reject gzip magic bytes (`\x1f\x8b`) and `.yaml`/`.yaml.gz` Format 3 caches while retaining `PyYAML` `CSafeLoader` solely for `index-v4.yaml`.
- **Alternatives Considered**: Requiring `zstandard` unconditionally on all Python versions; attempting transparent fallback to YAML Format 3 caches.
- **Rationale**: Supports upstream `rosdistro` `--long=27` (128 MiB window) zstd frames cleanly on both current Python 3.13 and future Python 3.14+, uses `stream_reader` to handle zstd frames with or without content-size headers, and enforces the clean break to Format 3 JSON+zstd.
- **Impact / Reversibility**: Isolated in `src/rosdistro_mcp/validation.py` and `pyproject.toml`.

### DEC-PY-012: SQLite Schema v2 with Separate Blob Tables for Interface Definitions, Launch Summaries, and Rosdep Raw Rules
- **Choice**: Bump `INDEX_SCHEMA_VERSION` to `"2"`. Store large payloads (`interface_contents.definition`, `interface_contents.launch_summary_json`, `rosdep_raw.raw_json`) in dedicated sidecar tables separate from summary rows (`interfaces`, `rosdeps`), and add dedicated FTS5 virtual tables `plugins_fts` and `rosdeps_fts` plus enriched `content_tokens` in `interfaces_fts` and `packages_fts` (capped per-package at `16,000` chars).
- **Alternatives Considered**: Storing interface definitions and launch summary JSON inline on `interfaces`; searching plugins and rosdeps with SQL `LIKE` scans.
- **Rationale**: Keeps `search_interfaces(include_content=False)`, `get_package`, and `search_system_dependencies` hot paths completely free of large blob I/O, lazily hydrating `interface_contents` only for the returned page when `include_content=True` or on `get_interface_details`, while giving sub-10ms BM25 search across interface fields, launch args/nodes, plugin classes, and OS package names.
- **Impact / Reversibility**: Internal SQLite schema versioned via `meta.schema_version = "2"`.

### DEC-PY-013: Stdlib `xml.etree.ElementTree` Pluginlib Parser with Per-File Resilience
- **Choice**: Parse `plugin_definitions` XML strings using stdlib `xml.etree.ElementTree` supporting both root `<library>` and `<class_libraries><library>`, defaulting missing/empty `<class name>` to `type`, collapsing `<description>` whitespace, sorting by `(xml_path, base_class_type, name, type)`, and logging a warning + skipping individual malformed XML files rather than failing entire distro ingestion.
- **Alternatives Considered**: Adding an external `lxml` dependency; aborting entire distro startup on one upstream malformed plugin XML.
- **Rationale**: Zero extra native dependency, 100% deterministic parity with `shared/fixtures/golden_expected.json` and Rust `quick-xml`, and consistent with `DEC-PY-009`'s resilience for embedded XML strings inside strictly schema-validated caches.
- **Impact / Reversibility**: Self-contained helper `parse_plugin_definitions` in `src/rosdistro_mcp/ingestion.py`.

### DEC-PY-014: Structured `_truncation` Metadata Only & Self-Describing Distro Metadata Priority
- **Choice**: Remove the legacy `"Truncated content at N of M lines"` regex sentinel completely and read structured `_truncation` maps (distinguishing package keys `"README.md"`/`"CHANGELOG.rst"` from repo keys `"_readme"`/`"_contributing"`). Resolve `distribution_type`, `distribution_status`, and `python_version` in priority order: Format 3 cache JSON top-level fields -> `index-v4.yaml` metadata -> closed ROS 1 set heuristic.
- **Alternatives Considered**: Dual-mode regex + `_truncation` fallback; letting `index-v4.yaml` override cache JSON metadata.
- **Rationale**: Eliminates false-positive truncation flags when documentation text contains literal truncation phrases, exposes exact `kept_lines`/`total_lines`, and makes standalone `--cache-dir` mode self-describing (e.g. `noetic` ROS 1 `docs_uri` without relying on heuristics when cache JSON declares `distribution_type`).
- **Impact / Reversibility**: Contained in `src/rosdistro_mcp/ingestion.py` and `src/rosdistro_mcp/loader.py`.

### DEC-PY-015: Static Template MIME Type on `ros://distro/{distro}/package/{pkg}/interface/{kind}/{name}` in `mcp 2.3.0`
- **Choice**: Register resource template `ros://distro/{distro}/package/{pkg}/interface/{kind}/{name}` with `mime_type="text/plain"`, returning raw `.msg`/`.srv`/`.action` definition text or serialized `launch_summary` JSON string, and raising `ResourceNotFoundError` when the interface or its cached definition/summary is absent.
- **Alternatives Considered**: Forking `MCPServer._resource_manager` to dynamically override per-URI MIME types on a single template.
- **Rationale**: In `mcp 2.3.0`, `@mcp.resource` templates take a single static `mime_type` and require handlers to return `str | bytes`. Returning raw text for `.msg`/`.srv`/`.action` and compact JSON text for `launch` satisfies all MCP clients and conformance checks cleanly without monkey-patching SDK internals.
- **Impact / Reversibility**: Single decorator in `src/rosdistro_mcp/server.py`; easily upgraded if a future `mcp` 2.x release allows returning `ReadResourceContents` directly from template functions.
