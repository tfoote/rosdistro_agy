# `rosdistro-mcp` (Python Implementation)

Offline-capable Model Context Protocol (MCP) server for ROS Distro V3 extended caches (`<distro>-extended-cache.yaml(.gz)`), built with Python 3.11+, SQLite FTS5, `catkin_pkg`, `PyYAML` (`CSafeLoader`), `jsonschema` (Draft 2020-12), and the official `mcp` Python SDK (`MCPServer`).

## Features

- **100% offline self-contained queries**: Zero live GitHub, GitLab, Bitbucket, PyPI, Debian, or `rosdep` requests at index or query time.
- **Strict Draft 2020-12 contract validation**: Validates every V3 extended cache against the bundled `rosdistro_cache_3.schema.json` (or `--schema-path`) before indexing. Fails fast on `--validate-only`, `--prebuild`, and initial startup; rejects corrupt caches on live background refresh while continuing to serve the last known-good snapshot and surfacing the error on `GET /readyz`.
- **SQLite + FTS5 full-text & ROS-aware ranking**: Pre-tokenized `CamelCase`/`snake_case`/`kebab-case` identifier search blended with BM25 and ROS ecosystem quality signals (`released`, `dependants_count`, `stars`, `core_tier`, commit recency, and a `0.35x` deprecation penalty).
- **Complete MCP surface**: 9 progressive-disclosure Tools, 5 Resources (`ros://distros` + 4 templates), and 2 Prompts.
- **Dual transport & zero-downtime hot reload**: Stateless Streamable HTTP (`/mcp`) + `/healthz` + `/readyz` via Starlette/Uvicorn, plus `--transport stdio` with strict stderr-only logging. Supports remote `index-v4.yaml` `ETag`/`Last-Modified` polling, local `--cache-dir` mtime/SHA-256 refresh, and `--prebuild` / `--prebuilt-path` fast startup.

## Installation

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
```

## Usage

### Validate V3 Cache Files Strictly
```bash
rosdistro-mcp --validate-only --cache-dir ../shared/fixtures
rosdistro-mcp --validate-only ../shared/fixtures/rolling-extended-cache.yaml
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
.venv/bin/pytest tests
```

## Conformance Suite

```bash
../shared/conformance/.venv/bin/python ../shared/conformance/run_conformance.py \
  --server-cmd "$(pwd)/.venv/bin/rosdistro-mcp"
```
