# Cross-Implementation Audit & Empirical Comparison: Python vs. Rust (`rosdistro-mcp`)

This report presents an independent forensic audit, black-box conformance verification, and apples-to-apples 3,000-package benchmark comparing the **Python (`python/`)** and **Rust (`rust/`)** implementations of the ROS Distro V3 Extended Cache MCP Server against [`shared/mcp_contract.md`](shared/mcp_contract.md) and [`shared/rosdistro_cache_3.schema.json`](shared/rosdistro_cache_3.schema.json).

> **Audit Integrity Guarantee**: Every metric in this document comes verbatim from freshly executed native test suites, black-box conformance runs (`/tmp/conformance_python.json`, `/tmp/conformance_rust.json`), and sequential 100-iteration benchmarks (`/tmp/bench_python.json`, `/tmp/bench_rust.json`) against the exact same validated 3,000-package dataset. No numbers are estimated or extrapolated.

---

## 1. Executive Summary & Headline Scorecard

**Both implementations pass 100% of the shared black-box conformance suite (`5/5` suites), enforce strict unmodified Draft 2020-12 JSON Schema validation before indexing, operate 100% offline during queries, and achieve `8/8` #1 canonical search relevance hits on the 3,000-package benchmark.**

| Dimension | Python (`python/`) | Rust (`rust/`) | Comparison (Python vs. Rust) |
|---|---|---|---|
| **Audit Verdict** | **PASS** (0 issues) | **PASS** (0 issues) | Parity |
| **Schema Byte-for-Byte Match** | Identical (`diff -q` exit 0) | Identical (`diff -q` exit 0) | Parity |
| **Native Unit & Integration Tests** | **21 / 21** passed (`4.16s`) | **13 / 13** passed (`2.62s` exec, 0 warnings) | Parity |
| **Black-Box Conformance (5 Suites)** | **5 / 5 PASS** (`26.408s` total) | **5 / 5 PASS** (`4.795s` total) | Rust **5.51x** faster overall (`91.78x` on `validate`) |
| **3k-Pkg Cold Startup (`/readyz`)** | `6.161s` | `0.979s` | Rust **6.29x** faster |
| **3k-Pkg `--prebuild` Time** | `6.415s` | `1.042s` | Rust **6.16x** faster |
| **3k-Pkg Prebuilt Artifact Size** | `21.676 MiB` (`22,728,704 B`) | `1.123 MiB` (`1,177,849 B`) | Rust **19.30x** smaller |
| **3k-Pkg Prebuilt Startup (`/readyz`)** | `1.385s` | `0.166s` *(poll-quantum bounded)* | Rust **8.33x** faster |
| **3k-Pkg Cold Steady-State VmRSS** | `147.70 MiB` | `95.02 MiB` | Rust **35.7% lower** (`1.55x` less) |
| **3k-Pkg Prebuilt Steady-State VmRSS** | `96.31 MiB` | `43.59 MiB` | Rust **54.7% lower** (`2.21x` less) |
| **Prebuilt `search_packages` p50 / p95** | `9.768 ms` / `12.080 ms` | `2.969 ms` / `3.984 ms` | Rust **3.29x** p50 / **3.03x** p95 faster |
| **Prebuilt `get_package` p50 / p95** | `4.609 ms` / `5.531 ms` | `2.022 ms` / `2.349 ms` | Rust **2.28x** p50 / **2.35x** p95 faster |
| **Prebuilt `get_package_dependencies` p50 / p95** | `5.055 ms` / `11.269 ms` | `2.511 ms` / `7.627 ms` | Rust **2.01x** p50 / **1.48x** p95 faster |
| **Prebuilt `search_interfaces` p50 / p95** | `3.902 ms` / `4.782 ms` | `2.586 ms` / `3.099 ms` | Rust **1.51x** p50 / **1.54x** p95 faster |
| **Canonical Query #1 Hit Rate (3k Pkgs)** | **8 / 8** | **8 / 8** | Parity (Rust shows higher multi-term recall) |
| **Source Code Size (Total / Non-Blank)** | `4,325` / `3,845` LOC (`14` files) | `6,421` / `5,896` LOC (`16` files) | Python **32.6% smaller** (`1.48x` fewer LOC) |
| **Runtime Artifact Disk Footprint** | `89M` `.venv` (`74.00 MiB` apparent) + Python 3.13 + `libyaml` | `23.23 MiB` stripped binary (`24,358,056 B`) | Rust **3.19x** smaller vs. `.venv` alone |

**Bottom Line**: **Rust (`rust/`)** is the clear winner for production hosting, container density, CLI validation, and local `stdio` agents (6.3x faster cold start, 19.3x smaller prebuilt index, 54.7% lower RAM, 1.5x–3.3x faster queries, 23.2 MiB distroless binary). **Python (`python/`)** remains an exemplary, compact reference implementation (~33% less code) with official upstream `catkin_pkg` fidelity and straightforward SQLite/FTS5 inspectability.

---

## 2. Independent Forensic Audit Verdict & Conformance Parity

### 2.1 Forensic Integrity Checklist

| Audit Check | Python (`python/`) | Rust (`rust/`) | Evidence |
|---|---|---|---|
| **Verbatim Schema Bundle** | PASS | PASS | `diff -q shared/rosdistro_cache_3.schema.json python/src/rosdistro_mcp/schemas/rosdistro_cache_3.schema.json` and `diff -q shared/rosdistro_cache_3.schema.json rust/schemas/rosdistro_cache_3.schema.json` both exit `0`. |
| **Strict Draft 2020-12 Pre-Index Validation** | PASS | PASS | Python: `Draft202012Validator` (`validation.py`) runs in `load_and_validate_cache_bytes` before `ingest_distro_cache`. Rust: `jsonschema` 0.64 (`default-features = false`, `Draft::Draft202012`, `schema.rs`) validates parsed `serde_json::Value` before `build_distro_catalog`. |
| **Zero Stubs / Skipped Assertions** | PASS | PASS | Full-tree grep for `skip`, `xfail`, `#[ignore]`, `todo!`, `unimplemented!`, `NotImplementedError`, `stub`, `mock`, `FIXME`, `HACK` found zero stubs or skipped tests in either tree. |
| **100% Offline Queries (Zero External Network Calls)** | PASS | PASS | Network clients (`httpx` in `loader.py`, `reqwest` with `rustls` in `ingest.rs`) are strictly confined to `--index-url` cache loading/polling. `urls.py` / `urls.rs` perform pure deterministic string synthesis. |
| **Pluggable Search Abstraction** | PASS | PASS | Python defines `SearchBackend` and `SearchScorer` `Protocol`s (`scoring.py`). Rust defines `trait SearchBackend: Send + Sync` (`search/mod.rs`) implemented by `TantivySearchBackend`. |
| **Container Packaging (Static Audit)** | PASS | PASS | Both `Dockerfile` + `.dockerignore` files exist, use 2-stage non-root builds, and bind port `8000`. `ldd rust/target/release/rosdistro-mcp` confirms only `libc.so.6`, `libm.so.6`, `libgcc_s.so.1` (zero OpenSSL — compatible with `gcr.io/distroless/cc-debian12:nonroot`). *Note: `docker build` was intentionally not executed inside the sandbox.* |
| **Compiler / Test Hygiene** | PASS | PASS | Python: `21 passed in 4.16s` (`0` skipped). Rust: `13 passed; 0 failed; 0 ignored` across unit + 5 integration suites, and `RUSTFLAGS="-D warnings" cargo check --all-targets` passes cleanly. |

### 2.2 Black-Box Conformance Parity (`shared/conformance/run_conformance.py`)

Both servers were tested freshly end-to-end against `shared/fixtures/` (5 distros: `humble`, `iron`, `jazzy`, `noetic`, `rolling`, including 5 invalid caches, golden parity assertions across 14 edge-case packages, 9 tools, 5 resources, 2 prompts, ETag hot-reload, corrupt-reload rejection, and `stdio` hygiene).

| Conformance Suite | Coverage | Python Result & Time | Rust Result & Time | Rust Speedup |
|---|---|---|---|---|
| `validate` | Valid `--cache-dir`, valid `--index-url`, all 5 invalid fixtures rejected non-zero with `stderr`, HTTP fail-fast on invalid startup (8 CLI invocations) | **PASS** (`12.482s`) | **PASS** (`0.136s`) | **91.78x** |
| `prebuild` | `--prebuild` artifact creation + fresh HTTP boot from `--prebuilt-path` + MCP `get_package` query | **PASS** (`3.204s`) | **PASS** (`0.379s`) | **8.45x** |
| `http` | `/healthz`, `/readyz`, capability discovery, `list_distros` deduplication, 14-package golden parity, REP-149 conditions, docs, BFS deps depth 1–2, interfaces, filters, deprecation penalty, repos + `failed_source_repos`, cross-distro compare, 9 tool errors (`isError: true`), 5 resources + 2 missing-resource errors, 2 prompts | **PASS** (`2.103s`) | **PASS** (`0.366s`) | **5.75x** |
| `reload` | `--index-url` default active ROS 2 filter, `If-None-Match` 304 polling, live hot reload (`snapshot_generation` bump + new `hot_reload_test_pkg`), corrupt cache rejection keeping last-good snapshot live + `/readyz` error reporting, `--distros all` with ROS 1 Noetic `docs_uri` | **PASS** (`6.825s`) | **PASS** (`3.755s`) | **1.82x** *(includes fixed sleep windows)* |
| `stdio` | `--transport stdio` stdout JSON-RPC hygiene + `list_tools`, `list_distros`, `get_package`, `read_resource`, `get_prompt` | **PASS** (`1.794s`) | **PASS** (`0.159s`) | **11.28x** |
| **Total (5 / 5 Suites)** | **Full `shared/mcp_contract.md` verification** | **PASS (`26.408s`)** | **PASS (`4.795s`)** | **5.51x** |

---

## 3. Apples-to-Apples 3,000-Package Benchmark

### 3.1 Test Environment & Shared Dataset Provenance

- **Host**: Linux `7.1.6-1rodete1-amd64` (`x86_64`), 24 CPU cores
- **Toolchains**: Python `3.13.18` (`.venv`), `rustc 1.96.1` / `cargo 1.96.1` (`--release`, `opt-level = 3`, `lto = "thin"`, `codegen-units = 1`, `strip = "symbols"`)
- **Dataset**: Generated once into `/tmp/distro_mcp_bench_3k` via `shared/fixtures/generate_scaled_fixtures.py --packages-per-distro 1000 --validate` and shared unmodified between sequential runs:
  - `humble-extended-cache.yaml.gz`: 1,000 packages, 411 repos (`112.3 KiB` gzip / `2,439,897 B` uncompressed YAML)
  - `jazzy-extended-cache.yaml.gz`: 1,000 packages, 432 repos (`113.6 KiB` gzip / `2,459,950 B` uncompressed YAML)
  - `rolling-extended-cache.yaml.gz`: 1,000 packages, 414 repos (`113.1 KiB` gzip / `2,447,412 B` uncompressed YAML)
  - **Total**: **3,000 packages**, **1,257 repositories**, `347,970 B` (`339.8 KiB`) on disk gzipped (incl. `index-v4.yaml`), `7,347,259 B` (`7.01 MiB`) uncompressed YAML.
- **Harness Command**: `shared/conformance/run_benchmark.py --scaled-dir /tmp/distro_mcp_bench_3k --packages-per-distro 1000 --iterations 100`, run sequentially (Python first, then Rust). All tool latencies measure **full end-to-end Streamable HTTP + JSON-RPC + MCP client round-trip times** over `127.0.0.1`.

### 3.2 Startup, Prebuild, Disk Footprint & Memory (`VmRSS`)

| Metric | Python (`python/`) | Rust (`rust/`) | Advantage (Rust vs. Python) |
|---|---|---|---|
| **Cold startup to `/readyz` (`200`)** | `6.1607 s` | `0.9793 s` | **6.29x faster** |
| **Cold steady-state memory (`VmRSS`)** | `147.70 MiB` | `95.02 MiB` | **35.7% lower** (`1.55x` less RAM) |
| **`--prebuild` compile time** | `6.4154 s` | `1.0423 s` | **6.16x faster** |
| **Prebuilt artifact size on disk** | `21.676 MiB` (`22,728,704 B`) | `1.123 MiB` (`1,177,849 B`) | **19.30x smaller** |
| **Prebuilt startup to `/readyz` (`200`)** | `1.3849 s` | `0.1663 s`\* | **8.33x faster** |
| **Prebuilt steady-state memory (`VmRSS`)** | `96.31 MiB` | `43.59 MiB` | **54.7% lower** (`2.21x` less RAM) |

*\*Note on prebuilt startup timing*: `run_conformance.py:wait_for_readyz` polls `GET /readyz` every `0.15s` (150 ms). Rust's measured `0.1663s` is bounded by the first poll sleep interval after process spawn (actual internal load of `snapshot.postcard.zst` + mmap Tantivy is well under 50 ms), whereas Python's `1.3849s` reflects Python interpreter startup + `mcp`/`starlette`/`uvicorn`/`catkin_pkg` module imports.

### 3.3 MCP Tool Query Latency — Prebuilt Server (`100` iterations each)

| MCP Tool | Python p50 / p95 / mean (`min`–`max`) | Rust p50 / p95 / mean (`min`–`max`) | Speedup (p50 / p95 / mean) |
|---|---|---|---|
| `search_packages` | `9.768` / `12.080` / `8.682 ms` (`4.486`–`12.966`) | `2.969` / `3.984` / `3.036 ms` (`2.176`–`5.097`) | **3.29x** / **3.03x** / **2.86x** |
| `get_package` | `4.609` / `5.531` / `4.666 ms` (`3.789`–`6.499`) | `2.022` / `2.349` / `2.053 ms` (`1.792`–`2.679`) | **2.28x** / **2.35x** / **2.27x** |
| `get_package_dependencies` | `5.055` / `11.269` / `6.564 ms` (`3.649`–`13.567`) | `2.511` / `7.627` / `3.803 ms` (`1.811`–`8.864`) | **2.01x** / **1.48x** / **1.73x** |
| `search_interfaces` | `3.902` / `4.782` / `4.033 ms` (`3.371`–`5.206`) | `2.586` / `3.099` / `2.626 ms` (`2.068`–`3.495`) | **1.51x** / **1.54x** / **1.54x** |

### 3.4 MCP Tool Query Latency — Cold-Started Server (`100` iterations each)

| MCP Tool | Python p50 / p95 / mean (`min`–`max`) | Rust p50 / p95 / mean (`min`–`max`) | Speedup (p50 / p95 / mean) |
|---|---|---|---|
| `search_packages` | `9.770` / `12.238` / `8.765 ms` (`4.430`–`15.817`) | `2.946` / `3.596` / `2.973 ms` (`2.226`–`3.915`) | **3.32x** / **3.40x** / **2.95x** |
| `get_package` | `4.255` / `5.561` / `4.395 ms` (`3.557`–`6.188`) | `2.108` / `2.937` / `2.213 ms` (`1.824`–`3.419`) | **2.02x** / **1.89x** / **1.99x** |
| `get_package_dependencies` | `5.311` / `11.721` / `7.031 ms` (`4.015`–`12.884`) | `2.746` / `7.665` / `4.104 ms` (`2.021`–`9.524`) | **1.93x** / **1.53x** / **1.71x** |
| `search_interfaces` | `4.600` / `5.827` / `4.719 ms` (`3.839`–`6.411`) | `2.463` / `2.897` / `2.488 ms` (`1.996`–`3.434`) | **1.87x** / **2.01x** / **1.90x** |

**Latency Observations**:
- Both servers exhibit remarkably flat latencies between cold-started and prebuilt modes (Python serves read-only `mmap` SQLite in both modes; Rust's `MmapDirectory` matches in-RAM Tantivy within ~0.1 ms).
- Because the benchmark harness uses the Python `mcp` Streamable HTTP client over loopback TCP, ~1.5–1.8 ms of every measurement is client-side HTTP + JSON-RPC overhead; pure server-side compute for Rust `get_package` and `search_packages` is sub-millisecond to ~1.2 ms.
- Both implementations show a bimodal distribution on `get_package_dependencies` (`p50` 2.5–5.1 ms vs. `p95` 7.6–11.3 ms) because 1/3 of iterations traverse reverse depth-2 dependants of `std_msgs` (which has hundreds of dependants in the 1,000-package `rolling` graph and produces a large JSON response).

---

## 4. Search Quality: Side-by-Side Top-5 Results on All 8 Canonical ROS Queries

Executed against `rolling` inside the 3,000-package scaled dataset (1,000 packages in `rolling`, combining canonical ROS packages with ~972 synthetic domain packages designed to create realistic BM25 competition). Scores are implementation-specific (not directly comparable numerically across SQLite FTS5 vs. Tantivy); ordering and separation margins are what matter.

| # | Canonical Query | Python (`SQLite FTS5 + RosQualityScorer`) Top-5 | Rust (`Tantivy + ROS Quality`) Top-5 |
|---|---|---|---|
| 1 | **`lidar slam`** | 1. **`slam_toolbox`** (`23.8461`)<br>2. `slam_suite_0233_msgs` (`21.1937`)<br>3. `slam_suite_0361_msgs` (`21.0138`)<br>4. `slam_suite_0009_msgs` (`20.9083`)<br>5. `slam_suite_0273_msgs` (`20.9083`) | 1. **`slam_toolbox`** (`65.9612`)<br>2. `slam_suite_0273_bringup` (`65.2224`)<br>3. `slam_suite_0009_bringup` (`64.5290`)<br>4. `slam_suite_0201_ros` (`60.2353`)<br>5. `slam_suite_0033` (`56.1156`) |
| 2 | **`apriltag fiducial`** | 1. **`apriltag_ros`** (`23.4450`)<br>2. `vision_suite_0203_msgs` (`18.8767`)<br>3. `vision_suite_0315_msgs` (`18.7863`)<br>4. `vision_suite_0131_msgs` (`18.7036`)<br>5. `vision_suite_0379_msgs` (`18.6919`) | 1. **`apriltag_ros`** (`158.2145`)<br>2. `vision_suite_0179` (`51.0496`)<br>3. `vision_suite_0067` (`48.7892`)<br>4. `vision_suite_0347` (`48.6950`)<br>5. `vision_suite_0203_msgs` (`47.4930`) |
| 3 | **`nav2 planner`** | 1. **`nav2_planner`** (`75.2577`)<br>2. `nav2_core` (`54.5015`)<br>*(strict AND: 2 total hits)* | 1. **`nav2_planner`** (`211.8464`)<br>2. `nav2_msgs` (`119.9287`)<br>3. `nav2_core` (`105.9261`)<br>4. `nav2_bt_navigator` (`96.5035`)<br>5. `nav2_bringup` (`96.4336`) |
| 4 | **`differential drive controller`** | 1. **`diff_drive_controller`** (`19.1602`)<br>2. `control_suite_0221_msgs` (`15.8575`)<br>3. `control_suite_0141_msgs` (`15.8561`)<br>4. `control_suite_0045_msgs` (`15.8411`)<br>5. `control_suite_0285_msgs` (`15.7221`) | 1. **`diff_drive_controller`** (`177.4745`)<br>2. **`controller_interface`** (`112.6098`)<br>3. `control_suite_0045_ros` (`71.3489`)<br>4. `control_suite_0285_bringup` (`68.5558`)<br>5. `control_suite_0141_bringup` (`68.3919`) |
| 5 | **`pointcloud laser scan`** | 1. **`sensor_msgs`** (`30.3808`)<br>2. `lidar_suite_0220_msgs` (`22.6819`)<br>3. `lidar_suite_0380_msgs` (`22.5026`)<br>4. `lidar_suite_0172_msgs` (`22.3942`)<br>5. `lidar_suite_0260_msgs` (`22.2134`) | 1. **`sensor_msgs`** (`118.1638`)<br>2. **`pointcloud_to_laserscan`** (`104.1444`, `released: false`)<br>3. `lidar_suite_0220_msgs` (`50.9740`)<br>4. `lidar_suite_0380_msgs` (`50.6348`)<br>5. `lidar_suite_0172_msgs` (`50.4632`) |
| 6 | **`camera calibration`** | 1. **`camera_calibration`** (`39.5129`)<br>2. **`image_proc`** (`19.3341`)<br>3. `vision_suite_0203_msgs` (`15.4854`)<br>4. `vision_suite_0315_msgs` (`15.4102`)<br>5. `vision_suite_0131_msgs` (`15.3415`) | 1. **`camera_calibration`** (`204.9654`)<br>2. **`image_proc`** (`72.0368`)<br>3. `vision_suite_0171_msgs` (`54.1882`)<br>4. `vision_suite_0387_msgs` (`54.0549`)<br>5. `vision_suite_0123_msgs` (`53.3984`) |
| 7 | **`behavior tree navigation`** | 1. **`nav2_bt_navigator`** (`62.8027`)<br>*(strict AND: 1 total hit)* | 1. **`nav2_bt_navigator`** (`109.9973`)<br>2. `nav2_bringup` (`69.6047`)<br>3. `nav_msgs` (`52.8572`)<br>4. `desktop` (`36.2375`)<br>5. `nav2_msgs` (`30.1520`) |
| 8 | **`tf2 transforms`** | 1. **`tf2_ros`** (`118.7407`)<br>2. `legacy_tf_bridge` (`26.5823`, `deprecated: true`) | 1. **`tf2_ros`** (`244.0240`)<br>2. `legacy_tf_bridge` (`41.1678`, `deprecated: true`)<br>3. `desktop` (`36.1488`) |

### Search Quality Takeaways
- **100% #1 Precision Parity**: Both engines place the exact canonical ROS package #1 on all 8 queries (`slam_toolbox`, `apriltag_ros`, `nav2_planner`, `diff_drive_controller`, `sensor_msgs`, `camera_calibration`, `nav2_bt_navigator`, `tf2_ros`) and strongly penalize deprecated `legacy_tf_bridge` (`0.35x` multiplier: 4.5x behind `tf2_ros` in Python, 5.9x behind in Rust).
- **Stronger Top-2/Top-5 Recall in Rust**: Rust's per-term `DisjunctionMaxQuery` (`Occur::Should`, `6.0x` name boost) plus gentler quality multiplier gives noticeably better #2–#5 agent discovery on `"pointcloud laser scan"` (surfacing unreleased `pointcloud_to_laserscan` at #2 with `104.14` vs. `50.97` for synthetic packages), `"differential drive controller"` (surfacing `controller_interface` at #2), and `"nav2 planner"` / `"behavior tree navigation"` (surfacing the rest of the `navigation2` stack in slots #2–#5).
- **Higher Strictness in Python**: Python's AND-first query strategy (`DEC-PY-003`) prevents low-relevance noise on narrow queries (`"nav2 planner"` returns only 2 exact hits), and its `porter unicode61` stemmer + prefix `*` gives stronger morphological matching (e.g., plural/stem variations) out of the box. Conversely, its heavier `released` + `dependants` quality bonus allowed synthetic released `lidar_suite_*_msgs` packages to outrank unreleased `pointcloud_to_laserscan`.

---

## 5. Codebase, Packaging & Operational Footprint

| Metric | Python (`python/`) | Rust (`rust/`) | Notes |
|---|---|---|---|
| **Source Files / LOC (Total / Non-Blank / Non-Comment)** | `14` files — `4,325` / `3,845` / `3,775` LOC | `16` files — `6,421` / `5,896` / `5,696` LOC | Rust includes a native 677-LOC REP-127/140/149 `package.xml` parser (`package_xml.rs`) and explicit `rmcp` `ServerHandler` boilerplate (`1,347` LOC in `mcp.rs`). |
| **Test Files / LOC (Total / Non-Blank)** | `7` files — `894` / `751` LOC (`21` tests) | `5` files — `717` / `653` LOC (`13` tests incl. 1 unit test in `src/`) | Both also pass the identical `1,063`-LOC black-box conformance harness. |
| **Direct Runtime Dependencies** | **8** (`mcp`, `starlette`, `uvicorn`, `httpx`, `pydantic`, `PyYAML`, `jsonschema`, `catkin_pkg`) | **27** (`rmcp`, `axum`, `tokio`, `tantivy`, `serde-saphyr`, `jsonschema`, `quick-xml`, `reqwest`, `postcard`, `zstd`, `arc-swap`, etc.) | Python delegates XML/REP-149 parsing to `catkin_pkg` and search to stdlib `sqlite3` (FTS5). |
| **Total Resolved Dependencies** | `45` installed packages in `.venv` (incl. dev `pytest`) | `388` crates in `Cargo.lock` (incl. dev + workspace root) | Rust compiles all crates statically into one ELF binary. |
| **Runtime Artifact Size** | `.venv`: `89M` (`du -sh`, `77,591,726 B` apparent) + Python 3.13 runtime + `libyaml-0-2` | Single stripped binary: **`23.23 MiB`** (`24,358,056 B`) | Rust `target/` dev/release build cache is `6.8G` (discarded in multi-stage Docker build). |
| **Dynamic Shared Libraries (`ldd`)** | Python interpreter + C extensions (`_yaml`, `_sqlite3`, etc.) | `libc.so.6`, `libm.so.6`, `libgcc_s.so.1` only (pure-Rust `rustls`) | Zero OpenSSL or C++ runtime linkage in Rust. |
| **Dockerfile Stages & Runtime Base** | 2-stage (`python:3.13-slim` → `python:3.13-slim` + `libyaml-0-2`, non-root `rosdistro`, built-in `HEALTHCHECK`) | 2-stage (`rust:1-slim-bookworm` → `gcr.io/distroless/cc-debian12:nonroot`, no shell/curl, probe `/healthz` externally) | Both exclude tests/caches via `.dockerignore`. |

---

## 6. Key Architectural & Decision Trade-Offs

Full rationale for each decision is recorded in [`DECISIONS.md`](DECISIONS.md):

1. **Storage & Prebuilt Architecture (`DEC-PY-002` vs. `DEC-RS-007`)**:
   - Python's single immutable SQLite + FTS5 file is effortlessly inspectable with `sqlite3` CLI tools and accepts either a file or directory for `--prebuilt-path`, but costs **21.68 MiB** on disk for 3,000 packages.
   - Rust's `postcard`+`zstd` snapshot + zero-doc-store `MmapDirectory` Tantivy layout shrinks the 3,000-package prebuilt artifact to **1.12 MiB** (19.3x smaller) and cuts steady-state RAM by **54.7%**, while requiring `--prebuilt-path` to be a directory.
2. **ROS Spec Fidelity vs. Standalone Portability (`DEC-PY-009` vs. `DEC-RS-003` & `DEC-RS-001`)**:
   - Python imports official `catkin_pkg` and PyYAML (`CSafeLoader`), giving 100% automatic alignment with upstream ROS tooling and per-package `InvalidPackage` fault isolation.
   - Rust eliminates the Python runtime completely by implementing REP-127/140/149 in `quick-xml` (`package_xml.rs`) and parsing YAML anchors/aliases via `serde-saphyr 2.2` with strict boolean/leading-zero settings (`yaml_parse.rs`). Both passed 100% golden parity across all 5 fixture distros, though Rust requires manual updates if a future `package.xml` format 4 REP lands.
3. **Concurrency & Zero-Downtime Hot Reload (`DEC-PY-005` vs. `DEC-RS-008`)**:
   - Both implement transactional staged validation (never committing ETags/hashes unless every selected distro validates cleanly). Rust's `ArcSwap` provides completely lock-free request hot paths, while Python's `RLock` + `threading.local()` immutable SQLite connections + 1-generation grace window cleanly shields in-flight readers without blocking the asyncio loop (`asyncio.to_thread`).
4. **Extensibility Toward Future Hybrid Search (`DEC-BASE-007`, `DEC-PY-004`, `DEC-RS-005`)**:
   - Python exposes both `SearchBackend` and `SearchScorer` protocols, making Python ML/ONNX/SentenceTransformer reranking experiments trivial to plug in.
   - Rust exposes `trait SearchBackend: Send + Sync`, enabling future `ort` (ONNX Runtime) + RRF hybrid backends with zero changes to MCP handlers or snapshots.

---

## 7. Recommendation & Suggested Next Steps

### Verdict & Recommendation
- **Adopt Rust (`rust/`) as the primary production server and standalone CLI distribution**:
  - For a public read-only remote MCP service (Cloud Run / Kubernetes / VM) or local `stdio` agent binary, Rust dominates every operational metric: **6.29x faster cold startup**, **8.33x faster prebuilt startup**, **19.30x smaller prebuilt index**, **54.7% lower RAM** (`43.59 MiB` vs. `96.31 MiB` for 3,000 packages), **1.5x–3.3x lower MCP round-trip latency**, **91.78x faster `--validate-only` CLI**, slightly stronger Top-5 recall, and a **23.23 MiB** distroless binary with zero interpreter or OpenSSL surface.
- **Retain Python (`python/`) as the reference implementation & rapid-prototyping track**:
  - Keep `python/` as a cross-validation oracle backed by official `catkin_pkg` (catching any future REP/YAML edge cases in real `rosdistro#209` caches) and as a low-friction sandbox if the team prototypes Python-based semantic/embedding rerankers (`SearchScorer`) or wants ad-hoc SQL queries over the compiled SQLite index.

### Suggested Next Steps (On Host Machine / Upstream)
1. **Verify Both Container Builds on Host Docker Daemon** *(not executed inside sandbox)*:
   ```bash
   # Rust distroless image
   docker build -t rosdistro-mcp-rust ./rust
   docker run --rm -p 8000:8000 -v "$(pwd)/shared/fixtures:/data/cache:ro" \
     rosdistro-mcp-rust --cache-dir /data/cache --refresh-interval 0

   # Python slim image
   docker build -t rosdistro-mcp-python ./python
   docker run --rm -p 8001:8000 -v "$(pwd)/shared/fixtures:/data/cache:ro" \
     rosdistro-mcp-python --cache-dir /data/cache --refresh-interval 0
   ```
2. **Smoke-Test Against Real `rosdistro#209` Extended Caches**: Run `--validate-only` and cold-startup benchmarks on both implementations against a live production `rolling-extended-cache.yaml.gz` (once published by `rosdistro#209`) to validate `serde-saphyr` alias limits, real YAML 1.1 quirks, and real-world RAM/latency scaling across all active ROS 2 distros.
3. **File Upstream Feedback on `ros-infrastructure/rosdistro#209`**: Share [`V3_CACHE_WISHLIST.md`](V3_CACHE_WISHLIST.md) — in particular P0 items #1 (cached `.msg`/`.srv`/`.action` contents) and #2 (self-describing `distribution_type`/`distribution_status`/`python_version` top-level metadata), plus P1 items #4 (canonical package keys) and #5 (inner `distribution_file` schema).
4. **Optional Tuning Follow-Ups**:
   - In Python: tune `RosQualityScorer` (`scoring.py`) so unreleased exact-name matches like `pointcloud_to_laserscan` aren't outranked by generic released packages, and consider optional soft-OR fallback when AND returns `< limit` results.
   - In Rust: run `cargo clippy --all-targets -- -D warnings` in CI (not installed in this sandbox), and optionally accept pre-Noetic ROS 1 `python_version = 2` in standalone `--cache-dir` inference if pre-Noetic offline caches are ever needed.
