# ROS Distro Format 3 Extended Cache MCP Server (`rosdistro-mcp`)

An **offline-capable, 100% self-contained Model Context Protocol (MCP) server** for discovering, searching, and inspecting ROS distributions, packages, repositories, dependencies, full interface definitions (`.msg`, `.srv`, `.action`), static launch summaries, pluginlib exports, OS/Python `rosdep` system dependencies, and cached documentation directly from **ROS Distro Format 3 extended caches** (`<distro>-extended-cache.json(.gz)` from [`ros-infrastructure/rosdistro`](https://github.com/ros-infrastructure/rosdistro/tree/extended_cache_refactor) `extended_cache_refactor` @ `4d5bf7c3`, including `#221`, `#222`, `#223`, and the simplified static schema).

> **Format 3 Clean Break (`.json` / `.json.gz`, Colocated Shape A)**: Format 3 extended caches use the **repository-centric colocated schema** (`repositories.<repo>.{distribution, metadata, packages, source_failure, release_failures}`, native `anyOf` nullable objects, required RFC-3339 UTC `generated_at`, top-level `release_platforms` / `tags`, `readme_filename` / `contributing_filename`, and structured `truncation` without leading underscores) and are strictly **JSON** or **gzip-compressed JSON** (`.json` / `.json.gz`, standard RFC 1952 gzip). Pre-JSON Format 3 YAML caches (`*-extended-cache.yaml(.gz)`) and legacy `.json.zst` caches are **not supported** and are explicitly rejected. (`index-v4.yaml` remains YAML; auto-derivation maps `*-cache.yaml.gz` → `*-extended-cache.json.gz` and `*-cache.yaml` → `*-extended-cache.json`.)

This repository contains **two independent, contract-identical implementations** — **Rust (`rust/`)** and **Python (`python/`)** — verified against a single canonical contract, Draft 2020-12 JSON Schema, offline golden fixtures, and black-box conformance/benchmark harness (`shared/`).

## Key Documents

- **[`COMPARISON.md`](COMPARISON.md)** — Independent audit, 5-suite conformance parity, 3,000-package `.json.gz` benchmark results, side-by-side search quality analysis, and production recommendation.
- **[`DECISIONS.md`](DECISIONS.md)** — Master architectural decision log (`DEC-BASE-*`, `DEC-M0-*`, `DEC-PY-*`, `DEC-RS-*`) and cross-implementation divergence review callouts.
- **[`V3_CACHE_WISHLIST.md`](V3_CACHE_WISHLIST.md)** — Upstream `rosdistro#209` / `rosdistro#221` wishlist tracking (11 of 12 items shipped; only package-level `.md`/`.rst` doc fallback remains open).
- **[`shared/mcp_contract.md`](shared/mcp_contract.md)** — Single source of truth for CLI flags, Format 3 extraction, pagination, HTTP ops, and the 13-tool / 7-resource / 3-prompt MCP surface.

---

## Repository Map

```text
distro_mcp/
├── README.md                              # This guide
├── COMPARISON.md                          # Independent audit & 3,000-pkg .json.gz comparison
├── DECISIONS.md                           # Master architecture & implementation decision log
├── V3_CACHE_WISHLIST.md                   # Upstream rosdistro#209 status & remaining requests
├── shared/
│   ├── rosdistro_cache_3.schema.json      # Canonical Draft 2020-12 Format 3 schema (extended_cache_refactor @ 4d5bf7c3)
│   ├── mcp_contract.md                    # Canonical CLI, HTTP, pagination, and MCP specification
│   ├── fixtures/                          # 5-distro .json/.json.gz fixtures, 14 invalid fixtures, golden_expected.json, 3k generator
│   └── conformance/
│       ├── run_conformance.py             # Black-box 5-suite conformance harness (HTTP, stdio, reload, prebuild, validate)
│       └── run_benchmark.py               # Black-box 3,000-pkg startup, RSS, 6-tool latency, and search relevance benchmark
├── rust/                                  # Rust implementation (rmcp + axum + Tantivy + quick-xml + flate2 + distroless)
│   ├── Cargo.toml / Cargo.lock
│   ├── Dockerfile / .dockerignore
│   ├── schemas/rosdistro_cache_3.schema.json
│   ├── src/                               # 18 modules (incl. cache_format.rs, plugin_xml.rs, --data-dir & config profiles)
│   └── tests/                             # 6 integration test suites (18 total tests)
├── python/                                # Python implementation (mcp 2.x + Starlette/Uvicorn + SQLite FTS5 + catkin_pkg + stdlib gzip)
│   ├── pyproject.toml
│   ├── Dockerfile / .dockerignore
│   ├── src/rosdistro_mcp/                 # 14 modules + bundled schema
│   └── tests/                             # 8 pytest suites
├── .claude-plugin/
│   └── marketplace.json                   # Claude Code plugin marketplace catalog (`rosdistro-mcp`)
├── plugin/                                # External/open-source Google Antigravity plugin (`ros-distro`)
│   ├── plugin.json / mcp.json / mcp_config.json
│   ├── README.md / assets/logo.svg
│   ├── rules/AGENTS.md                    # Always-on ROS discovery routing guardrail
│   ├── agents/ros-architect.md            # Specialized ROS ecosystem architect subagent
│   ├── skills/                            # ros-discover, ros-compose, ros-pull-module, ros-configure-fork
│   └── scripts/                           # Zero-dep Node.js stdio launcher (`launch-mcp.mjs`) & fork configurator (`configure.mjs`)
└── claude-plugin/                         # External/open-source Claude Code plugin (`ros-distro`)
    ├── .claude-plugin/plugin.json / .mcp.json
    ├── README.md / LICENSE
    ├── hooks/hooks.json                   # SessionStart hook injecting ROS discovery routing guidance
    ├── agents/ros-architect.md            # Specialized ROS ecosystem architect subagent
    ├── skills/                            # ros-discover, ros-compose, ros-pull-module, ros-configure-fork
    └── scripts/                           # Shared zero-dep Node.js launcher/configurator + SessionStart hook script
```

---

## Antigravity Plugin Quickstart (`plugin/`)

The [`plugin/`](plugin/README.md) directory packages `rosdistro-mcp` as an external, open-source **Google Antigravity** (and `agent-plugins.org` 1.0.0) plugin with local `stdio` execution, SHA-256-verified auto-download of prebuilt binaries from [GitHub Releases](https://github.com/tfoote/rosdistro_agy/releases), persistent per-fork index caching in `${PLUGIN_DATA}`, routing rules, four robotics workflow skills, and custom `rosdistro` fork parameterization.

While Format 3 extended caches are rolling out to upstream `ros/rosdistro`, the plugin manifests (`plugin/mcp.json`, `plugin/mcp_config.json`, and `claude-plugin/.mcp.json`) set `ROSDISTRO_MCP_DEFAULT_INDEX_URL=https://raw.githubusercontent.com/tfoote/rosdistro/refs/heads/master/index-v4.yaml` as a lower-precedence plugin default (still overridden by `ROSDISTRO_INDEX_URL`, `ROSDISTRO_MCP_CACHE_DIR`, or `configure.mjs` profiles, and removable in one line once upstream `ros/rosdistro` publishes Format 3 caches by default).

```bash
# Install directly from GitHub (auto-downloads the prebuilt Rust binary on first launch)
agy plugin install https://github.com/tfoote/rosdistro_agy/tree/main/plugin

# Or build and test live from a local checkout (symlink recommended for dev + real PLUGIN_DATA)
cargo build --release --manifest-path rust/Cargo.toml
ln -s "$(pwd)/plugin" ~/.gemini/config/plugins/ros-distro

# Or validate and copy-install via CLI (put rosdistro-mcp on PATH or set --server-bin to use local build)
agy plugin validate --strict ./plugin
agy plugin install ./plugin

# Verify resolved binary/index URL and validate Format 3 caches
node plugin/scripts/configure.mjs show
node plugin/scripts/configure.mjs validate

# Optional: point at a custom rosdistro fork or offline cache dir
node plugin/scripts/configure.mjs set \
  --profile my-fork \
  --index-url https://raw.githubusercontent.com/<org>/rosdistro/main/index-v4.yaml \
  --distros humble,jazzy
node plugin/scripts/configure.mjs validate

# Run both Antigravity and Claude Code plugin end-to-end integration tests
node shared/conformance/test_plugin_integration.mjs
```

See [`plugin/README.md`](plugin/README.md#testing--installing-from-source) for full source-testing instructions (including `plugins.json`, reload behavior, and troubleshooting).

## Claude Code Plugin Quickstart (`claude-plugin/`)

The [`claude-plugin/`](claude-plugin/README.md) directory (indexed by [`.claude-plugin/marketplace.json`](.claude-plugin/marketplace.json)) packages `rosdistro-mcp` as a self-contained **Claude Code** plugin with the exact same local `stdio` MCP server, SHA-256-verified binary auto-download, per-fork index caching in `${CLAUDE_PLUGIN_DATA}`, `SessionStart` routing hook, `ros-architect` subagent, and four slash-invocable robotics skills (`/ros-distro:ros-discover`, `/ros-distro:ros-compose`, `/ros-distro:ros-pull-module`, `/ros-distro:ros-configure-fork`):

```bash
# Install directly from GitHub via Claude Code's marketplace
claude plugin marketplace add tfoote/rosdistro_agy
claude plugin install ros-distro@rosdistro-mcp
# (Or interactively inside Claude Code: `/plugin marketplace add tfoote/rosdistro_agy` then `/plugin install ros-distro@rosdistro-mcp`)

# Or validate and test directly from a local checkout
claude plugin validate .
claude plugin validate ./claude-plugin
claude --plugin-dir ./claude-plugin
```

See [`claude-plugin/README.md`](claude-plugin/README.md) for custom `rosdistro` fork profiles, offline cache directories, and troubleshooting.

### CI & Multi-Platform Release Workflows (`.github/workflows/`)

- **[`.github/workflows/ci.yml`](.github/workflows/ci.yml)** — Runs Rust zero-warning checks & tests (`ubuntu-24.04`, `macos-15`, `windows-latest`), Python pytest (`3.11`, `3.13`), the 5-suite black-box conformance harness against both Rust and Python, the Antigravity & Claude Code plugin E2E tests, and Docker build verification.
- **[`.github/workflows/release.yml`](.github/workflows/release.yml)** — Triggered on `v*` tag pushes (or `workflow_dispatch`) to natively build, smoke-test, and checksum `rosdistro-mcp` binaries across all 6 platforms:
  - `x86_64-unknown-linux-gnu` & `aarch64-unknown-linux-gnu` (built inside `ubuntu:22.04` glibc 2.35 containers on `ubuntu-24.04` / `ubuntu-24.04-arm` for ROS 2 Humble / Jammy+ compatibility)
  - `aarch64-apple-darwin` (`macos-15`) & `x86_64-apple-darwin` (`macos-15-intel`)
  - `x86_64-pc-windows-msvc` (`windows-latest`) & `aarch64-pc-windows-msvc` (`windows-11-arm`)
  - Publishes archives, `rosdistro-mcp-manifest.json`, `SHA256SUMS.txt`, `ros-distro-antigravity-plugin-<tag>.zip`, and `ros-distro-claude-plugin-<tag>.zip` (both with embedded pinned checksums) to GitHub Releases.

See [`plugin/README.md`](plugin/README.md) for full details on environment overrides (`ROSDISTRO_INDEX_URL`, `ROSDISTRO_MCP_CACHE_DIR`, `ROSDISTRO_MCP_DISTROS`), named fork profiles, and workspace-scoped `.agents/plugins/` installation.

---

## MCP Surface, Pagination & HTTP Operations

Both servers expose the exact same surface:

- **13 MCP Tools**:
  - **Discovery & Search**: `list_distros`, `search_packages`, `search_repos`, `search_interfaces`, `search_plugins`, `search_system_dependencies`
  - **Deep Inspection**: `get_package`, `get_package_docs`, `get_package_dependencies`, `get_interface_details`, `get_repo`, `get_system_dependency`, `compare_package_distros`
  - **Stateless Offset Pagination**: All list-returning tools (`search_packages`, `search_repos`, `search_interfaces`, `search_plugins`, `search_system_dependencies`, `get_package_dependencies`, and `get_system_dependency` dependants) accept `offset`/`limit` (or `dependants_offset`/`dependants_limit`) and return deterministic `total_*`, `offset`, `limit`, `has_more`, and `next_offset` fields with zero server-side cursor state.
- **7 MCP Resources**:
  - `ros://distros` (`application/json`)
  - `ros://distro/{distro}/package/{pkg}` (`application/json`)
  - `ros://distro/{distro}/package/{pkg}/readme` (`text/markdown`)
  - `ros://distro/{distro}/package/{pkg}/changelog` (`text/plain`)
  - `ros://distro/{distro}/repo/{repo}` (`application/json`)
  - `ros://distro/{distro}/package/{pkg}/interface/{kind}/{name}` (`text/plain` for `msg`/`srv`/`action`; `application/json` for `launch` summary)
  - `ros://distro/{distro}/system_dep/{key}` (`application/json`)
- **3 MCP Prompts**: `find_existing_ros_packages`, `assess_package_suitability`, `compose_ros_application`.
- **HTTP Endpoints (`--transport http`)**: Stateless Streamable HTTP on `/mcp`, plus `GET /healthz` (`200 {"status": "ok"}`) and `GET /readyz` (`200`/`503` with `distros`, `snapshot_generation`, `loaded_at`, `last_refresh_status`, `last_refresh_error`).
- **Offline Guarantee**: Zero external calls to GitHub, GitLab, Bitbucket, PyPI, Debian, or `rosdep` at index or query time; only `--index-url` polling uses HTTP when configured with a remote `index-v4.yaml`.

---

## Quickstart: Rust Implementation (`rust/`, Recommended for Production)

### Build Release Binary
```bash
cargo build --release --manifest-path rust/Cargo.toml
# Binary: rust/target/release/rosdistro-mcp (22.7 MiB stripped, libc/libm/libgcc_s only)
```

### Strict Schema Validation (`--validate-only`)
```bash
# Validate all Format 3 .json / .json.gz caches in a local directory
./rust/target/release/rosdistro-mcp --validate-only --cache-dir shared/fixtures

# Validate specific Format 3 files (legacy .yaml/.yaml.gz and .json.zst caches are rejected non-zero)
./rust/target/release/rosdistro-mcp --validate-only shared/fixtures/rolling-extended-cache.json
./rust/target/release/rosdistro-mcp --validate-only shared/fixtures/humble-extended-cache.json.gz
```

### Prebuild & Instant Mmap Startup (`--prebuild` / `--prebuilt-path`)
```bash
# 1. Validate, ingest, and write compact Prebuilt Format V4 directory (postcard+gzip + 5 mmap Tantivy indexes/distro)
./rust/target/release/rosdistro-mcp \
  --prebuild \
  --cache-dir shared/fixtures \
  --prebuilt-path /tmp/rosdistro_prebuilt_rs

# 2. Boot immediately from the prebuilt directory
./rust/target/release/rosdistro-mcp \
  --transport http \
  --host 127.0.0.1 \
  --port 8000 \
  --prebuilt-path /tmp/rosdistro_prebuilt_rs \
  --refresh-interval 0
```

### Run Streamable HTTP Server (`--transport http`)
```bash
# From a local Format 3 cache directory (with mtime + SHA-256 live refresh):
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
*(All logs go strictly to `stderr`; `stdout` carries only newline-delimited MCP JSON-RPC frames.)*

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
python/.venv/bin/rosdistro-mcp --validate-only shared/fixtures/rolling-extended-cache.json
python/.venv/bin/rosdistro-mcp --validate-only shared/fixtures/humble-extended-cache.json.gz
```

### Prebuild & Fast SQLite FTS5 Startup (`--prebuild` / `--prebuilt-path`)
```bash
# 1. Validate, ingest, and compile immutable SQLite schema v3 + 5 FTS5 tables
python/.venv/bin/rosdistro-mcp \
  --prebuild \
  --cache-dir shared/fixtures \
  --prebuilt-path /tmp/rosdistro_prebuilt_py.db

# 2. Boot directly from the prebuilt SQLite database (accepts file or directory path)
python/.venv/bin/rosdistro-mcp \
  --transport http \
  --host 127.0.0.1 \
  --port 8000 \
  --prebuilt-path /tmp/rosdistro_prebuilt_py.db \
  --refresh-interval 0
```

### Run Streamable HTTP & `stdio` Modes
```bash
# Streamable HTTP from local Format 3 cache dir:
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
# Python unit & E2E tests (23 tests)
python/.venv/bin/pytest -v python/tests

# Rust unit & integration tests (15 tests) + strict zero-warning check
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

### 3,000-Package `.json.gz` Apples-to-Apples Benchmark
```bash
# 1. Generate and strictly validate one shared 3,000-package .json.gz (colocated Shape A) dataset
shared/conformance/.venv/bin/python shared/fixtures/generate_scaled_fixtures.py \
  --output-dir /tmp/distro_mcp_bench_v3_3k --packages-per-distro 1000 --validate

# 2. Benchmark sequentially with identical iterations across 6 MCP tools
shared/conformance/.venv/bin/python shared/conformance/run_benchmark.py \
  --server-cmd python/.venv/bin/rosdistro-mcp \
  --scaled-dir /tmp/distro_mcp_bench_v3_3k --packages-per-distro 1000 --iterations 100 \
  --output /tmp/bench_v3_python.json

shared/conformance/.venv/bin/python shared/conformance/run_benchmark.py \
  --server-cmd rust/target/release/rosdistro-mcp \
  --scaled-dir /tmp/distro_mcp_bench_v3_3k --packages-per-distro 1000 --iterations 100 \
  --output /tmp/bench_v3_rust.json
```

---

## Host Docker Build & Run Commands

Both implementations provide multi-stage, non-root production `Dockerfile`s defaulting to `ROSDISTRO_MCP_HOST=0.0.0.0` and `ROSDISTRO_MCP_PORT=8000` (mounted cache directories must contain Format 3 `.json` / `.json.gz` colocated caches generated by `rosdistro#221`+):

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
