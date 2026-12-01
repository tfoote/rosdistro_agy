# ROS Distro V3 Extended Cache MCP Server (`rosdistro-mcp`)

An **offline-capable, 100% self-contained Model Context Protocol (MCP) server** for discovering, searching, and inspecting ROS distributions, packages, repositories, dependencies, interfaces (`.msg`, `.srv`, `.action`, launch files), and cached documentation directly from **ROS Distro V3 extended caches** (`<distro>-extended-cache.yaml(.gz)` from [`ros-infrastructure/rosdistro#209`](https://github.com/ros-infrastructure/rosdistro/pull/209)).

This repository contains **two independent, contract-identical implementations** — **Rust (`rust/`)** and **Python (`python/`)** — built against a single canonical contract, JSON Schema Draft 2020-12 validator, offline golden fixtures, and black-box conformance/benchmark suite (`shared/`).

## Key Documents

- **[`COMPARISON.md`](COMPARISON.md)** — Independent forensic audit, conformance parity table, 3,000-package apples-to-apples benchmark results, side-by-side search quality analysis, and production recommendation.
- **[`DECISIONS.md`](DECISIONS.md)** — Master architectural decision log (`DEC-BASE-*`, `DEC-M0-*`, `DEC-PY-*`, `DEC-RS-*`) and cross-implementation divergence review callouts.
- **[`V3_CACHE_WISHLIST.md`](V3_CACHE_WISHLIST.md)** — Prioritized upstream feature and schema requests for `ros-infrastructure/rosdistro#209` discovered while implementing strictly offline consumers.
- **[`shared/mcp_contract.md`](shared/mcp_contract.md)** — Canonical CLI, HTTP ops, ingestion/URL, and MCP tool/resource/prompt specification.

---

## Repository Map

```text
distro_mcp/
├── README.md                              # This guide
├── COMPARISON.md                          # Independent audit & 3,000-pkg Python vs. Rust comparison
├── DECISIONS.md                           # Master architecture & implementation decision log
├── V3_CACHE_WISHLIST.md                   # Prioritized upstream requests for rosdistro#209
├── shared/
│   ├── rosdistro_cache_3.schema.json      # Canonical JSON Schema Draft 2020-12 contract
│   ├── mcp_contract.md                    # Single source of truth for CLI, HTTP, and MCP behavior
│   ├── fixtures/                          # 5-distro offline fixtures, 5 invalid caches, golden_expected.json, 3k generator
│   └── conformance/
│       ├── run_conformance.py             # Black-box 5-suite conformance harness (HTTP, stdio, reload, prebuild, validate)
│       └── run_benchmark.py               # Black-box 3,000-pkg startup, RSS, latency, and search relevance benchmark
├── rust/                                  # Rust implementation (rmcp + axum + Tantivy + quick-xml + serde-saphyr + distroless)
│   ├── Cargo.toml / Cargo.lock
│   ├── Dockerfile / .dockerignore
│   ├── schemas/rosdistro_cache_3.schema.json
│   ├── src/                               # 16 modules (6,421 LOC)
│   └── tests/                             # 5 integration test suites (13 total tests)
└── python/                                # Python implementation (mcp 2.x + Starlette/Uvicorn + SQLite FTS5 + catkin_pkg)
    ├── pyproject.toml
    ├── Dockerfile / .dockerignore
    ├── src/rosdistro_mcp/                 # 14 modules (4,325 LOC) + bundled schema
    └── tests/                             # 7 pytest suites (21 total tests)
```

---

## MCP Surface & HTTP Operations

Both servers expose the exact same surface:

- **9 MCP Tools**: `list_distros`, `search_packages`, `get_package`, `get_package_docs`, `get_package_dependencies`, `search_interfaces`, `search_repos`, `get_repo`, `compare_package_distros`.
- **5 MCP Resources**:
  - `ros://distros` (`application/json`)
  - `ros://distro/{distro}/package/{pkg}` (`application/json`)
  - `ros://distro/{distro}/package/{pkg}/readme` (`text/markdown`)
  - `ros://distro/{distro}/package/{pkg}/changelog` (`text/plain`)
  - `ros://distro/{distro}/repo/{repo}` (`application/json`)
- **2 MCP Prompts**: `find_existing_ros_packages`, `assess_package_suitability`.
- **HTTP Endpoints (`--transport http`)**: Stateless Streamable HTTP on `/mcp`, plus `GET /healthz` (`200 {"status": "ok"}`) and `GET /readyz` (`200`/`503` with `distros`, `snapshot_generation`, `loaded_at`, `last_refresh_status`, `last_refresh_error`).
- **Offline Guarantee**: Zero external calls to GitHub, GitLab, Bitbucket, PyPI, Debian, or `rosdep` at index or query time; only `--index-url` polling uses HTTP when configured with a remote `index-v4.yaml`.

---

## Quickstart: Rust Implementation (`rust/`, Recommended for Production)

### Build Release Binary
```bash
cargo build --release --manifest-path rust/Cargo.toml
# Binary: rust/target/release/rosdistro-mcp (23.2 MiB stripped)
```

### Strict Schema Validation (`--validate-only`)
```bash
# Validate a local cache directory
./rust/target/release/rosdistro-mcp --validate-only --cache-dir shared/fixtures

# Validate specific V3 cache files
./rust/target/release/rosdistro-mcp --validate-only shared/fixtures/rolling-extended-cache.yaml
```

### Prebuild & Instant Mmap Startup (`--prebuild` / `--prebuilt-path`)
```bash
# 1. Validate, ingest, and write compact postcard+zstd + mmap Tantivy directory
./rust/target/release/rosdistro-mcp \
  --prebuild \
  --cache-dir shared/fixtures \
  --prebuilt-path /tmp/rosdistro_prebuilt_rs

# 2. Boot immediately from the prebuilt artifact
./rust/target/release/rosdistro-mcp \
  --transport http \
  --host 127.0.0.1 \
  --port 8000 \
  --prebuilt-path /tmp/rosdistro_prebuilt_rs \
  --refresh-interval 0
```

### Run Streamable HTTP Server (`--transport http`)
```bash
# From a local cache directory (with mtime + SHA-256 live refresh):
./rust/target/release/rosdistro-mcp \
  --transport http --host 127.0.0.1 --port 8000 \
  --cache-dir shared/fixtures --refresh-interval 60

# From a remote index-v4.yaml (active ROS 2 distros by default, ETag polling every 15 min):
./rust/target/release/rosdistro-mcp \
  --transport http --host 0.0.0.0 --port 8000 \
  --index-url https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml \
  --refresh-interval 900
```

### Run Local Offline `stdio` Server (`--transport stdio`)
```bash
./rust/target/release/rosdistro-mcp \
  --transport stdio \
  --cache-dir shared/fixtures \
  --refresh-interval 0
```
*(All logs go strictly to `stderr`; `stdout` emits only MCP JSON-RPC frames.)*

---

## Quickstart: Python Implementation (`python/`)

### Install Virtual Environment
```bash
python3 -m venv python/.venv
python/.venv/bin/pip install -e "python[dev]"
```

### Strict Schema Validation (`--validate-only`)
```bash
python/.venv/bin/rosdistro-mcp --validate-only --cache-dir shared/fixtures
python/.venv/bin/rosdistro-mcp --validate-only shared/fixtures/rolling-extended-cache.yaml
```

### Prebuild & Fast SQLite FTS5 Startup (`--prebuild` / `--prebuilt-path`)
```bash
# 1. Validate, ingest, and compile self-contained immutable SQLite + FTS5 DB
python/.venv/bin/rosdistro-mcp \
  --prebuild \
  --cache-dir shared/fixtures \
  --prebuilt-path /tmp/rosdistro_prebuilt_py.db

# 2. Boot directly from the prebuilt SQLite database
python/.venv/bin/rosdistro-mcp \
  --transport http \
  --host 127.0.0.1 \
  --port 8000 \
  --prebuilt-path /tmp/rosdistro_prebuilt_py.db \
  --refresh-interval 0
```

### Run Streamable HTTP & `stdio` Modes
```bash
# Streamable HTTP from local cache dir:
python/.venv/bin/rosdistro-mcp \
  --transport http --host 127.0.0.1 --port 8000 \
  --cache-dir shared/fixtures --refresh-interval 60

# Streamable HTTP from remote index-v4.yaml (override distros with --distros humble,jazzy,rolling or all):
python/.venv/bin/rosdistro-mcp \
  --transport http --host 0.0.0.0 --port 8000 \
  --index-url https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml \
  --refresh-interval 900

# Local offline stdio mode:
python/.venv/bin/rosdistro-mcp \
  --transport stdio \
  --cache-dir shared/fixtures \
  --refresh-interval 0
```

---

## Testing, Conformance & Benchmarks

### Native Test Suites
```bash
# Python unit & E2E tests (21 tests)
python/.venv/bin/pytest -v python/tests

# Rust unit & integration tests (13 tests) + strict zero-warning check
cargo test --manifest-path rust/Cargo.toml --all-targets
RUSTFLAGS="-D warnings" cargo check --manifest-path rust/Cargo.toml --all-targets
```

### Shared Black-Box Conformance Suite (5 Suites)
```bash
# Against Rust
shared/conformance/.venv/bin/python shared/conformance/run_conformance.py \
  --server-cmd rust/target/release/rosdistro-mcp

# Against Python
shared/conformance/.venv/bin/python shared/conformance/run_conformance.py \
  --server-cmd python/.venv/bin/rosdistro-mcp
```

### 3,000-Package Apples-to-Apples Benchmark
```bash
# 1. Generate and strictly validate one shared 3,000-package dataset (3 distros x 1,000 pkgs)
shared/conformance/.venv/bin/python shared/fixtures/generate_scaled_fixtures.py \
  --output-dir /tmp/distro_mcp_bench_3k --packages-per-distro 1000 --validate

# 2. Benchmark sequentially with identical iterations
shared/conformance/.venv/bin/python shared/conformance/run_benchmark.py \
  --server-cmd python/.venv/bin/rosdistro-mcp \
  --scaled-dir /tmp/distro_mcp_bench_3k --packages-per-distro 1000 --iterations 100 \
  --output /tmp/bench_python.json

shared/conformance/.venv/bin/python shared/conformance/run_benchmark.py \
  --server-cmd rust/target/release/rosdistro-mcp \
  --scaled-dir /tmp/distro_mcp_bench_3k --packages-per-distro 1000 --iterations 100 \
  --output /tmp/bench_rust.json
```

---

## Host Docker Build & Run Commands

Both implementations provide multi-stage, non-root production `Dockerfile`s (statically audited; run on a host with Docker enabled):

```bash
# Rust (rust:1-slim-bookworm -> gcr.io/distroless/cc-debian12:nonroot)
docker build -t rosdistro-mcp-rust ./rust
docker run --rm -p 8000:8000 \
  -v "$(pwd)/shared/fixtures:/data/cache:ro" \
  rosdistro-mcp-rust --cache-dir /data/cache --refresh-interval 0

# Python (python:3.13-slim -> python:3.13-slim + libyaml-0-2, non-root rosdistro)
docker build -t rosdistro-mcp-python ./python
docker run --rm -p 8001:8000 \
  -v "$(pwd)/shared/fixtures:/data/cache:ro" \
  rosdistro-mcp-python --cache-dir /data/cache --refresh-interval 0

# Verify ops endpoints
curl -sf http://127.0.0.1:8000/healthz && echo ""
curl -sf http://127.0.0.1:8000/readyz && echo ""
```
