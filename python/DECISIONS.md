# Python Implementation Decision Log (`python/`)

This document records the non-obvious engineering decisions in the Python ROS Distro Format 3 Extended Cache MCP Server (`rosdistro-mcp`).

---

### DEC-PY-001: Official `mcp` SDK 2.x (`MCPServer`) Instead of Legacy `FastMCP` (`mcp<2`)
- **Choice**: Build on `mcp` 2.x's `MCPServer` (`from mcp.server.mcpserver import MCPServer`), registering all 13 tools with `structured_output=False` returning compact JSON `TextContent`, raising `ToolError` for MCP `isError=True`, raising `ResourceNotFoundError` for missing resources/docs, mounting `/healthz` and `/readyz` via `mcp.custom_route(...)`, and serving stateless Streamable HTTP via `mcp.streamable_http_app(streamable_http_path="/mcp", json_response=True, stateless_http=True)`.
- **Alternatives Considered**: Pinning `mcp<2` to use legacy `FastMCP`; manually wiring `mcp.server.lowlevel.Server` handlers and JSON Schemas by hand.
- **Rationale**: `MCPServer` gives native stateless Streamable HTTP, `stdio`, Pydantic argument schema generation, and clean `ToolError -> CallToolResult(is_error=True)` wire serialization without pinning deprecated v1 APIs.
- **Impact / Reversibility**: Contained in `src/rosdistro_mcp/server.py`; cleanly maintainable across `mcp` 2.x releases.

### DEC-PY-002: Single Self-Contained SQLite + FTS5 Snapshot File with File-or-Directory `--prebuilt-path`
- **Choice**: Compile ingested distributions into a single self-contained SQLite + FTS5 database (`index.<gen>.db` at runtime, or `--prebuilt-path` during `--prebuild`). Separate large documentation blobs (`readme`, `changelog`, `contributing`) into a dedicated `package_docs` table so `search_packages` and `get_package` never touch large doc pages. Build atomically via temp file (`PRAGMA synchronous = OFF`, `PRAGMA journal_mode = MEMORY`), finalize with `PRAGMA optimize` and `PRAGMA journal_mode = DELETE`, rename via `os.replace`, and serve read-only using `file:...?mode=ro&immutable=1` with `threading.local()` connections and 64 MiB `mmap_size`. For `--prebuilt-path`: if the target already exists as a directory, write/read `<dir>/index.db`; otherwise write/read a single SQLite file directly at `<target>`.
- **Alternatives Considered**: Always writing a directory containing `index.db` + sidecar JSON; leaving SQLite in WAL mode during read-only serving; keeping an all-in-memory Python dict + custom BM25 index.
- **Rationale**: `mode=ro&immutable=1` eliminates `-wal`/`-shm` sidecar files and lock contention across concurrent requests, minimizes Python heap RSS by letting the OS page cache back the read-only DB, delivers fast `--prebuilt-path` startup, and handles both file paths and directory paths transparently.
- **Impact / Reversibility**: Isolated inside `src/rosdistro_mcp/storage.py` behind the `SearchBackend` protocol (extended to schema v2 in `DEC-PY-012`).

### DEC-PY-003: Pre-Tokenized Identifier Columns + Safe Quoted AND-First / OR-Fallback FTS5 Queries
- **Choice**: Pre-tokenize all indexed text into space-separated normalized tokens that split `snake_case`, `kebab-case`, `/`, `.`, `::`, `CamelCase`, and letter/digit boundaries while retaining whole lowercase tokens and alphabetic prefixes before trailing digits (`PointCloud2` -> `pointcloud2 pointcloud point cloud 2`). Index into five FTS5 virtual tables (`packages_fts`, `repos_fts`, `interfaces_fts`, `plugins_fts`, `rosdeps_fts`) using `tokenize='porter unicode61'`. At query time, sanitize arbitrary user strings into double-quoted FTS5 terms grouped per query word (with prefix `*` on tokens >= 4 chars), run an AND-across-groups query first, and automatically fall back to OR if AND returns zero rows.
- **Alternatives Considered**: Forwarding raw query text to FTS5 `MATCH`; always running pure OR queries; compiling a custom C FTS5 tokenizer extension.
- **Rationale**: Completely prevents FTS5 syntax errors on arbitrary LLM queries (`c++`, `-flag`, `std_msgs/Header`, quotes, colons), maximizes precision on multi-term identifier queries (`PointCloud2 LaserScan`, `lidar slam`, `behavior tree navigation`) while preserving recall on broad queries via OR fallback, and requires zero custom C extensions.
- **Impact / Reversibility**: Isolated in `src/rosdistro_mcp/tokenizer.py` and `src/rosdistro_mcp/storage.py`.

### DEC-PY-004: Pluggable `SearchScorer` Protocol with Deterministic Snapshot-Relative Recency Decay
- **Choice**: Define `SearchScorer` and `SearchBackend` protocols (`src/rosdistro_mcp/scoring.py`) so future local-embedding / hybrid-RRF scorers can plug in without altering MCP tools or storage schemas. `RosQualityScorer` combines weighted FTS5 `bm25(...)` with exact-name, name-token-overlap, and tag boosts, multiplied by ROS quality signals (`released`, `log1p(dependants_count)`, `log1p(stars)`, `core_tier`, and commit recency `1 / (1 + days_old / 180)`), applying a `0.35x` multiplier for `is_deprecated == True`. Anchor recency calculation to the snapshot's deterministic `reference_time` (`max(last_commit_time)` across repos, or `built_at`) rather than wall-clock time.
- **Alternatives Considered**: Anchoring recency to `datetime.now(UTC)`; pure BM25 without ROS quality signals; shipping ONNX embedding weights upfront.
- **Rationale**: Snapshot-relative `reference_time` ensures deterministic, reproducible search rankings on offline fixtures and archived caches, while strongly favoring active, released, well-adopted ROS packages over deprecated or noisy packages.
- **Impact / Reversibility**: Tuning weights or swapping scorers requires editing only `src/rosdistro_mcp/scoring.py`.

### DEC-PY-005: Transactional Staged Refresh State & Graceful Snapshot Rotation
- **Choice**: During `CacheSourceLoader.load_all()`, fetch `index-v4.yaml` and every selected distro cache (always polling distro cache URLs with `If-None-Match`/`If-Modified-Since` even if `index-v4.yaml` returns `304 Not Modified`), staging updated ETags, `Last-Modified`, mtime, SHA-256, and ingested `DistroData` in temporary dicts. Commit staged state ONLY after every selected distro passes strict Draft 2020-12 schema validation. On valid change, compile `index.<gen>.db` inside `asyncio.to_thread(...)`, atomically swap the active `SQLiteQueryStore` reference under an `RLock`, and retain one retired generation briefly before closing older DB handles and unlinking superseded temp files.
- **Alternatives Considered**: Mutating cached ETags per-distro before all distros validate; mutating a single SQLite file in place; polling on the asyncio event loop.
- **Rationale**: Ensures a corrupt cache's ETag is never committed (so upstream recovery succeeds automatically on the next poll), avoids blocking ASGI request handling during reloads, and protects in-flight queries from encountering closed SQLite connections during swaps.
- **Impact / Reversibility**: Contained in `src/rosdistro_mcp/loader.py` and `src/rosdistro_mcp/state.py`.

### DEC-PY-006: Standalone `--cache-dir` Distro Type Inference Fallback Without Reading `index-v4.yaml`
- **Choice**: Honor contract §1.2 strictly by ignoring `index-v4.yaml` during `--cache-dir` discovery. Prefer top-level self-describing fields in the Format 3 cache JSON (`distribution_type`, `distribution_status`, `python_version`), falling back to `index-v4.yaml` metadata (in Index Mode) and then to the closed historical ROS 1 set (`boxturtle` .. `noetic`) with Python 2 for pre-Noetic ROS 1 distros (else `3`) and `"rolling"` status for `rolling`.
- **Alternatives Considered**: Opportunistically reading a sibling `index-v4.yaml` inside `--cache-dir`; assuming all `--cache-dir` caches are ROS 2.
- **Rationale**: Preserves exact REP-149 `ROS_VERSION`/`ROS_PYTHON_VERSION` condition evaluation and ROS 1 `/api/<pkg>/html/` vs. ROS 2 `/p/<pkg>/` `docs_uri` synthesis even if a custom Format 3 cache omits the optional top-level metadata fields.
- **Impact / Reversibility**: Contained in `src/rosdistro_mcp/config.py` and `src/rosdistro_mcp/ingestion.py`.

### DEC-PY-007: Colocated Shape A Repository Ingestion, Cross-Repo Moved-Package Merging & Failed-Only Repos
- **Choice**: Ingest `repositories.<repo>.{distribution, metadata, packages, source_failure, release_failures}` directly per `rosdistro#221`/`#223`. Pre-scan repositories so cross-repo moved/split packages (where `source` lives in `repo_b` and `release` lives in `repo_a`) keep `repo_b` as canonical owner while merging missing release fallback fields (`package.xml`, `README.md`, `CHANGELOG.rst`), release metadata, and cross-repo `release_failure`, normalize `source_failure` and `release_failures` optional fields to `null`, and synthesize `RepoRecord` entries for repositories that carry only `source_failure` or `release_failures`.
- **Alternatives Considered**: Keeping legacy split-layout ingestion (`distribution_file`, `release_resources`, `source_repo_resources`, `failed_source_repos`) alongside Shape A.
- **Rationale**: Cleanly matches `rosdistro_cache_3.schema.json` with deterministic cross-repo precedence and zero split-schema compatibility shims.
- **Impact / Reversibility**: Contained in `src/rosdistro_mcp/ingestion.py`.

### DEC-PY-008: Strict `stderr`-Only Logging Re-Applied Post-`MCPServer` Init & Uvicorn Access Log Disabled
- **Choice**: Re-apply `logging.basicConfig(..., stream=sys.stderr, force=True)` immediately after `MCPServer(...)` initialization (since `MCPServer.__init__` invokes `mcp`'s internal `configure_logging`), and run Uvicorn with `access_log=False` and `log_level="warning"`.
- **Alternatives Considered**: Relying on `mcp`'s default logging setup; keeping per-request Uvicorn access logs enabled.
- **Rationale**: Guarantees zero accidental `stdout` writes in `--transport stdio` mode regardless of environment packages, and removes per-request stderr formatting overhead on HTTP workloads.
- **Impact / Reversibility**: Trivial configuration in `src/rosdistro_mcp/server.py` and `src/rosdistro_mcp/cli.py`.

### DEC-PY-009: Per-Package `package.xml` Resilience Inside Strictly Schema-Validated Caches
- **Choice**: Fail fast on any Draft 2020-12 JSON Schema, gzip, or JSON parse error, while logging a warning to `stderr` and skipping an individual package if its embedded `package.xml` string raises `catkin_pkg.package.InvalidPackage`.
- **Alternatives Considered**: Aborting ingestion of an entire distribution if a single upstream package has a malformed `package.xml` (e.g. non-compliant email string).
- **Rationale**: Preserves strict Format 3 cache contract enforcement while matching `rosdistro`/`rosindex` resilience to occasional upstream `package.xml` metadata typos in live distributions.
- **Impact / Reversibility**: Isolated `try/except InvalidPackage` guard in `src/rosdistro_mcp/ingestion.py`.

### DEC-PY-010: Full-Set Scoring Prior to Stateless Offset Slicing & Lazy Page Materialization
- **Choice**: Score and deterministically sort all matching candidates for a distro (`search_packages`, `search_repos`, `search_interfaces`, `search_plugins`, `search_system_dependencies`) or full BFS graph (`get_package_dependencies`) before applying `[offset : offset + limit]` slicing, without any premature SQLite/FTS5 `LIMIT` cap, and materialize JSON response payloads only for the returned slice.
- **Alternatives Considered**: Pushing a capped SQL `LIMIT` into FTS5 queries; stateful server-side cursor tokens.
- **Rationale**: Keeps the HTTP transport 100% stateless, guarantees exact `total_matches` / `total_ros` / `total_dependants`, ensures zero duplicates or gaps when paging through deep offsets, and preserves low per-query latency via lazy JSON deserialization on non-page rows.
- **Impact / Reversibility**: Contained in `src/rosdistro_mcp/storage.py`.

### DEC-PY-011: Stdlib Gzip Decompression, Magic-Byte HTTP Detection & Verbatim Native `anyOf` Schema Validation
- **Choice**: Decode Format 3 `.json` and `.json.gz` payloads strictly using Python stdlib `gzip` (zero external compression dependencies), explicitly rejecting Zstandard magic bytes (`\x28\xb5\x2f\xfd`) and YAML caches while retaining `PyYAML` `CSafeLoader` solely for `index-v4.yaml`. Auto-detect HTTP gzip by `\x1f\x8b` magic bytes to tolerate CDNs that set `Content-Encoding: gzip` transparently. Compile the verbatim upstream Draft 2020-12 schema directly (upstream `rosdistro#222` replaced all 8 nullable `oneOf` properties with `anyOf`, removing the earlier compile-time schema rewriter), and unwrap nullable error wrappers to report the specific leaf JSONPath.
- **Alternatives Considered**: Keeping external `zstandard` dependency for older Format 3 drafts; retaining the redundant compile-time `oneOf`->`anyOf` rewriter after upstream `rosdistro#222` landed.
- **Rationale**: Eliminates the external `zstandard` runtime dependency, enforces the clean break to Format 3 JSON+gzip (`rosdistro#221`), and compiles the verbatim upstream schema with native `anyOf` short-circuiting.
- **Impact / Reversibility**: Isolated in `src/rosdistro_mcp/validation.py` and `src/rosdistro_mcp/loader.py`.

### DEC-PY-012: SQLite Schema v3 with Separate Blob Tables for Interface Definitions, Launch Summaries, and Rosdep Raw Rules
- **Choice**: Use `INDEX_SCHEMA_VERSION = "3"` (`PREBUILT_FORMAT_VERSION = 3`, adding `release_failure_count`, `release_failures_json`, and `release_failure_json` columns per `rosdistro#223`). Store large payloads (`interface_contents.definition`, `interface_contents.launch_summary_json`, `rosdep_raw.raw_json`) in dedicated sidecar tables separate from summary rows (`interfaces`, `rosdeps`), and maintain dedicated FTS5 virtual tables `plugins_fts` and `rosdeps_fts` plus enriched `content_tokens` in `interfaces_fts` and `packages_fts` (capped per-package at `16,000` chars).
- **Alternatives Considered**: Storing interface definitions and launch summary JSON inline on `interfaces`; searching plugins and rosdeps with SQL `LIKE` scans.
- **Rationale**: Keeps `search_interfaces(include_content=False)`, `get_package`, and `search_system_dependencies` hot paths completely free of large blob I/O, lazily hydrating `interface_contents` only for the returned page when `include_content=True` or on `get_interface_details`, while giving sub-10ms BM25 search across interface fields, launch args/nodes, plugin classes, and OS package names.
- **Impact / Reversibility**: Internal SQLite schema versioned via `meta.schema_version = "3"`.

### DEC-PY-013: Stdlib `xml.etree.ElementTree` Pluginlib Parser with Per-File Resilience
- **Choice**: Parse `plugin_definitions` XML strings using stdlib `xml.etree.ElementTree` supporting both root `<library>` and `<class_libraries><library>`, defaulting missing/empty `<class name>` to `type`, collapsing `<description>` whitespace, sorting by `(xml_path, base_class_type, name, type)`, and logging a warning + skipping individual malformed XML files rather than failing entire distro ingestion.
- **Alternatives Considered**: Adding an external `lxml` dependency; aborting entire distro startup on one upstream malformed plugin XML.
- **Rationale**: Zero extra native dependency, 100% deterministic parity with `shared/fixtures/golden_expected.json` and Rust `quick-xml`, and consistent with `DEC-PY-009`'s resilience for embedded XML strings inside strictly schema-validated caches.
- **Impact / Reversibility**: Self-contained helper `parse_plugin_definitions` in `src/rosdistro_mcp/ingestion.py`.

### DEC-PY-014: Strict Shape A Metadata Rules (Bare `truncation`, Required `generated_at`, No Legacy Shims)
- **Choice**: Read bare `truncation` maps (`metadata.truncation.{readme, contributing}` and `{source,release}.truncation.{"README.md", "CHANGELOG.rst"}`) with zero legacy truncation sentinel regexes; require non-empty top-level `generated_at` for `list_distros.last_updated`; read `ignored`/`rosindex_ignore` without legacy underscore prefixes; read interface path lists strictly from `source` package resources; and prefer explicit `metadata.readme_filename` / `metadata.contributing_filename` before falling back to RST heuristics.
- **Alternatives Considered**: Keeping fallback scanners for missing `generated_at`, `_ignored`/`_rosindex_ignore` shims, and release-side interface path fallbacks from pre-`#221` drafts.
- **Rationale**: Keeps ingestion aligned cleanly with the `rosdistro#221` Shape A schema and eliminates dead compatibility branches.
- **Impact / Reversibility**: Contained in `src/rosdistro_mcp/ingestion.py` and `src/rosdistro_mcp/urls.py`.

### DEC-PY-015: Static Template MIME Type on `ros://distro/{distro}/package/{pkg}/interface/{kind}/{name}` in `mcp` 2.x
- **Choice**: Register resource template `ros://distro/{distro}/package/{pkg}/interface/{kind}/{name}` with `mime_type="text/plain"`, returning raw `.msg`/`.srv`/`.action` definition text or serialized `launch_summary` JSON string, and raising `ResourceNotFoundError` when the interface or its cached definition/summary is absent.
- **Alternatives Considered**: Forking `MCPServer._resource_manager` to dynamically override per-URI MIME types on a single template.
- **Rationale**: `@mcp.resource` templates take a single static `mime_type` and require handlers to return `str | bytes`. Returning raw text for `.msg`/`.srv`/`.action` and compact JSON text for `launch` satisfies MCP clients and conformance checks cleanly without monkey-patching SDK internals.
- **Impact / Reversibility**: Single decorator in `src/rosdistro_mcp/server.py`; easily upgraded if a future `mcp` 2.x release allows returning `ReadResourceContents` directly from template functions.

### DEC-PY-016: Defensive Type Guards for Simplified Static Schema Scanner Fields (`extended_cache_refactor` @ `4d5bf7c3`)
- **Choice**: Bundle the simplified static `rosdistro_cache_3.schema.json` verbatim (`DEC-M0-010`) and enforce runtime type guards (`_as_nonempty_str`, `_as_str_list`, `_as_str_dict`, `_as_dict`, and guarded `launch_summaries` field extraction in `ingestion.py` and `storage.py`) on all scanner-owned keys (`README.md`, `CHANGELOG.rst`, `readme`, `readme_filename`, `contributing`, `contributing_filename`, `*_files`, `*_definitions`, `plugin_definitions`, `launch_summaries`).
- **Alternatives Considered**: Relying on `ResourceRegistry.build_json_schema()` to enforce inner scanner schemas at validation time.
- **Rationale**: Under the simplified static schema, scanner-owned keys are validated only by `additionalProperties`, so bare `dict(...)`/`list(...)`/`summary["format"]` access could raise runtime errors on partial or non-standard scanner payloads. Defensive helpers guarantee crash-free ingestion and parity with Rust.
- **Impact / Reversibility**: Contained in `src/rosdistro_mcp/ingestion.py` and `src/rosdistro_mcp/storage.py`.
