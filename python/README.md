# `rosdistro-mcp` (Python Implementation)

Offline-capable Model Context Protocol (MCP) server for ROS Distro Format 3 extended caches (`<distro>-extended-cache.json(.gz)`), built with Python 3.11+, stdlib `gzip`, SQLite FTS5, `catkin_pkg`, `PyYAML` (`CSafeLoader`, used solely for `index-v4.yaml`), `jsonschema` (Draft 2020-12), and the official `mcp` Python SDK (`MCPServer`).

## Features

- **Format 3 JSON + Gzip Colocated Layout (Clean Break)**: Reads `.json` and `.json.gz` (standard RFC 1952 gzip) in the repository-centric colocated schema (`rosdistro#221`/`#222`/`#223`) strictly; rejects legacy Format 3 YAML and `.json.zst` caches.
- **100% offline self-contained queries**: Zero live GitHub, GitLab, Bitbucket, PyPI, Debian, or `rosdep` requests at index or query time.
- **Strict Draft 2020-12 contract validation**: Validates every Format 3 extended cache against the bundled `rosdistro_cache_3.schema.json` (or `--schema-path`) before indexing. Fails fast on `--validate-only`, `--prebuild`, and initial startup; rejects corrupt caches on live background refresh while continuing to serve the last known-good snapshot and surfacing the error on `GET /readyz`.
- **Rich Format 3 metadata**: Indexes self-describing distro metadata (`distribution_type`, `distribution_status`, `python_version`, `generated_at`), explicit `readme_filename` / `contributing_filename` doc link synthesis, structured `truncation` line counts, `source_failure` and per-package `release_failures`, `.msg`/`.srv`/`.action` interface definitions, parsed `launch_summaries`, `plugin_definitions` (`plugin_classes`), and `rosdep_resources` (with OS/version `*` wildcard resolution).
- **SQLite + FTS5 full-text & ROS-aware ranking**: Pre-tokenized `CamelCase`/`snake_case`/`kebab-case`/`::` identifier search across packages, interfaces, plugins, repos, and system dependencies, blended with BM25 and ROS quality signals (`released`, `dependants_count`, `stars`, `core_tier`, commit recency, and a `0.35x` deprecation penalty), with stateless offset/limit pagination.
- **Complete MCP surface**: **13 Tools**, **7 Resources** (`ros://distros` + 6 templates), and **3 Prompts**.
- **Dual transport & zero-downtime hot reload**: Stateless Streamable HTTP (`/mcp`) + `/healthz` + `/readyz` via Starlette/Uvicorn, plus `--transport stdio` with strict stderr-only logging. Supports remote `index-v4.yaml` `ETag`/`Last-Modified` polling, local `--cache-dir` mtime/SHA-256 refresh, and `--prebuild` / `--prebuilt-path` fast startup.

## Installation

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

## Usage

### Validate Format 3 Cache Files Strictly
```bash
rosdistro-mcp --validate-only --cache-dir ../shared/fixtures
rosdistro-mcp --validate-only ../shared/fixtures/rolling-extended-cache.json
rosdistro-mcp --validate-only ../shared/fixtures/humble-extended-cache.json.gz
```

### Prebuild SQLite FTS5 Index Artifact
```bash
rosdistro-mcp --prebuild --cache-dir ../shared/fixtures --prebuilt-path ./prebuilt/index.db
```

### Run Stateless Streamable HTTP Server
```bash
# From local cache directory:
rosdistro-mcp --transport http --host 127.0.0.1 --port 8000 --cache-dir ../shared/fixtures

# From prebuilt SQLite index (instant startup):
rosdistro-mcp --transport http --host 127.0.0.1 --port 8000 --prebuilt-path ./prebuilt/index.db --refresh-interval 0

# From remote index-v4.yaml with ETag polling every 15 minutes:
rosdistro-mcp --transport http --host 0.0.0.0 --port 8000 \
  --index-url https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml \
  --refresh-interval 900
```

### Run Local Offline `stdio` MCP Server
```bash
rosdistro-mcp --transport stdio --cache-dir ../shared/fixtures --refresh-interval 0
```

## Testing

```bash
.venv/bin/pytest -v tests
```

## Conformance Suite

```bash
../shared/conformance/.venv/bin/python ../shared/conformance/run_conformance.py \
  --server-cmd "$(pwd)/.venv/bin/rosdistro-mcp"
```
