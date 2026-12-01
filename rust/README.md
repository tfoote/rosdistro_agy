# `rosdistro-mcp` (Rust Implementation)

High-performance, 100% offline-capable **ROS Distro V3 Extended Cache MCP Server** written in Rust, implementing [`shared/mcp_contract.md`](../shared/mcp_contract.md) and strict Draft 2020-12 contract validation against [`shared/rosdistro_cache_3.schema.json`](../shared/rosdistro_cache_3.schema.json).

## Highlights

- **100% Self-Contained**: Never makes external HTTP calls to GitHub, GitLab, `rosdep`, PyPI, or Debian at index or query time (only `--index-url` polling uses HTTP when pointed at a remote `index-v4.yaml`).
- **Strict Draft 2020-12 Schema Validation**: Embeds `rosdistro_cache_3.schema.json` verbatim (overridable via `--schema-path`) and validates every parsed YAML payload (`&`/`*` anchors/aliases resolved via `serde-saphyr`) before indexing.
- **Native REP-127 / REP-140 / REP-149 `package.xml` Parser**: Streaming `quick-xml` parser + recursive-descent REP-149 condition evaluator achieving 100% parity with `catkin_pkg` on `shared/fixtures/golden_expected.json`.
- **Tantivy BM25 + ROS-Aware Ranking**: Custom `RosTextTokenizer` (`CamelCase`, `snake_case`, `kebab-case`, slashes, dots, ASCII folding) + ROS quality blending (`released`, `dependants_count`, `stars`, `last_commit_time` decay, `core_tier`, deprecation penalty) behind a clean `SearchBackend` trait ready for future hybrid embeddings.
- **Zero-Downtime Hot Reload**: Lock-free `ArcSwap` snapshot swapping with HTTP `ETag`/`Last-Modified` (`304 Not Modified`) polling and local `mtime` + `SHA-256` watching. Corrupt reloads are rejected while keeping the last known-good snapshot live and surfacing diagnostics on `/readyz`.
- **Fast `--prebuild` Artifacts**: Serializes `CatalogSnapshot` via `postcard` + `zstd` alongside mmap-backed Tantivy `MmapDirectory` indexes (~1.1 MiB on disk and ~44 MiB steady-state RSS for 3,000 packages).
- **Dual MCP Transports**: Stateless Streamable HTTP (`/mcp` + `/healthz` + `/readyz`) via `rmcp` + `axum`, plus clean `--transport stdio` (all logs strictly to `stderr`).

## Building

```bash
cargo build --release
# Binary: target/release/rosdistro-mcp
```

## Usage

### Serve from a Local V3 Cache Directory (HTTP)

```bash
./target/release/rosdistro-mcp \
  --transport http \
  --host 127.0.0.1 \
  --port 8000 \
  --cache-dir ../shared/fixtures
```

### Serve from an `index-v4.yaml` URL with Background Polling

```bash
./target/release/rosdistro-mcp \
  --transport http \
  --host 0.0.0.0 \
  --port 8000 \
  --index-url https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml \
  --refresh-interval 900
```

By default in `--index-url` mode, only active/rolling/prerelease ROS 2 distributions are indexed. Override with `--distros humble,jazzy,rolling` or `--distros all`.

### Local Agent Mode (`stdio`)

```bash
./target/release/rosdistro-mcp \
  --transport stdio \
  --cache-dir ../shared/fixtures \
  --refresh-interval 0
```

All logs are written strictly to `stderr`; `stdout` carries only newline-delimited MCP JSON-RPC messages.

### Prebuild & Instant Mmap Startup

```bash
# 1. Ingest, strictly validate, and compile prebuilt directory
./target/release/rosdistro-mcp \
  --prebuild \
  --cache-dir ../shared/fixtures \
  --prebuilt-path ./prebuilt

# 2. Boot immediately from prebuilt artifact
./target/release/rosdistro-mcp \
  --transport http \
  --prebuilt-path ./prebuilt \
  --refresh-interval 0
```

### Strict Contract Validation (`--validate-only`)

```bash
# Validate a directory of V3 caches
./target/release/rosdistro-mcp --validate-only --cache-dir ../shared/fixtures

# Validate specific cache files
./target/release/rosdistro-mcp --validate-only ../shared/fixtures/rolling-extended-cache.yaml
```

## MCP Surface

- **9 Tools**: `list_distros`, `search_packages`, `get_package`, `get_package_docs`, `get_package_dependencies`, `search_interfaces`, `search_repos`, `get_repo`, `compare_package_distros`.
- **5 Resources**: `ros://distros`, `ros://distro/{distro}/package/{pkg}`, `ros://distro/{distro}/package/{pkg}/readme`, `ros://distro/{distro}/package/{pkg}/changelog`, `ros://distro/{distro}/repo/{repo}`.
- **2 Prompts**: `find_existing_ros_packages`, `assess_package_suitability`.
- **Ops HTTP Endpoints**: `GET /healthz`, `GET /readyz`.

## Testing & Verification

```bash
# Unit & integration tests (golden parity, schema validation, REP-149, Tantivy & prebuild, reload)
cargo test --all-targets

# Zero-warning strict compilation check
RUSTFLAGS="-D warnings" cargo check --all-targets

# Shared black-box conformance suite (all 5 suites: validate, prebuild, http, reload, stdio)
../shared/conformance/.venv/bin/python ../shared/conformance/run_conformance.py \
  --server-cmd ./target/release/rosdistro-mcp
```

## Container Packaging

`Dockerfile` defines a two-stage build (`rust:1-slim-bookworm` -> `gcr.io/distroless/cc-debian12:nonroot`) running as non-root on port `8000`.

```bash
docker build -t rosdistro-mcp-rust .
docker run --rm -p 8000:8000 rosdistro-mcp-rust --index-url https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml
```
