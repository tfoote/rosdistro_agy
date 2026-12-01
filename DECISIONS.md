# Master Decision Log

This document records the baseline architectural decisions from the initial `/grill-me` design walkthrough, Milestone 0 contract decisions, and autonomous implementation rollups from both the Python and Rust teams.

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
- **Rationale**: Returning MCP `CallToolResult` with `isError: true` is standard across both Python `FastMCP` and Rust `rmcp`, enabling LLM agents to self-correct on typos cleanly.
- **Impact / Reversibility**: Verified by `shared/conformance/run_conformance.py`.

---

## Python Team Decisions

*(To be rolled up from `python/DECISIONS.md` in Milestone 2.)*

---

## Rust Team Decisions

*(To be rolled up from `rust/DECISIONS.md` in Milestone 2.)*

---

## Divergences & Trade-offs

*(To be synthesized in Milestone 2 alongside `COMPARISON.md`.)*
