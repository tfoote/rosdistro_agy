# Rust Implementation Decision Log

This log records the non-obvious engineering decisions in the Rust implementation of the ROS Distro Format 3 Extended Cache MCP Server (`rust/`) against `shared/mcp_contract.md` and `shared/rosdistro_cache_3.schema.json`.

---

### DEC-RS-001: Index YAML Parsing with `serde-saphyr` 2.2
- **Choice**: Use `serde-saphyr` (`2.2`, `default-features = false`, `features = ["deserialize"]`) exclusively for `index-v4.yaml` (and v2/v3 index YAML) parsing with `DuplicateKeyPolicy::LastWins`, `MergeKeyPolicy::Merge`, `strict_booleans: true`, and `leading_zero_numbers_as_strings: true`.
- **Alternatives Considered**: `yaml-rust2` (manual AST-to-JSON tree conversion); `serde_yaml_ng` (fork of deprecated `serde_yaml`); keeping `huge_documents` for legacy YAML Format 3 caches.
- **Rationale**: `serde-saphyr 2.2` is stable, panic-free, and prevents YAML 1.1 implicit scalar coercion hazards on `index-v4.yaml`, while Format 3 extended caches are parsed strictly as JSON/gzip JSON (`DEC-RS-013`).
- **Impact / Reversibility**: Encapsulated inside `src/yaml_parse.rs` (`21 LOC`); swappable without touching any other module.

---

### DEC-RS-002: Strictly Offline Draft 2020-12 JSON Schema Validation (`jsonschema` 0.64)
- **Choice**: Use `jsonschema = { version = "0.64", default-features = false }` compiled with `Draft::Draft202012`, embedding a verbatim copy of `shared/rosdistro_cache_3.schema.json` in `rust/schemas/rosdistro_cache_3.schema.json` via `include_str!` (overridable via `--schema-path`). Validate the parsed `serde_json::Value` before typed catalog extraction.
- **Alternatives Considered**: Enabling `jsonschema`'s default features (`resolve-http`, `resolve-file`); validating via custom Rust structs alone.
- **Rationale**: Disabling default features removes any possibility of runtime network schema fetching (guaranteeing 100% offline execution) and eliminates redundant HTTP/TLS dependencies inside the validator, while Draft 2020-12 enforces `additionalProperties: false`, `propertyNames`, and `$defs` rules identically to Python's `Draft202012Validator`.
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
- **Rationale**: Implementing `ServerHandler` directly gives deterministic control over `CallToolResult::error` (`isError: true`) for out-of-range integer arguments (`limit: 0`, `limit: 101`, `depth: 4`, negative `offset`), dynamic per-kind MIME types on resource reads (`application/json` for `launch` vs. `text/plain` for `msg`/`srv`/`action`), and exact resource template registration. `NeverSessionManager` guarantees true stateless horizontal scalability, and `stdio_pipes()` avoids Tokio blocking-pool thread handoffs on Linux FIFOs.
- **Impact / Reversibility**: Contained in `src/mcp.rs`, `src/http.rs`, and `src/main.rs`.

---

### DEC-RS-005: Custom Tantivy 0.27 ROS Tokenizer, Zero-Doc-Store Fast Fields, and `SearchBackend` Trait
- **Choice**: Define a clean `trait SearchBackend: Send + Sync` (`src/search/mod.rs`) implemented by `TantivySearchBackend` (`src/search/tantivy_backend.rs`). Register two custom Tantivy tokenizers (`src/search/tokenizer.rs`): `RosTextTokenizer` (splits `snake_case`, `kebab-case`, `/`, `.`, `::`, punctuation, and `CamelCase` boundaries, ASCII-folds and lowercases, emits full lowercased segment plus CamelCase subtokens and alpha prefixes of long trailing-digit tokens like `PointCloud2` -> `pointcloud`, while keeping short versioned identifiers like `tf2`, `ros2`, `nav2` intact without emitting noisy standalone digit tokens) and `RosExactTokenizer` (exact lowercased identifier match). Store only a `FAST` `u64` `idx` column in Tantivy (no `STORED` fields), look up records in O(1) from `DistroCatalog`, query via per-term `DisjunctionMaxQuery` (`tie_breaker: 0.25`) + exact-name boost, and blend BM25 with ROS quality signals (`released`, `log1p(dependants_count)`, `log1p(stars)`, exponential `last_commit_time` decay, `core_tier`, and `0.35x` deprecation multiplier).
- **Alternatives Considered**: Built-in Tantivy English stemmer / `QueryParser`; storing full JSON fields inside Tantivy's doc store; skipping a `SearchBackend` trait.
- **Rationale**: Avoiding stored doc fields eliminates doc-store decompression latency and keeps `--prebuild` disk size compact while keeping `SearchBackend` behind a trait so a future hybrid BM25 + local ONNX embedding RRF backend can plug in cleanly.
- **Impact / Reversibility**: Isolated under `src/search/`.

---

### DEC-RS-006: Sequential Single-Threaded Tantivy Index Builds (`15 MB` Arena Cap)
- **Choice**: Build per-distro Tantivy indexes (`packages`, `interfaces`, `repos`, `plugins`, `rosdeps`) sequentially using `index.writer_with_num_threads(1, 15_000_000)` and drop each `IndexWriter` immediately after `commit()`.
- **Alternatives Considered**: Parallel multi-threaded index writers across all distros concurrently.
- **Rationale**: Tantivy allocates the full writer arena upfront per active `IndexWriter`. Sequential single-threaded writes cap peak writer RAM at ~15 MB instead of 25×15 MB across 5 distros while still indexing 3,000 enriched packages in under 1 second total.
- **Impact / Reversibility**: Single constant/loop in `src/search/tantivy_backend.rs`; easily tunable if very large (>20k pkg) multi-distro cold builds ever warrant parallel workers.

---

### DEC-RS-007: Prebuilt Directory Layout Format V4 (`manifest.json` + `postcard`+`gzip` + Mmap Tantivy)
- **Choice**: Store `--prebuild` output (`PREBUILT_FORMAT_VERSION = 4`) as a directory containing `manifest.json` (format version, schema SHA-256, timestamp, distros), `snapshot.postcard.gz` (`postcard 1.2` binary serialization compressed with `flate2` `zlib-rs` gzip), and `tantivy/<distro>/{packages,interfaces,repos,plugins,rosdeps}` (`MmapDirectory`). Keep `CatalogSnapshot` 100% strictly typed (no `serde_json::Value` inside) so `postcard` round-trips cleanly and compactly.
- **Alternatives Considered**: Retaining `zstd` (`snapshot.postcard.zst`) solely for prebuilt snapshots; single JSON/CBOR file + rebuild Tantivy on startup; `rkyv` zero-copy archives; SQLite file.
- **Rationale**: Switching from `zstd` to `flate2` (`zlib-rs`) eliminates the `zstd` / `zstd-safe` / `zstd-sys` C dependency tree completely while reusing the same `flate2` crate already required for `.json.gz` cache decoding. Bumping `PREBUILT_FORMAT_VERSION` from `3` to `4` (for `FailedReleaseInfo` / `release_failures` / `release_failure_count` added in `rosdistro#223`) guarantees clean rejection of stale Format V1/V2/V3 prebuilt directories, while `MmapDirectory` maps Tantivy segments directly into memory with zero re-indexing.
- **Impact / Reversibility**: Isolated in `src/prebuilt.rs`.

---

### DEC-RS-008: Lock-Free `ArcSwap` + Conditional Incremental Refresh (`ETag` / `Last-Modified` / `mtime`+`SHA-256`)
- **Choice**: Hold the active `LiveCatalog` (`CatalogSnapshot` + `Arc<dyn SearchBackend>` + `generation`) inside an `ArcSwap<Option<Arc<LiveCatalog>>>` for lock-free request hot paths, paired with `IngestionClient` caching per-URL HTTP `ETag`/`Last-Modified` headers (and per-file `mtime` + `SHA-256`) plus last-good `DistroCatalog` per distro. On background refresh, only re-parse and re-validate distros that actually changed; commit new headers/hashes and swap `ArcSwap` ONLY if all distros succeed; on any error, reject the reload, keep serving the last known-good snapshot (`HTTP 200` on `/readyz`, generation unchanged), and expose `last_refresh_status: "error"` + `last_refresh_error`.
- **Alternatives Considered**: `RwLock<LiveCatalog>`; unconditional full re-download on every tick.
- **Rationale**: `ArcSwap` guarantees zero lock contention on concurrent MCP reads while conditional HTTP `304 Not Modified` and local hash checks minimize bandwidth and CPU during periodic polling.
- **Impact / Reversibility**: Contained in `src/state.rs` and `src/ingest.rs`.

---

### DEC-RS-009: Standalone `--cache-dir` Metadata Priority & ROS 1 Distro Inference Fallback
- **Choice**: Honor contract §1.2 by ignoring `index-v4.yaml` in `--cache-dir` mode. Resolve `distribution_type`, `distribution_status`, and `python_version` in priority order: Format 3 cache JSON top-level fields -> `index-v4.yaml` fields -> closed ROS 1 distro set fallback (`noetic`..`boxturtle`, Python 2 for pre-Noetic ROS 1 else `3`, `"rolling"` status for `rolling`).
- **Alternatives Considered**: Always assuming `"ros2"` in `--cache-dir` mode; opportunistically reading sibling `index-v4.yaml`.
- **Rationale**: Respects the contract rule to ignore `index-v4.yaml` in `--cache-dir` mode while prioritizing self-describing Format 3 metadata whenever present.
- **Impact / Reversibility**: Contained in `src/ingest.rs`.

---

### DEC-RS-010: Strict Colocated Shape A Ingestion (No Legacy Shims)
- **Choice**: Ingest `repositories.<repo>.{distribution, metadata, packages, source_failure, release_failures}` directly per `rosdistro#221`/`#223`, pre-scanning for cross-repo moved/split packages (source repo owns canonical package record while merging release fallback `package.xml`, `README.md`, `CHANGELOG.rst` and propagating cross-repo `release_failure`). Require non-empty top-level `generated_at` for `last_updated`, read `ignored`/`rosindex_ignore` without legacy underscore prefixes, read interface path lists strictly from `source`, synthesize VCS fields for `source_failure`-only and `release_failures`-only repos, and prefer `metadata.readme_filename`/`metadata.contributing_filename` before falling back to RST heuristics.
- **Alternatives Considered**: Retaining split-schema ingestion, `_ignored`/`_rosindex_ignore`, `generated_at` fallback scans, or release-side interface path fallbacks.
- **Rationale**: Eliminates dead pre-`#221` compatibility shims and enforces strict alignment with `shared/rosdistro_cache_3.schema.json`.
- **Impact / Reversibility**: Contained inside `build_distro_catalog` (`src/ingest.rs`).

---

### DEC-RS-011: Pure-Rust TLS (`rustls`) & Distroless Non-Root Container Image
- **Choice**: Configure `reqwest 0.13` with `rustls` (no OpenSSL dependency) and package `rust/Dockerfile` as a multi-stage build producing a stripped ThinLTO binary running on `gcr.io/distroless/cc-debian12:nonroot`.
- **Alternatives Considered**: `native-tls` (OpenSSL); `debian:bookworm-slim` runtime image; fully static musl target.
- **Rationale**: `rustls` + `gcr.io/distroless/cc-debian12:nonroot` avoids OpenSSL dynamic-linking drift, minimizes image footprint and CVE surface, includes standard CA roots for HTTPS index polling, and avoids musl allocator performance regressions on Tantivy/Tokio workloads.
- **Impact / Reversibility**: Build/packaging choice in `Cargo.toml` and `Dockerfile`.

---

### DEC-RS-012: Warning Hygiene & `cargo-clippy` Environment Availability
- **Choice**: Verify zero compiler warnings strictly via `RUSTFLAGS="-D warnings" cargo check --all-targets` and enforce formatting with `cargo fmt --check`.
- **Alternatives Considered**: Installing `clippy` globally outside the workspace.
- **Rationale**: Respects sandbox boundaries while enforcing strict zero-warning compilation across all library, binary, and integration test targets (`cargo clippy --all-targets -- -D warnings` can be run in CI where `clippy` is installed).
- **Impact / Reversibility**: Zero impact on runtime code.

---

### DEC-RS-013: Format 3 Clean Break to JSON + Gzip (`flate2` `zlib-rs`) and Zero `zstd` Dependency
- **Choice**: Decode Format 3 caches strictly as `.json` or `.json.gz` in `src/cache_format.rs` using `flate2::read::MultiGzDecoder` (`zlib-rs` backend) with pre-sized decompression buffer into `serde_json::from_slice`. Explicitly reject `.yaml`/`.yaml.gz`/`.yml`/`.yml.gz`/`.zst` extensions and Zstandard magic bytes (`[0x28, 0xB5, 0x2F, 0xFD]`). Drop the `zstd` crate completely from `Cargo.toml` (also switching prebuilt snapshots to `flate2` gzip in `DEC-RS-007`), and retain `serde-saphyr` (`["deserialize"]`) exclusively for `index-v4.yaml` parsing in `src/yaml_parse.rs`.
- **Alternatives Considered**: Keeping Format 3 YAML or `.json.zst` compatibility alongside `.json.gz`; keeping `zstd` just for prebuilt snapshots.
- **Rationale**: Matches `rosdistro#221` and `shared/mcp_contract.md` clean-break rules, removes C `zstd-sys` compilation and linkage, and unifies all gzip compression/decompression on pure-Rust `flate2` + `zlib-rs`.
- **Impact / Reversibility**: Isolated in `src/cache_format.rs`, `src/prebuilt.rs`, and `src/yaml_parse.rs`.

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
- **Rationale**: `postcard` does not support self-describing `serde_json::Value` (`deserialize_any`), and exact upstream key presence/omission (e.g., `launch_summary.args[*]` omitting `"choices"` when absent while emitting `"description": null`, and polymorphic `rosdep.resolved` specs including explicit `null` OS-version masks) must round-trip with 100% fidelity. Storing canonical compact JSON strings keeps `CatalogSnapshot` 100% `postcard`-serializable with exact JSON equality on `get_interface_details` and `get_system_dependency`.
- **Impact / Reversibility**: Encapsulated inside `src/model.rs`, `src/ingest.rs`, `src/search/mod.rs`, and `src/mcp.rs`.

---

### DEC-RS-016: Dedicated 5-Index Per-Distro Tantivy Layout (`packages`, `interfaces`, `repos`, `plugins`, `rosdeps`)
- **Choice**: Maintain 5 dedicated per-distro Tantivy `MmapDirectory` indexes (`packages`, `interfaces`, `repos`, `plugins`, `rosdeps`). Enrich `packages` with `interface_content` (flattened definitions + launch summaries) and `plugin_classes`, enrich `interfaces` with `content` (definition text or flattened launch summary), and retain sequential single-threaded 15 MB writer arenas + zero stored fields (`FAST` `u64` `idx` only) across all 5 indexes.
- **Alternatives Considered**: Reusing a single shared Tantivy index across entity types with a discriminator field.
- **Rationale**: Dedicated per-entity indexes preserve clean BM25 IDF statistics per domain (so large package READMEs never distort short rosdep key or plugin class IDF scores) while zero stored fields keep prebuilt disk footprint minimal.
- **Impact / Reversibility**: Contained in `src/prebuilt.rs` and `src/search/tantivy_backend.rs`.

---

### DEC-RS-017: Simplified Static Schema Adoption (`extended_cache_refactor` @ `4d5bf7c3`)
- **Choice**: Embed the simplified 277-line static `rosdistro_cache_3.schema.json` verbatim (`DEC-M0-010`), relying on `ingest.rs` and `tantivy_backend.rs`'s existing `Value::as_str` / `Value::as_array` / `Value::as_object` runtime type checks to safely ignore unknown third-party scanner keys and unexpected JSON types on scanner-owned fields without bumping `PREBUILT_FORMAT_VERSION` (`4`).
- **Alternatives Considered**: Generating a composed `ResourceRegistry.build_json_schema()` schema artifact at build time.
- **Rationale**: Keeps `rust/schemas/rosdistro_cache_3.schema.json` byte-for-byte identical to upstream and `shared/`, accepts third-party scanner extensions out of the box, and relies on the updated `schema_sha256` (`2c4cf5bc...`) in `manifest.json` to invalidate stale `--data-dir` prebuilt caches automatically.
- **Impact / Reversibility**: Contained in `schemas/rosdistro_cache_3.schema.json` and covered by `tests/schema_validation.rs` and `tests/edge_cases_and_reload.rs`.
