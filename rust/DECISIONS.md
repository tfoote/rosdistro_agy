# Rust Implementation Decision Log

This log records every non-obvious autonomous engineering decision made while building the Rust implementation of the ROS Distro V3 Extended Cache MCP Server (`rust/`) against `shared/mcp_contract.md` and `shared/rosdistro_cache_3.schema.json`.

---

### DEC-RS-001: YAML Parsing & Anchor/Alias Resolution with `serde-saphyr` 2.2
- **Choice**: Use `serde-saphyr` (`2.2`, features `["deserialize", "huge_documents"]`) configured with `budget: None`, elevated `AliasLimits` (`max_total_replayed_events: 50_000_000`, `max_replay_stack_depth: 128`, `max_alias_expansions_per_anchor: usize::MAX`), `DuplicateKeyPolicy::LastWins`, `MergeKeyPolicy::Merge`, `strict_booleans: true`, and `leading_zero_numbers_as_strings: true`.
- **Alternatives Considered**: `yaml-rust2` (manual AST-to-JSON tree conversion); `serde_yaml_ng` (fork of deprecated `serde_yaml`); `serde-saphyr 3.0.0-rc.1` (prerelease).
- **Rationale**: `serde-saphyr 2.2` is stable, panic-free, actively maintained, directly deserializes YAML `&idNNN`/`*idNNN` anchors/aliases into `serde_json::Value`, and verified 100% clean resolution against `rolling-extended-cache.yaml` and the 3,000-package scaled fixtures. Enabling `strict_booleans` and `leading_zero_numbers_as_strings` prevents YAML 1.1 implicit coercion hazards (`yes`/`no`/`on`/`off` or leading-zero git refs/versions becoming booleans/octals) while still matching `rosdistro`'s actual data types.
- **Impact / Reversibility**: Encapsulated inside `src/yaml_parse.rs`; swappable without touching any other module.

---

### DEC-RS-002: Strictly Offline Draft 2020-12 JSON Schema Validation (`jsonschema` 0.64)
- **Choice**: Use `jsonschema = { version = "0.64", default-features = false }` compiled with `Draft::Draft202012`, embedding a verbatim copy of `shared/rosdistro_cache_3.schema.json` in `rust/schemas/rosdistro_cache_3.schema.json` via `include_str!` (overridable via `--schema-path`). Validate the parsed `serde_json::Value` before typed catalog extraction.
- **Alternatives Considered**: Enabling `jsonschema`'s default features (`resolve-http`, `resolve-file`); validating via custom Rust structs alone.
- **Rationale**: Disabling default features removes any possibility of runtime network schema fetching (guaranteeing 100% offline execution) and eliminates redundant HTTP/TLS dependencies inside the validator, while Draft 2020-12 enforces `additionalProperties: false`, `patternProperties`, and `$defs` rules identically to Python's `Draft202012Validator`.
- **Impact / Reversibility**: Isolated in `src/schema.rs`; schema updates only require refreshing `rust/schemas/rosdistro_cache_3.schema.json` or passing `--schema-path`.

---

### DEC-RS-003: Native `quick-xml` 0.42 REP-127/140/149 `package.xml` Parser & Condition Evaluator
- **Choice**: Implement a zero-copy streaming `quick-xml 0.42` parser in `src/package_xml.rs` paired with a dedicated recursive-descent lexer/parser for REP-149 `condition="..."` expressions (`$VAR`, `==`, `!=`, `<`, `<=`, `>`, `>=`, `and`, `or`, parentheses, single/double-quoted and unquoted literals, undefined variables evaluating to `""`). Handle format 1 `<run_depend>` expansion to both `build_export_depend` and `exec_depend`, format 2 `<depend>`, format 3 conditions on dependencies and `<export>` children, `Event::GeneralRef` XML entity/char-ref decoding, nested XHTML inside `<description>`, and empty `<deprecated/>`.
- **Alternatives Considered**: `roxmltree` DOM parser; `serde`-based XML deserialization (`quick-xml` serde feature).
- **Rationale**: Streaming `quick-xml` handles mixed content in `<description>`, duplicate tags in document order (`<license>`, `<maintainer>`, `<export>/*[@plugin]`), and REP-149 conditional filtering with minimal allocations and 100% field-by-field parity against `catkin_pkg` in `shared/fixtures/golden_expected.json`.
- **Impact / Reversibility**: Self-contained in `src/package_xml.rs` with dedicated unit & golden parity tests.

---

### DEC-RS-004: Official `rmcp` 3.12 SDK Direct `ServerHandler` + Stateless Streamable HTTP & Non-Blocking `stdio_pipes`
- **Choice**: Implement `rmcp::ServerHandler` directly on `RosDistroMcpServer` (`src/mcp.rs`) with `schemars 1.2` tool input schemas. Serve `/mcp` via `rmcp::transport::streamable_http_server::StreamableHttpService` backed by `NeverSessionManager` with `legacy_session_mode: false` and `json_response: true`. Configure `allowed_hosts` adaptively: keep loopback DNS-rebinding protection for `127.0.0.1`/`localhost`/`::1`, add `--host` for explicit non-loopback binds, and disable `Host` allowlisting when binding to `0.0.0.0`/`::` behind container ingress/reverse proxies. For `--transport stdio`, use `rmcp::transport::io::stdio_pipes()` and direct all `tracing_subscriber` output strictly to `std::io::stderr`.
- **Alternatives Considered**: Using `#[tool_router]`/`#[prompt_router]` proc macros; stateful `LocalSessionManager`; blocking `tokio::io::stdin/stdout`.
- **Rationale**: Implementing `ServerHandler` directly gives deterministic control over `CallToolResult::error` (`isError: true`) for out-of-range integer arguments (`limit: 0`, `limit: 101`, `depth: 4`) without JSON-RPC deserialization short-circuiting, explicit resource MIME types (`application/json`, `text/markdown`, `text/plain`), and exact resource template registration. `NeverSessionManager` guarantees true stateless horizontal scalability, and `stdio_pipes()` avoids Tokio blocking-pool thread handoffs on Linux FIFOs.
- **Impact / Reversibility**: Contained in `src/mcp.rs`, `src/http.rs`, and `src/main.rs`.

---

### DEC-RS-005: Custom Tantivy 0.27 ROS Tokenizer, Zero-Doc-Store Fast Fields, and `SearchBackend` Trait
- **Choice**: Define a clean `trait SearchBackend: Send + Sync` (`src/search/mod.rs`) implemented by `TantivySearchBackend` (`src/search/tantivy_backend.rs`). Register two custom Tantivy tokenizers (`src/search/tokenizer.rs`): `RosTextTokenizer` (splits `snake_case`, `kebab-case`, `/`, `.`, punctuation, and `CamelCase` boundaries, ASCII-folds and lowercases, emits full lowercased segment plus CamelCase subtokens and alpha prefixes of long trailing-digit tokens like `PointCloud2` -> `pointcloud`, while keeping short versioned identifiers like `tf2`, `ros2`, `nav2` intact without emitting noisy standalone digit tokens) and `RosExactTokenizer` (exact lowercased identifier match). Store only a `FAST` `u64` `idx` column in Tantivy (no `STORED` fields!), look up records in O(1) from `DistroCatalog`, query via per-term `DisjunctionMaxQuery` (`tie_breaker: 0.25`) + exact-name boost, and blend BM25 with ROS quality signals (`released`, `log1p(dependants_count)`, `log1p(stars)`, exponential `last_commit_time` decay, `core_tier`, and `0.35x` deprecation multiplier).
- **Alternatives Considered**: Built-in Tantivy English stemmer / `QueryParser`; storing full JSON fields inside Tantivy's doc store; skipping a `SearchBackend` trait.
- **Rationale**: Avoiding stored doc fields eliminates doc-store decompression latency and cuts `--prebuild` disk size to **1.12 MiB** for 3,000 packages (p50 `search_packages` latency **2.91 ms** over HTTP+MCP, 8/8 #1 canonical relevance hits on 3,000 packages). Keeping `SearchBackend` behind a trait makes plugging in a future hybrid BM25 + local ONNX embedding RRF backend additive and non-invasive.
- **Impact / Reversibility**: Isolated under `src/search/`.

---

### DEC-RS-006: Sequential Single-Threaded Tantivy Index Builds (`15 MB` Arena Cap)
- **Choice**: Build per-distro Tantivy indexes (`packages`, `interfaces`, `repos`) sequentially using `index.writer_with_num_threads(1, 15_000_000)` and drop each `IndexWriter` immediately after `commit()`.
- **Alternatives Considered**: Parallel multi-threaded index writers across all distros concurrently.
- **Rationale**: Tantivy allocates the full writer arena upfront per active `IndexWriter`. Sequential single-threaded writes cap peak writer RAM at ~15 MB instead of 15×15 MB (~225 MB) across 5 distros while still indexing 3,000 packages in under 1 second total (cold startup 0.98s, prebuilt steady-state RSS 43.6 MiB).
- **Impact / Reversibility**: Single constant/loop in `src/search/tantivy_backend.rs`; easily tunable if very large (>20k pkg) multi-distro cold builds ever warrant parallel workers.

---

### DEC-RS-007: Prebuilt Directory Layout (`manifest.json` + `postcard`+`zstd` + Mmap Tantivy)
- **Choice**: Store `--prebuild` output as a directory containing `manifest.json` (format version, schema SHA-256, timestamp, distros), `snapshot.postcard.zst` (`postcard 1.2` binary serialization compressed with `zstd` level 3), and `tantivy/<distro>/{packages,interfaces,repos}` (`MmapDirectory`). Keep `CatalogSnapshot` 100% strictly typed (no `serde_json::Value` inside) so `postcard` round-trips cleanly and compactly.
- **Alternatives Considered**: Single JSON/CBOR file + rebuild Tantivy on startup; `rkyv` zero-copy archives; SQLite file.
- **Rationale**: `postcard` + `zstd` produces tiny snapshots and deserializes in a few milliseconds, while `MmapDirectory` maps Tantivy segments directly into memory with zero re-indexing (prebuilt startup <20ms / 0.167s including client poll interval, 1.12 MiB total on disk for 3,000 packages, 43.6 MiB RSS).
- **Impact / Reversibility**: Isolated in `src/prebuilt.rs`; `PREBUILT_FORMAT_VERSION` enables safe format migrations.

---

### DEC-RS-008: Lock-Free `ArcSwap` + Conditional Incremental Refresh (`ETag` / `Last-Modified` / `mtime`+`SHA-256`)
- **Choice**: Hold the active `LiveCatalog` (`CatalogSnapshot` + `Arc<dyn SearchBackend>` + `generation`) inside an `ArcSwap<Option<Arc<LiveCatalog>>>` for lock-free request hot paths, paired with `IngestionClient` caching per-URL HTTP `ETag`/`Last-Modified` headers (and per-file `mtime` + `SHA-256`) plus last-good `DistroCatalog` per distro. On background refresh, only re-parse and re-validate distros that actually changed; commit new headers/hashes and swap `ArcSwap` ONLY if all distros succeed; on any error, reject the reload, keep serving the last known-good snapshot (`HTTP 200` on `/readyz`, generation unchanged), and expose `last_refresh_status: "error"` + `last_refresh_error`.
- **Alternatives Considered**: `RwLock<LiveCatalog>`; unconditional full re-download on every tick.
- **Rationale**: `ArcSwap` guarantees zero lock contention on concurrent MCP reads while conditional HTTP `304 Not Modified` and local hash checks minimize bandwidth and CPU during periodic polling.
- **Impact / Reversibility**: Contained in `src/state.rs` and `src/ingest.rs`.

---

### DEC-RS-009: Standalone `--cache-dir` ROS 1 Distro Inference
- **Choice**: When loading from `--cache-dir` without `--index-url` (where `index-v4.yaml` must be ignored per contract §1.2), infer `distribution_type = "ros1"` for known ROS 1 distribution names (`noetic`, `melodic`, `kinetic`, `lunar`, `indigo`, `jade`, `hydro`, `groovy`, `fuerte`, `electric`, `diamondback`, `cturtle`, `boxturtle`) and `"ros2"` otherwise, with `python_version = Some(3)` and `distribution_status = None`.
- **Alternatives Considered**: Always assuming `"ros2"` in `--cache-dir` mode; opportunistically reading sibling `index-v4.yaml`.
- **Rationale**: Respects the contract rule to ignore `index-v4.yaml` in `--cache-dir` mode while still producing accurate REP-149 `$ROS_VERSION` evaluation and ROS 1 `docs.ros.org/en/<distro>/api/<pkg>/html/` URLs for standalone Noetic caches.
- **Impact / Reversibility**: Single lookup table (`ROS1_DISTROS`) in `src/ingest.rs`; logged in `WISHLIST_NOTES.md` for upstream V3 cache metadata.

---

### DEC-RS-010: Canonical Package Naming When `source_repo_resources` Uses Empty or Path Keys
- **Choice**: When iterating non-`_` package maps under `source_repo_resources.<repo>`, always derive the canonical package name from `<name>` inside parsed `package.xml`, fall back to `release_resources` by both entry key and canonical `<name>`, and treat an omitted `package_path` on an empty key `""` (or key equal to package name) as `""`.
- **Alternatives Considered**: Trusting the YAML map key under `source_repo_resources.<repo>` as the package name.
- **Rationale**: Real V3 caches and the conformance hot-reload fixture (`hot_reload_test_pkg`) use `""` as the map key for root-level single-package repos. Deriving the canonical name from `package.xml` guarantees consistent indexing and `release_resources` merging.
- **Impact / Reversibility**: Handled cleanly inside `build_distro_catalog` (`src/ingest.rs`).

---

### DEC-RS-011: Pure-Rust TLS (`rustls`) & Distroless Non-Root Container Image
- **Choice**: Configure `reqwest 0.13` with `rustls` (no OpenSSL dependency) and package `rust/Dockerfile` as a multi-stage build producing a stripped ThinLTO binary running on `gcr.io/distroless/cc-debian12:nonroot`.
- **Alternatives Considered**: `native-tls` (OpenSSL); `debian:bookworm-slim` runtime image; fully static musl target.
- **Rationale**: `rustls` + `gcr.io/distroless/cc-debian12:nonroot` avoids OpenSSL dynamic-linking drift, minimizes image footprint and CVE surface, includes standard CA roots for HTTPS index polling, and avoids musl allocator performance regressions on Tantivy/Tokio workloads.
- **Impact / Reversibility**: Build/packaging choice in `Cargo.toml` and `Dockerfile`.

---

### DEC-RS-012: Warning Hygiene & `cargo-clippy` Environment Availability
- **Choice**: The sandbox environment provides Debian-packaged `rustc 1.96.1` / `cargo 1.96.1` (`rustfmt` installed, `cargo-clippy` not installed in `/usr/bin` and no `rustup`). Verified zero compiler warnings strictly via `RUSTFLAGS="-D warnings" cargo check --all-targets` and ran `cargo fmt --check`.
- **Alternatives Considered**: Installing `clippy` globally outside the workspace (disallowed by sandbox/scope discipline).
- **Rationale**: Respects exclusive write scope (`rust/` only) and sandbox boundaries while enforcing zero-warning strict compilation across all library, binary, and integration test targets.
- **Impact / Reversibility**: Zero impact on runtime code; `cargo clippy --all-targets -- -D warnings` can be run directly in any CI environment with `clippy` installed.

---

### DEC-RS-013: Format 3 Clean Break to JSON + Zstandard (`window_log >= 27`) and Dependency Cleanup
- **Choice**: Create `src/cache_format.rs` to decode Format 3 caches strictly as `.json` or `.json.zst` via `zstd::stream::read::Decoder` with `window_log_max(28)` (256 MiB ceiling, safely supporting upstream `rosdistro` `ZSTD_WINDOW_LOG=27` / 128 MiB long-distance matching) streaming directly into `serde_json::from_reader::<_, Value>`. Explicitly reject `.yaml`/`.yaml.gz`/`.yml`/`.yml.gz`/`.gz` Format 3 caches and gzip magic bytes (`[0x1F, 0x8B]`). Remove `flate2` and `regex` from `Cargo.toml`, and drop the `huge_documents` feature from `serde-saphyr` (retaining `serde-saphyr` with `["deserialize"]` exclusively for `index-v4.yaml` parsing in `src/yaml_parse.rs`).
- **Alternatives Considered**: Keeping Format 3 YAML fallback alongside JSON; buffering full decompressed JSON into a `Vec<u8>` before `serde_json::from_slice`; keeping `regex` for fallback truncation checks.
- **Rationale**: Matches `shared/mcp_contract.md` clean-break requirement (no legacy Format 3 YAML compatibility, no legacy truncation footer regex). Streaming zstd directly into `serde_json::from_reader` avoids a redundant full-document intermediate copy on large real-world caches while keeping `window_log_max` bounded against crafted memory-exhaustion frames. Removing `flate2` and `regex` trims build time and binary footprint.
- **Impact / Reversibility**: Isolated in `src/cache_format.rs` and `src/yaml_parse.rs`. Supersedes Format 3 YAML cache usage in `DEC-RS-001` (which now applies strictly to `index-v4.yaml`) and legacy empty-key/sentinel handling in `DEC-RS-010`.

---

### DEC-RS-014: Native Streaming `quick-xml` Pluginlib XML Parser (`src/plugin_xml.rs`)
- **Choice**: Implement a dedicated streaming `quick-xml 0.42` parser in `src/plugin_xml.rs` handling both `<library path="...">` root elements and `<class_libraries><library path="...">...</library></class_libraries>`, trimming attributes, defaulting missing/blank `name` to `type`, collapsing `<description>` whitespace with entity/char-ref decoding, sorting deterministically by `(xml_path, base_class_type, name, type)`, and logging a `tracing::warn!` while skipping malformed XML entries rather than aborting ingestion.
- **Alternatives Considered**: DOM XML parsing (`roxmltree`); failing the entire distro ingestion on malformed upstream plugin XML.
- **Rationale**: Reuses the existing `quick-xml` dependency with zero new crates, matches contract §3.4 verbatim, and isolates upstream malformed plugin XMLs gracefully.
- **Impact / Reversibility**: Self-contained in `src/plugin_xml.rs` with unit and golden parity tests.

---

### DEC-RS-015: Compact JSON Strings for Postcard-Safe `launch_summary` & `rosdep` Exact Fidelity
- **Choice**: Store cached `launch_summary` (`FlatInterfaceRecord.launch_summary_json: Option<String>`) and rosdep mappings (`RosdepRecord.raw_json: Option<String>`, `RosdepRecord.resolved_json: String`) as compact JSON strings inside `CatalogSnapshot` rather than `serde_json::Value` or lossy typed structs, parsing on demand for tool responses and OS/version filtering (`filter_rosdep_resolved` / `rosdep_has_non_null_rule`).
- **Alternatives Considered**: Converting `CatalogSnapshot` prebuilt serialization from `postcard` to JSON/MessagePack; modeling polymorphic `launch_summary` and `rosdep.resolved` with custom typed enums.
- **Rationale**: `postcard` does not support self-describing `serde_json::Value` (`deserialize_any`), and exact upstream key presence/omission (e.g., `launch_summary.args[*]` omitting `"choices"` when absent while emitting `"description": null`, and polymorphic `rosdep.resolved` specs including explicit `null` OS-version masks) must round-trip with 100% fidelity. Storing canonical compact JSON strings keeps `CatalogSnapshot` 100% `postcard`-serializable with near-zero zstd overhead and exact JSON equality on `get_interface_details` and `get_system_dependency`.
- **Impact / Reversibility**: Encapsulated inside `src/model.rs`, `src/ingest.rs`, `src/search/mod.rs`, and `src/mcp.rs`.

---

### DEC-RS-016: Prebuilt Format V2 (`PREBUILT_FORMAT_VERSION = 2`) with 5 Tantivy Indexes per Distro
- **Choice**: Bump `PREBUILT_FORMAT_VERSION` from `1` to `2` in `src/prebuilt.rs` and expand per-distro Tantivy `MmapDirectory` indexes from 3 to 5 (`packages`, `interfaces`, `repos`, `plugins`, `rosdeps`). Enrich `packages` with `interface_content` (flattened definitions + launch summaries) and `plugin_classes`, enrich `interfaces` with `content` (definition text or flattened launch summary), and retain sequential single-threaded 15 MB writer arenas + zero stored fields (`FAST` `u64` `idx` only) across all 5 indexes.
- **Alternatives Considered**: Reusing a single shared Tantivy index across entity types with a discriminator field; keeping `PREBUILT_FORMAT_VERSION = 1`.
- **Rationale**: Dedicated per-entity indexes preserve clean BM25 IDF statistics per domain (so large package READMEs never distort short rosdep key or plugin class IDF scores) while zero stored fields keep prebuilt disk footprint minimal. Bumping `PREBUILT_FORMAT_VERSION` guarantees clean rejection of stale Format V1 prebuilt directories with a clear error message.
- **Impact / Reversibility**: Contained in `src/prebuilt.rs` and `src/search/tantivy_backend.rs`.
