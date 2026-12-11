# Cross-Implementation Audit & Empirical Comparison: Python vs. Rust (`rosdistro-mcp`)

This report presents an independent forensic audit, black-box conformance verification, and apples-to-apples 3,000-package `.json.gz` (colocated Shape A) benchmark comparing the **Python (`python/`)** and **Rust (`rust/`)** implementations of the ROS Distro Format 3 Extended Cache MCP Server against [`shared/mcp_contract.md`](shared/mcp_contract.md) (13 MCP Tools, 7 MCP Resources, 3 MCP Prompts, stateless offset pagination) and [`shared/rosdistro_cache_3.schema.json`](shared/rosdistro_cache_3.schema.json) (`ros-infrastructure/rosdistro#221` @ `03cc2b7f`).

> **Audit Integrity Guarantee**: Every metric in this document comes verbatim from freshly executed native test suites, black-box conformance runs, and sequential 100-iteration benchmarks against the exact same validated 3,000-package `.json.gz` dataset (`generate_scaled_fixtures.py --packages-per-distro 1000 --validate`). No numbers are estimated or extrapolated.

---

## 1. Executive Summary & Headline Scorecard

**Both implementations pass 100% of the black-box conformance suite (`5/5` suites covering 13 tools, 7 resources, 3 prompts, pagination, and strict Format 3 `.json`/`.json.gz` colocated Shape A validation), strictly reject legacy Format 3 YAML and `.json.zst` caches, operate 100% offline during queries with zero `zstd` runtime dependencies, and achieve `8/8` #1 canonical search relevance hits on the 3,000-package dataset.**

| Dimension | Python (`python/`) | Rust (`rust/`) | Comparison (Python vs. Rust) |
|---|---|---|---|
| **Audit Verdict** | **PASS** (0 issues) | **PASS** (0 issues) | Parity |
| **Schema (`rosdistro#221`) Byte-for-Byte Match** | Identical (`diff -q` exit 0) | Identical (`diff -q` exit 0) | Parity |
| **Clean Break (No YAML / Zstd / Legacy Shims)** | Verified (stdlib `gzip`; rejects `.yaml`/`.zst`) | Verified (`flate2` `zlib-rs`; rejects `.yaml`/`.zst`; zero `zstd` crates) | Parity |
| **Native Unit & Integration Tests** | **23 / 23** passed | **15 / 15** passed (0 warnings, `cargo fmt --check` clean) | Parity |
| **Black-Box Conformance (5 Suites)** | **5 / 5 PASS** (`26.031s` total) | **5 / 5 PASS** (`5.582s` total) | Rust **4.66x** faster overall (**44.54x** on `validate`) |
| **3k-Pkg Cold Startup (`/readyz`)** | `7.871s` | `0.970s` | Rust **8.11x** faster |
| **3k-Pkg `--prebuild` Time** | `5.354s` | `0.865s` | Rust **6.19x** faster |
| **3k-Pkg Prebuilt Artifact Size** | `26.195 MiB` (`27,467,776 B`) | `1.614 MiB` (`1,692,187 B`, Format V3 `postcard`+`gzip`) | Rust **16.23x** smaller |
| **3k-Pkg Prebuilt Startup (`/readyz`)** | `1.236s` | `0.166s` *(poll-quantum bounded)* | Rust **7.44x** faster |
| **3k-Pkg Cold Steady-State VmRSS** | `130.12 MiB` | `102.24 MiB` | Rust **21.4% lower** (`1.27x` less) |
| **3k-Pkg Prebuilt Steady-State VmRSS** | `99.80 MiB` | `45.37 MiB` | Rust **54.5% lower** (`2.20x` less) |
| **Prebuilt `search_packages` p50 / p95** | `7.877 ms` / `9.493 ms` | `2.449 ms` / `2.695 ms` | Rust **3.22x** p50 / **3.52x** p95 faster |
| **Prebuilt `get_package` p50 / p95** | `3.270 ms` / `3.689 ms` | `1.786 ms` / `1.922 ms` | Rust **1.83x** p50 / **1.92x** p95 faster |
| **Prebuilt `get_package_dependencies` p50 / p95** | `3.336 ms` / `6.939 ms` | `1.866 ms` / `3.715 ms` | Rust **1.79x** p50 / **1.87x** p95 faster |
| **Prebuilt `search_interfaces` p50 / p95** | `3.267 ms` / `3.699 ms` | `2.387 ms` / `2.975 ms` | Rust **1.37x** p50 / **1.24x** p95 faster |
| **Prebuilt `search_plugins` p50 / p95** | `3.240 ms` / `4.270 ms` | `1.819 ms` / `2.282 ms` | Rust **1.78x** p50 / **1.87x** p95 faster |
| **Prebuilt `search_system_dependencies` p50 / p95** | `3.306 ms` / `4.006 ms` | `1.883 ms` / `2.279 ms` | Rust **1.76x** p50 / **1.76x** p95 faster |
| **Canonical Query #1 Hit Rate (3k Pkgs)** | **8 / 8** | **8 / 8** | Parity (Rust shows stronger Top-2 recall) |
| **Source Code Size (Total / Non-Blank)** | `6,040` / `5,418` LOC (`14` files) | `8,755` / `8,103` LOC (`18` files) | Python **31.0% smaller** (`1.45x` fewer LOC) |
| **Runtime Binary / Dependency Footprint** | `8` direct runtime deps (stdlib `gzip`) + Python 3.13 + `libyaml` | `22.73 MiB` stripped binary (`23,833,752 B`, `25` direct deps, `0` `zstd` crates) | Single static-Rust distroless ELF binary |

**Bottom Line**: Moving both Format 3 caches and Rust prebuilt snapshots cleanly to gzip (`flate2` `zlib-rs` in Rust; stdlib `gzip` in Python) while eliminating `zstd` and remaining pre-`#221` shims shrank Rust's stripped release binary to **`22.73 MiB`**, accelerated Rust `--prebuild` to **`0.865s`** (`1.614 MiB` on disk, `45.37 MiB` steady-state RSS), and kept Python dependency-lean (`8` direct dependencies, `11.13s` `validate` suite via disjoint `oneOf`→`anyOf` schema optimization). **Rust (`rust/`)** remains the primary recommendation for production hosting, containers, CLI validation, and `stdio` agents, while **Python (`python/`)** remains an exemplary, compact (`-31.0%` LOC) `catkin_pkg`-backed reference implementation.

---

## 2. Independent Forensic Audit Verdict & Conformance Parity

### 2.1 Forensic Integrity Checklist

| Audit Check | Python (`python/`) | Rust (`rust/`) | Evidence |
|---|---|---|---|
| **Verbatim `rosdistro#221` Schema Bundle** | PASS | PASS | `diff -q shared/rosdistro_cache_3.schema.json python/src/rosdistro_mcp/schemas/rosdistro_cache_3.schema.json` and `diff -q shared/rosdistro_cache_3.schema.json rust/schemas/rosdistro_cache_3.schema.json` both exit `0`. |
| **Strict Format 3 JSON+Gzip Only** | PASS | PASS | Python (`validation.py`, `loader.py`): decodes `.json`/`.json.gz` via stdlib `gzip` with `\x1f\x8b` auto-detection for HTTP; explicitly rejects Zstandard magic (`\x28\xb5\x2f\xfd`) and `.yaml`/`.yaml.gz` Format 3 caches (`PyYAML` kept strictly for `index-v4.yaml`). Rust (`cache_format.rs`, `ingest.rs`): decodes via `flate2::read::MultiGzDecoder` (`zlib-rs`), explicitly rejects `.yaml`/`.yaml.gz`/`.yml`/`.yml.gz`/`.zst` and Zstandard magic (`serde-saphyr` restricted strictly to `index-v4.yaml`). |
| **No Legacy Schema Shims** | PASS | PASS | Zero matches for legacy truncation sentinel regexes, `_ignored`/`_rosindex_ignore`, `generated_at` repo-scan fallback, release-side interface path reads, or split top-level keys (`distribution_file`, `source_repo_resources`, `failed_source_repos`) in `python/src` and `rust/src`. |
| **Zero `zstd` Dependencies** | PASS | PASS | `python/pyproject.toml` uses stdlib `gzip` only (`8` direct deps). `rust/Cargo.toml` and `rust/Cargo.lock` contain zero `zstd` / `zstd-safe` / `zstd-sys` crates; `rust/src/prebuilt.rs` uses Format V3 `snapshot.postcard.gz` (`flate2`). |
| **Strict Draft 2020-12 Pre-Index Validation** | PASS | PASS | Python `Draft202012Validator` (`validation.py`) runs before `ingest_distro_cache`; Rust `jsonschema` 0.64 (`default-features = false`, `Draft::Draft202012`, `schema.rs`) validates parsed `serde_json::Value` before `build_distro_catalog`. Both reject all 10 invalid fixtures (`v2_cache.json`, `legacy_yaml_cache.yaml.gz`, `missing_generated_at.json`, `invalid_distribution_repo.json`, `empty_pkg_key.json`, `invalid_truncation.json`, `missing_package_path.json`, `missing_repo_ref.json`, `missing_config.json`, `extra_top_level_key.json`) plus `.json.zst`. |
| **100% Offline Queries (Zero Query-Time Network)** | PASS | PASS | `httpx` (`loader.py`) and `reqwest`+`rustls` (`ingest.rs`) are strictly confined to `--index-url` cache polling. `urls.py` / `urls.rs` perform pure deterministic URL synthesis. |
| **Pluggable Search Abstraction** | PASS | PASS | Python: `SearchBackend` & `SearchScorer` protocols (`scoring.py`). Rust: `trait SearchBackend: Send + Sync` (`search/mod.rs`) implemented by 5-index `TantivySearchBackend`. |
| **Container Packaging & Linkage** | PASS | PASS | Both 2-stage non-root Dockerfiles set `ROSDISTRO_MCP_HOST=0.0.0.0` / `ROSDISTRO_MCP_PORT=8000`. `ldd rust/target/release/rosdistro-mcp` links solely `libgcc_s.so.1`, `libm.so.6`, `libc.so.6` (zero OpenSSL or `libzstd` — compatible with `gcr.io/distroless/cc-debian12:nonroot`). |
| **Compiler / Test Hygiene** | PASS | PASS | Python: `23 / 23` pytest tests pass (`0` skipped). Rust: `15 / 15` unit & integration tests pass + `RUSTFLAGS="-D warnings" cargo check --all-targets` + `cargo fmt --check` clean. |

### 2.2 Black-Box Conformance Parity (`shared/conformance/run_conformance.py`)

Tested freshly against `shared/fixtures/` (5 Format 3 `.json`/`.json.gz` colocated Shape A distros including `generated_at`, self-describing metadata, `readme_filename`/`contributing_filename`, `msg`/`srv`/`action` definitions, `launch_summaries`, `plugin_definitions`, bare `truncation`, and `rosdep_resources`; **10** invalid fixtures + `.json.zst`; golden parity across all 13 tools, 7 resources, 3 prompts, and stateless pagination).

| Conformance Suite | Coverage | Python Result & Time | Rust Result & Time | Rust Speedup |
|---|---|---|---|---|
| `validate` | Valid `--cache-dir`, valid `--index-url`, positional `.json`/`.json.gz`, `.json.zst` rejection, all **10** invalid fixtures rejected non-zero with `stderr` (incl. `legacy_yaml_cache.yaml.gz`, `missing_generated_at.json`, `invalid_distribution_repo.json`, `empty_pkg_key.json`, `missing_package_path.json`, `invalid_truncation.json`), HTTP fail-fast on invalid startup | **PASS** (`11.134s`) | **PASS** (`0.250s`) | **44.54x** |
| `prebuild` | `--prebuild` artifact creation (Python SQLite v2 / Rust Format V3 `postcard`+`gzip`) + fresh HTTP boot from `--prebuilt-path` + MCP queries (`get_package`, `get_interface_details`, `get_system_dependency`) | **PASS** (`3.131s`) | **PASS** (`0.756s`) | **4.14x** |
| `http` | `/healthz`, `/readyz`, 13 tools / 7 resources / 3 prompts discovery, `.json`/`.json.gz` deduplication, golden parity (20 packages + plugin XML + launch summaries + interface defs + `truncation` + explicit doc filenames), stateless offset pagination across all paginated tools, `get_interface_details`, `search_plugins`, `search_system_dependencies`, `get_system_dependency` (`*` wildcard OS/version fallback), error semantics (`isError: true`), 7 resources + missing-resource errors, 3 prompts | **PASS** (`3.315s`) | **PASS** (`0.574s`) | **5.78x** |
| `reload` | `--index-url` default active ROS 2 filter, `*-cache.yaml.gz -> *-extended-cache.json.gz` derivation, `If-None-Match` 304 polling, live `.json.gz` hot reload (`snapshot_generation` bump), corrupt reload rejection keeping last-good snapshot live, `--distros all` with ROS 1 Noetic `docs_uri` | **PASS** (`6.893s`) | **PASS** (`3.808s`) | **1.81x** *(fixed sleep windows)* |
| `stdio` | `--transport stdio` stdout JSON-RPC hygiene + tools, resources, prompts | **PASS** (`1.558s`) | **PASS** (`0.194s`) | **8.03x** |
| **Total (5 / 5 Suites)** | **Full `shared/mcp_contract.md` verification** | **PASS (`26.031s`)** | **PASS (`5.582s`)** | **4.66x** |

---

## 3. Apples-to-Apples 3,000-Package `.json.gz` Benchmark

### 3.1 Test Environment & Shared Dataset Provenance

- **Host**: Linux `7.1.6-1rodete1-amd64` (`x86_64`), 24 CPU cores
- **Toolchains**: Python `3.13.18`, `rustc 1.96.1` (`--release`, `opt-level = 3`, `lto = "thin"`, `codegen-units = 1`, `strip = "symbols"`)
- **Dataset**: Generated once via `shared/fixtures/generate_scaled_fixtures.py --packages-per-distro 1000 --validate` and shared unmodified between sequential runs:
  - `humble-extended-cache.json.gz`: 1,000 packages, 412 repos, 40 rosdep keys (`111,741 B` / `109.1 KiB` gzip; `3,559,123 B` / `3.39 MiB` uncompressed JSON)
  - `jazzy-extended-cache.json.gz`: 1,000 packages, 433 repos, 40 rosdep keys (`112,647 B` / `110.0 KiB` gzip; `3,571,878 B` / `3.41 MiB` uncompressed JSON)
  - `rolling-extended-cache.json.gz`: 1,000 packages, 415 repos, 40 rosdep keys (`113,293 B` / `110.6 KiB` gzip; `3,571,700 B` / `3.41 MiB` uncompressed JSON)
  - **Total**: **3,000 packages**, **1,260 repositories**, **120 rosdep entries** (40/distro), plus interface definitions, launch summaries, pluginlib XMLs, and bare `truncation` metadata: `337,681 B` (`329.8 KiB`) across the 3 `.json.gz` files (`338,467 B` / `330.5 KiB` incl. `index-v4.yaml`) vs. `10,702,701 B` (`10.21 MiB`) uncompressed JSON (**31.7x** gzip compression ratio).
- **Harness Command**: `shared/conformance/run_benchmark.py --packages-per-distro 1000 --iterations 100`, run sequentially (Python first, then Rust). All latencies measure **full end-to-end Streamable HTTP + JSON-RPC + MCP client round-trip times** over `127.0.0.1`.

### 3.2 Startup, Prebuild, Disk Footprint & Memory (`VmRSS`)

| Metric | Python (`python/`) | Rust (`rust/`) | Advantage (Rust vs. Python) |
|---|---|---|---|
| **Cold startup to `/readyz` (`200`)** | `7.8705 s` | `0.9702 s` | **8.11x faster** |
| **Cold steady-state memory (`VmRSS`)** | `130.12 MiB` | `102.24 MiB` | **21.4% lower** (`1.27x` less RAM) |
| **`--prebuild` compile time** | `5.3536 s` | `0.8649 s` | **6.19x faster** |
| **Prebuilt artifact size on disk** | `26.195 MiB` (`27,467,776 B`) | `1.614 MiB` (`1,692,187 B`) | **16.23x smaller** |
| **Prebuilt startup to `/readyz` (`200`)** | `1.2358 s` | `0.1661 s`\* | **7.44x faster** |
| **Prebuilt steady-state memory (`VmRSS`)** | `99.80 MiB` | `45.37 MiB` | **54.5% lower** (`2.20x` less RAM) |

*\*Note on prebuilt startup timing*: `run_conformance.py:wait_for_readyz` polls `GET /readyz` every `0.15s` (150 ms). Rust's measured `0.1661s` is bounded by the first poll sleep interval after process spawn, whereas Python's `1.2358s` reflects Python interpreter startup + `mcp`/`starlette`/`uvicorn`/`catkin_pkg` module imports.

### 3.3 MCP Tool Query Latency — Prebuilt Server (`100` iterations each, 6 Tools)

| MCP Tool | Python p50 / p95 / mean (`min`–`max`) | Rust p50 / p95 / mean (`min`–`max`) | Speedup (p50 / p95 / mean) |
|---|---|---|---|
| `search_packages` | `7.877` / `9.493` / `7.068 ms` (`3.573`–`11.139`) | `2.449` / `2.695` / `2.416 ms` (`1.867`–`2.940`) | **3.22x** / **3.52x** / **2.93x** |
| `get_package` | `3.270` / `3.689` / `3.321 ms` (`3.028`–`4.414`) | `1.786` / `1.922` / `1.784 ms` (`1.660`–`2.002`) | **1.83x** / **1.92x** / **1.86x** |
| `get_package_dependencies` | `3.336` / `6.939` / `4.397 ms` (`3.024`–`8.084`) | `1.866` / `3.715` / `2.424 ms` (`1.690`–`3.942`) | **1.79x** / **1.87x** / **1.81x** |
| `search_interfaces` | `3.267` / `3.699` / `3.312 ms` (`3.032`–`4.735`) | `2.387` / `2.975` / `2.423 ms` (`1.910`–`3.386`) | **1.37x** / **1.24x** / **1.37x** |
| `search_plugins` | `3.240` / `4.270` / `3.453 ms` (`2.998`–`4.717`) | `1.819` / `2.282` / `1.898 ms` (`1.663`–`2.390`) | **1.78x** / **1.87x** / **1.82x** |
| `search_system_dependencies` | `3.306` / `4.006` / `3.437 ms` (`3.035`–`4.797`) | `1.883` / `2.279` / `1.958 ms` (`1.696`–`2.640`) | **1.76x** / **1.76x** / **1.76x** |

### 3.4 MCP Tool Query Latency — Cold-Started Server (`100` iterations each, 6 Tools)

| MCP Tool | Python p50 / p95 / mean (`min`–`max`) | Rust p50 / p95 / mean (`min`–`max`) | Speedup (p50 / p95 / mean) |
|---|---|---|---|
| `search_packages` | `8.275` / `10.191` / `7.399 ms` (`3.739`–`11.604`) | `2.401` / `2.754` / `2.407 ms` (`1.831`–`3.380`) | **3.45x** / **3.70x** / **3.07x** |
| `get_package` | `3.212` / `3.436` / `3.240 ms` (`3.004`–`4.599`) | `1.823` / `1.946` / `1.828 ms` (`1.705`–`2.088`) | **1.76x** / **1.77x** / **1.77x** |
| `get_package_dependencies` | `3.510` / `7.222` / `4.603 ms` (`3.056`–`9.821`) | `1.896` / `3.855` / `2.485 ms` (`1.726`–`4.062`) | **1.85x** / **1.87x** / **1.85x** |
| `search_interfaces` | `3.492` / `3.627` / `3.444 ms` (`3.065`–`3.856`) | `2.259` / `2.443` / `2.202 ms` (`1.812`–`2.658`) | **1.55x** / **1.48x** / **1.56x** |
| `search_plugins` | `3.483` / `4.607` / `3.688 ms` (`2.972`–`5.999`) | `1.763` / `2.199` / `1.858 ms` (`1.654`–`2.288`) | **1.98x** / **2.10x** / **1.98x** |
| `search_system_dependencies` | `3.167` / `3.936` / `3.329 ms` (`2.926`–`4.321`) | `1.899` / `2.377` / `1.975 ms` (`1.661`–`3.438`) | **1.67x** / **1.66x** / **1.69x** |

**Latency Observations**:
- Both servers deliver sub-4 ms p50 latencies on all single-entity, dependency, interface, plugin, and rosdep tools, with near-identical performance between cold-started and prebuilt modes.
- Because the benchmark harness uses Python's `mcp` Streamable HTTP client over loopback TCP (~1.5–1.7 ms fixed round-trip floor), Rust's server-side execution for `get_package`, `search_plugins`, and `search_system_dependencies` is sub-millisecond (`p50` 1.79–1.88 ms end-to-end).

---

## 4. Search Quality: Side-by-Side Top-5 Results on All 8 Canonical ROS Queries

Executed against `rolling` inside the 3,000-package `.json.gz` dataset (1,000 packages in `rolling` with interface definitions, launch summaries, and pluginlib XMLs indexed into BM25). Scores are engine-specific (SQLite FTS5 vs. Tantivy); ordering and separation margins are what matter.

| # | Canonical Query | Python (`SQLite FTS5 + RosQualityScorer`) Top-5 | Rust (`Tantivy + ROS Quality`) Top-5 |
|---|---|---|---|
| 1 | **`lidar slam`** | 1. **`slam_toolbox`** (`23.8921`)<br>2. `slam_suite_0233_msgs` (`21.2045`)<br>3. `slam_suite_0361_msgs` (`21.0244`)<br>4. `slam_suite_0009_msgs` (`20.9189`)<br>5. `slam_suite_0273_msgs` (`20.9189`) | 1. **`slam_toolbox`** (`71.3779`)<br>2. `slam_suite_0273_bringup` (`69.5827`)<br>3. `slam_suite_0009_bringup` (`68.8431`)<br>4. `slam_suite_0201_ros` (`64.2623`)<br>5. `slam_suite_0033` (`60.3132`) |
| 2 | **`apriltag fiducial`** | 1. **`apriltag_ros`** (`23.4602`)<br>2. `vision_suite_0203_msgs` (`18.9541`)<br>3. `vision_suite_0315_msgs` (`18.8633`)<br>4. `vision_suite_0131_msgs` (`18.7803`)<br>5. `vision_suite_0379_msgs` (`18.7686`) | 1. **`apriltag_ros`** (`165.7048`)<br>2. `vision_suite_0179` (`54.2370`)<br>3. `vision_suite_0067` (`51.8357`)<br>4. `vision_suite_0347` (`51.7357`)<br>5. `vision_suite_0187` (`50.0683`) |
| 3 | **`nav2 planner`** | 1. **`nav2_planner`** (`61.1145`)<br>2. **`nav2_core`** (`40.2611`)<br>3. `nav_suite_0130_core` (`24.9127`)<br>4. `nav_suite_0370_core` (`24.8317`)<br>5. `nav_suite_0290_core` (`24.3858`) | 1. **`nav2_planner`** (`215.8113`)<br>2. `nav2_msgs` (`129.6929`)<br>3. `nav2_bringup` (`108.2492`)<br>4. **`nav2_core`** (`105.9252`)<br>5. `nav2_bt_navigator` (`96.5027`) |
| 4 | **`differential drive controller`** | 1. **`diff_drive_controller`** (`19.5378`)<br>2. `control_suite_0221_msgs` (`15.7260`)<br>3. `control_suite_0141_msgs` (`15.7246`)<br>4. `control_suite_0045_msgs` (`15.7097`)<br>5. `control_suite_0285_msgs` (`15.5917`) | 1. **`diff_drive_controller`** (`188.4821`)<br>2. **`controller_interface`** (`112.6090`)<br>3. `control_suite_0045_ros` (`71.3483`)<br>4. `control_suite_0285_bringup` (`68.5553`)<br>5. `control_suite_0141_bringup` (`68.3916`) |
| 5 | **`pointcloud laser scan`** | 1. **`sensor_msgs`** (`30.5102`)<br>2. `lidar_suite_0220_msgs` (`22.7373`)<br>3. `lidar_suite_0380_msgs` (`22.5576`)<br>4. `lidar_suite_0172_msgs` (`22.4490`)<br>5. `lidar_suite_0260_msgs` (`22.2677`) | 1. **`sensor_msgs`** (`129.1676`)<br>2. **`pointcloud_to_laserscan`** (`112.1692`, `released: false`)<br>3. `lidar_suite_0220_msgs` (`52.8188`)<br>4. `lidar_suite_0380_msgs` (`52.4673`)<br>5. `lidar_suite_0172_msgs` (`52.2896`) |
| 6 | **`camera calibration`** | 1. **`camera_calibration`** (`39.5488`)<br>2. **`image_proc`** (`19.4181`)<br>3. `vision_suite_0203_msgs` (`15.5562`)<br>4. `vision_suite_0315_msgs` (`15.4807`)<br>5. `vision_suite_0131_msgs` (`15.4117`) | 1. **`camera_calibration`** (`204.9635`)<br>2. **`image_proc`** (`72.0362`)<br>3. `vision_suite_0171_msgs` (`55.9448`)<br>4. `vision_suite_0387_msgs` (`55.8072`)<br>5. `vision_suite_0123_msgs` (`55.1294`) |
| 7 | **`behavior tree navigation`** | 1. **`nav2_bt_navigator`** (`63.5375`)<br>*(strict AND: 1 total hit)* | 1. **`nav2_bt_navigator`** (`109.9964`)<br>2. `nav2_bringup` (`69.6041`)<br>3. `nav_msgs` (`52.8568`)<br>4. `desktop` (`36.2372`)<br>5. `nav2_msgs` (`30.1518`) |
| 8 | **`tf2 transforms`** | 1. **`tf2_ros`** (`119.1946`)<br>2. `legacy_tf_bridge` (`26.7026`, `deprecated: true`) | 1. **`tf2_ros`** (`244.0225`)<br>2. `legacy_tf_bridge` (`41.1674`, `deprecated: true`)<br>3. `desktop` (`36.1485`) |

### Search Quality Takeaways
- **100% #1 Precision Parity**: Both engines rank the exact canonical ROS package #1 on all 8 queries and strongly demote deprecated `legacy_tf_bridge` (`0.35x` multiplier: 4.5x behind `tf2_ros` in Python, 5.9x behind in Rust).
- **Enriched Content Indexing**: On `"nav2 planner"`, `packages_fts` / Tantivy indexes parsed pluginlib XML exports (`nav2_core::GlobalPlanner` in `nav_suite_*_core`) and launch summaries (`nav2_bringup` referencing `nav2_planner`).
- **Stronger Top-2/Top-5 Recall in Rust**: Rust's per-term `DisjunctionMaxQuery` + `6.0x` name weight + gentler quality multiplier surfaces unreleased `pointcloud_to_laserscan` at #2 on `"pointcloud laser scan"` (`112.17` vs. `52.82`) and `controller_interface` at #2 on `"differential drive controller"`.

---

## 5. Codebase, Packaging & Operational Footprint

| Metric | Python (`python/`) | Rust (`rust/`) | Notes |
|---|---|---|---|
| **Source Files / LOC (Total / Non-Blank / Non-Comment)** | `14` files — `6,040` / `5,418` / `5,330` LOC | `18` files — `8,755` / `8,103` / `7,683` LOC | Python is `31.0%` smaller (`1.45x` fewer LOC). |
| **Test Files / LOC (Total / Non-Blank)** | `7` files — `1,371` / `1,186` LOC (`23` tests) | `5` files — `1,411` / `1,316` LOC (`15` tests incl. 1 unit test in `src/`) | Both also pass the shared black-box conformance harness (`shared/conformance/`). |
| **Direct Runtime Dependencies** | **8** (stdlib `gzip`, zero external compression packages) | **25** (`flate2` `zlib-rs` for both caches and prebuilt snapshots; zero `zstd` crates) | Clean break to `.json.gz` + Format V3 `postcard`+`gzip` removed all `zstd` dependencies from both tracks. |
| **Resolved Rust Packages (`Cargo.lock`)** | — | `382` packages in `Cargo.lock` | Statically compiled into a single stripped ELF binary. |
| **Runtime Artifact Size** | Python 3.13 + `.venv` + `libyaml-0-2` | Single stripped binary: **`22.73 MiB`** (`23,833,752 B`) | Dropping `zstd-sys` trimmed `-827 KiB` from the stripped Rust release binary. |
| **Dynamic Shared Libraries (`ldd`)** | Python interpreter + C extensions (`_yaml`, `_sqlite3`) | `libgcc_s.so.1`, `libm.so.6`, `libc.so.6` only (pure-Rust `rustls` + `zlib-rs`) | Zero OpenSSL, `libz`, or `libzstd` runtime linkage in Rust. |
| **Dockerfile Stages & Runtime Base** | 2-stage (`python:3.13-slim` → `python:3.13-slim` + `libyaml-0-2`, `ROSDISTRO_MCP_HOST=0.0.0.0`, non-root `rosdistro`, built-in `HEALTHCHECK`) | 2-stage (`rust:1-slim-bookworm` → `gcr.io/distroless/cc-debian12:nonroot`, `ROSDISTRO_MCP_HOST=0.0.0.0`, Cargo fingerprint fix + `--help` check in builder) | Both exclude tests/caches via `.dockerignore`. |

---

## 6. Key Architectural & Decision Trade-Offs

Full details in [`DECISIONS.md`](DECISIONS.md):

1. **Storage & Prebuilt Architecture (`DEC-PY-012` vs. `DEC-RS-007`/`015`/`016`)**:
   - Python's SQLite schema v2 separates large blobs (`package_docs`, `interface_contents`, `rosdep_raw`) from summary rows and adds `plugins_fts` + `rosdeps_fts` — clean, SQL-inspectable, and file-or-directory compatible at `26.195 MiB` for 3,000 packages.
   - Rust's Prebuilt Format V3 (`PREBUILT_FORMAT_VERSION = 3`) stores `CatalogSnapshot` (with compact JSON strings for polymorphic `launch_summary`/`rosdep`) in `snapshot.postcard.gz` (`flate2` `zlib-rs`) alongside 5 zero-doc-store `MmapDirectory` Tantivy indexes per distro at **`1.614 MiB`** (**16.23x smaller**).
2. **Unified Gzip Compression (`DEC-PY-011` vs. `DEC-RS-013`)**:
   - Python uses stdlib `gzip` with zero external compression dependencies and rewrites provably disjoint nullable `oneOf` schema clauses to `anyOf` at compile time for faster Draft 2020-12 validation.
   - Rust uses pure-Rust `flate2` (`zlib-rs`) for both `.json.gz` Format 3 caches and `snapshot.postcard.gz` prebuilt artifacts, eliminating `zstd-sys` C compilation completely.
3. **Resource Template MIME Fidelity (`DEC-PY-015` vs. `DEC-RS-004`)**:
   - Rust dynamically serves `application/json` for `launch` and `text/plain` for `msg`/`srv`/`action` on `ros://distro/{distro}/package/{pkg}/interface/{kind}/{name}` (matching contract §5 verbatim); Python `mcp` 2.x's `@mcp.resource` template decorator limits a single template to static `mime_type="text/plain"`.
4. **ROS Spec Parsing (`DEC-PY-009`/`013` vs. `DEC-RS-003`/`014`)**:
   - Python reuses official `catkin_pkg` + stdlib `ElementTree` (`plugin_definitions`), minimizing upstream spec drift risk.
   - Rust runs native zero-copy `quick-xml` parsers for both `package.xml` and pluginlib XMLs with 100% golden parity and zero Python dependency.

---

## 7. Recommendation & Suggested Next Steps

### Verdict & Recommendation
- **Adopt Rust (`rust/`) as the primary production server, container image, and standalone CLI/stdio distribution**:
  - Rust wins every operational and scaling dimension by wide margins: **8.11x faster cold start** (`0.970s` vs. `7.871s`), **6.19x faster `--prebuild`** (`0.865s` vs. `5.354s`), **7.44x faster prebuilt start**, **16.23x smaller prebuilt artifact** (`1.614` vs. `26.195 MiB`), **54.5% lower prebuilt RAM** (`45.37` vs. `99.80 MiB`), **1.37x–3.22x faster MCP round-trips** across all 6 benchmarked tools, **44.54x faster `--validate-only` CLI**, dynamic interface resource MIME types, stronger Top-2 search recall, and a **`22.73 MiB`** distroless binary linking only `libc`/`libm`/`libgcc_s`.
- **Retain Python (`python/`) as the `catkin_pkg` reference oracle and rapid-prototyping track**:
  - Keep `python/` as a compact (`-31.0%` LOC) cross-validation oracle backed by official `catkin_pkg`, an ad-hoc SQLite-inspectable snapshot format, and a fast testbed for optional future Python semantic/embedding rerankers (`SearchScorer`).

### Suggested Next Steps
1. **Host Container Build & Smoke Verification**: Build and smoke-test both Dockerfiles on the host Docker daemon (commands in [`README.md`](README.md#host-docker-build--run-commands)), mounting Format 3 `.json.gz` fixtures and verifying `/healthz`, `/readyz`, and `/mcp`.
2. **Validate Against Real Full-Scale `rosdistro#221` Production Caches**: Run `--validate-only` and cold-start RSS/latency checks on both servers against real generated `rolling-extended-cache.json.gz` / `jazzy-extended-cache.json.gz` / `humble-extended-cache.json.gz` caches (especially checking unpruned `rosdep_resources` size and peak RSS).
3. **Close the Remaining Upstream Wishlist Item**: Follow up on [`V3_CACHE_WISHLIST.md`](V3_CACHE_WISHLIST.md) item `#3` (package-level `.md`/`.rst` doc fallback + matched package doc filenames).
4. **Optional Tuning**:
   - In Python: soften `RosQualityScorer`'s `released` weight relative to exact/name overlap so unreleased exact matches like `pointcloud_to_laserscan` surface in Top-5, and adopt per-read MIME types once `mcp` 2.x exposes `ReadResourceContents` on template decorators.
   - In Rust: run `cargo clippy --all-targets -- -D warnings` in CI where `clippy` is installed.
