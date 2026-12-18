# ROS Distro V3 Cache MCP Server — Canonical Contract

This document is the **single source of truth** for both the Python (`python/`) and Rust (`rust/`) MCP server implementations and the shared black-box conformance/benchmark suite (`shared/conformance/`). Both implementations MUST match this contract identically.

**Format 3 Wire Format (Clean Break)**: Format 3 extended caches use the **repository-centric colocated schema** (`rosdistro#221` / `#222` / `#223`, `extended_cache_refactor` @ `4d5bf7c3`: simplified static base schema with `vcs_repository_base`, `permanent_failure_retry_delta`, `anyOf` nullable objects, and per-repo `release_failures`) and are **strictly JSON / gzip-compressed JSON** (`.json` and `.json.gz`, standard RFC 1952 gzip). YAML Format 3 extended caches (`*-extended-cache.yaml(.gz)`) and legacy `.json.zst` Format 3 caches are NOT supported. Upstream `index-v4.yaml` remains YAML.

---

## 1. CLI Contract

Both binaries (`rosdistro-mcp` in Python and `rosdistro-mcp` in Rust) MUST expose the following identical CLI flags:

| Flag | Type / Values | Default | Behavior |
|---|---|---|---|
| `--transport` | `http` \| `stdio` | `http` | Transport mode (`http` = stateless Streamable HTTP + ops routes; `stdio` = JSON-RPC over stdin/stdout). |
| `--host` | string | `127.0.0.1` | Bind address for `--transport http`. |
| `--port` | integer | `8000` | Bind port for `--transport http`. |
| `--cache-dir` | path (optional) | `None` | Local directory containing `<distro>-extended-cache.json` and/or `<distro>-extended-cache.json.gz` files (env: `ROSDISTRO_MCP_CACHE_DIR`). |
| `--index-url` | string (optional) | `None` | `http://`, `https://`, `file://`, or local filesystem path to `index-v4.yaml` (or v2/v3 index; env: `ROSDISTRO_INDEX_URL`). If neither `--cache-dir`, `--index-url`, nor `--prebuilt-path` is given, default to `https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml`. |
| `--distros` | CSV or `all` (optional) | `None` | Comma-separated distro names (e.g. `humble,jazzy,rolling`) or `all` (env: `ROSDISTRO_MCP_DISTROS`). See §1.2 for default selection rules. |
| `--refresh-interval` | integer (seconds) | `900` | Background polling interval in seconds. `0` disables background refresh (env: `ROSDISTRO_MCP_REFRESH_INTERVAL`). |
| `--schema-path` | path (optional) | bundled `rosdistro_cache_3.schema.json` | Override path to JSON Schema Draft 2020-12 file used for strict cache validation. |
| `--prebuilt-path` | path (optional) | `None` | Path to prebuilt index artifact (file or directory depending on implementation; env: `ROSDISTRO_MCP_PREBUILT_PATH`). When passed without `--prebuild`, load immediately on startup; when passed with `--prebuild`, write the prebuilt artifact here. |
| `--data-dir` | path (optional) | `None` | Persistent data directory for auto-prebuilt indexes isolated per source/distro/schema fingerprint (`<data-dir>/prebuilt/<fingerprint>/`) and optional `<data-dir>/config.json` (env: `ROSDISTRO_MCP_DATA_DIR`). Designed for local agent plugins (`${PLUGIN_DATA}`). |
| `--config-file` | path (optional) | `None` | Optional JSON configuration file supporting flat settings (`index_url`, `cache_dir`, `distros`, `refresh_interval`, `prebuilt_path`, `schema_path`) and named `profiles` with `active_profile` (env: `ROSDISTRO_MCP_CONFIG`). Precedence: CLI > env > config file > defaults. |
| `--profile` | string (optional) | `None` | Named profile inside `config.json` to activate (env: `ROSDISTRO_MCP_PROFILE`). |
| `--prebuild` | boolean flag | `false` | Ingest, strictly validate, compile prebuilt artifact to `--prebuilt-path` (or `<data-dir>/prebuilt/<fingerprint>/` if `--data-dir` is given without `--prebuilt-path`, else `./prebuilt`), and exit `0` (or non-zero on error) without starting the server. |
| `--validate-only` | boolean flag | `false` | Validate all resolved cache files strictly against `--schema-path` and exit `0` if valid, or non-zero with format/JSONPath error details on `stderr` if invalid. Accepts optional positional `[CACHE_FILES...]` OR discovers caches via `--cache-dir` / `--index-url`. |

### 1.1 Stdout Hygiene (`--transport stdio`)
When `--transport stdio` is active, **`stdout` MUST contain ONLY valid newline-delimited MCP JSON-RPC messages**. All startup logs, warnings, validation diagnostics, and debug messages MUST go exclusively to `stderr`.

### 1.2 Cache Source Discovery & `--distros` Filtering
1. **Local Directory Mode (`--cache-dir` without `--index-url`)**:
   - Scan `--cache-dir` ONLY for files matching `<distro>-extended-cache.json` and `<distro>-extended-cache.json.gz`.
   - Deduplicate by `<distro>`: if both `<distro>-extended-cache.json` and `<distro>-extended-cache.json.gz` exist in `--cache-dir`, prefer the uncompressed `.json` file (matching `rosdistro._find_local_cache_file`), and index `<distro>` once.
   - Ignore `index-v4.yaml`, legacy `<distro>-cache.yaml(.gz)`, deprecated `<distro>-extended-cache.yaml(.gz)`, and deprecated `<distro>-extended-cache.json.zst` files in `--cache-dir` unless explicitly using `--index-url`.
   - If `--distros` is omitted or `all`: load all discovered `<distro>` caches. If `--distros` is a CSV list: load only those distros; fail fast if any named distro is missing from `--cache-dir`.
2. **Index Mode (`--index-url`)**:
   - Load index YAML (supports `index` version `2`, `3`, and `4`).
   - Resolve relative URLs against the directory/base URL of `--index-url`, preserving any `?query` suffix from `--index-url`.
   - For each distro in `index.distributions`:
     - Cache URL = `extended_distribution_cache` if explicitly present (MUST end in `.json` or `.json.gz`); otherwise auto-derive from `distribution_cache` via `_derive_extended_cache_url`:
       - `*-cache.yaml.gz` → `*-extended-cache.json.gz`
       - `*-cache.yaml` → `*-extended-cache.json`
       - `*.yaml.gz` → `*-extended.json.gz`
       - `*.yaml` → `*-extended.json`
       - otherwise `<base>-extended` (preserving `?query`).
   - **Default `--distros` selection in Index Mode** (when `--distros` is omitted):
     - If index version `>= 4` and distros have `distribution_type` / `distribution_status`, select ONLY distributions where:
       `distribution_type == "ros2"` AND `distribution_status in {"active", "rolling", "prerelease"}`
       (explicitly excluding `"end-of-life"` such as `iron` and `"ros1"` distros such as `noetic`).
     - If `--distros all`: select all distributions in the index.
     - If `--distros` is a CSV list: select exactly those distributions (fail fast if any named distro is absent from the index).
   - If both `--index-url` and `--cache-dir` are passed and `--index-url` references local relative cache files, resolve relative URLs against `--index-url`'s base; if `--cache-dir` also exists, implementations may optionally read/cache matching `<distro>-extended-cache.json(.gz)` locally only when `--index-url` is not overridden by newer remote `ETag`.
3. **`--validate-only` File Format Rule**:
   - Only `.json` and `.json.gz` Format 3 payloads are valid. Reject any YAML payload (including `<distro>-extended-cache.yaml(.gz)`) and any Zstandard payload (`.json.zst` or Zstd magic bytes `0x28 0xB5 0x2F 0xFD`) with a non-zero exit code and descriptive error message on `stderr`.
4. **Gzip Decompression Requirement**:
   - Upstream `rosdistro` compresses `.json.gz` as standard RFC 1952 gzip (via Python stdlib `gzip`). Both Python (stdlib `gzip`) and Rust (`flate2::read::MultiGzDecoder`) decoders MUST decode standard and multi-member gzip streams, and HTTP loaders should detect gzip by `\x1f\x8b` magic bytes to handle CDNs/servers that set `Content-Encoding: gzip` transparently.

### 1.3 Default Distro Resolution Rule (in Tools)
When an MCP tool accepts an optional `distro` argument and the caller omits it or passes `null`:
1. Return `"rolling"` if `"rolling"` is in the loaded distros.
2. Otherwise return the first loaded distro in priority order: `["rolling", "lyrical", "kilted", "jazzy", "humble"]`.
3. Otherwise return the alphabetically first loaded distro.

---

## 2. Lifecycle, Validation, and Ops HTTP Endpoints

### 2.1 Fail-Fast vs. Live Background Reload
- **Strict Validation Rule**: Every Format 3 cache payload (`.json` or `.json.gz`) MUST be parsed as JSON and strictly validated against `shared/rosdistro_cache_3.schema.json` using JSON Schema Draft 2020-12 **before** indexing. Format 3 YAML and `.json.zst` are NOT accepted.
- **Initial Startup, `--validate-only`, and `--prebuild`**: **Fail fast**. On any gzip/JSON parse error, non-JSON/YAML/zstd Format 3 input, missing file/HTTP error, or schema validation failure, log the failing distro/file and schema JSONPath/error message to `stderr` and exit with a non-zero exit code.
- **Live Background Refresh (`--refresh-interval > 0`)**:
  - For HTTP/HTTPS sources: poll `index-v4.yaml` (if in Index Mode) and each selected distro cache URL (even if `index-v4.yaml` returns `304`), using `If-None-Match` (`ETag`) and `If-Modified-Since` (`Last-Modified`) headers to skip unchanged files (`304 Not Modified`). Commit new validator headers ONLY after every selected distro succeeds.
  - For local `--cache-dir` / `file://` sources: check file mtime + SHA-256 content hash; skip rebuild if unchanged.
  - On valid change: build the new index snapshot off the request hot path and swap atomically (`snapshot_generation += 1`, update `loaded_at`, `last_refresh_status = "ok"`, `last_refresh_error = null`).
  - On invalid reload (network error, gzip/JSON error, or Draft 2020-12 schema failure): **reject the invalid cache, keep serving the last known-good snapshot** (HTTP `/readyz` remains `200`, `snapshot_generation` unchanged), set `last_refresh_status = "error"`, and populate `last_refresh_error` with a descriptive message naming the failing distro/file and schema violation.

### 2.2 HTTP Routes (`--transport http`)
- `POST /mcp` (and Streamable HTTP endpoint methods on `/mcp` per MCP Streamable HTTP spec, `stateless_http=True`, JSON responses enabled).
- `GET /healthz`:
  - Always returns HTTP `200`, `Content-Type: application/json`:
    ```json
    {"status": "ok"}
    ```
- `GET /readyz`:
  - Returns HTTP `200` when a valid snapshot is loaded (`snapshot_generation >= 1`), else HTTP `503`.
  - `Content-Type: application/json` body:
    ```json
    {
      "status": "ready",
      "distros": ["humble", "jazzy", "rolling"],
      "snapshot_generation": 1,
      "loaded_at": "2026-12-01T05:00:00Z",
      "last_refresh_status": "ok",
      "last_refresh_error": null
    }
    ```
  - Field rules:
    - `status`: `"ready"` (when HTTP 200) or `"not_ready"` (when HTTP 503).
    - `distros`: sorted list of loaded distribution names.
    - `snapshot_generation`: integer starting at `1` on initial load (`0` if not ready), incremented by `1` on every successful hot-reload swap.
    - `loaded_at`: RFC-3339 / ISO-8601 UTC timestamp (`...Z`) when the active snapshot was loaded (`null` if not ready).
    - `last_refresh_status`: `"ok"` | `"error"` | `"pending"`.
    - `last_refresh_error`: string or `null`.

---

## 3. V3 Cache Extraction, `package.xml`, Plugins, Launch, Rosdep & URL Rules

All indexing is **100% self-contained to the Format 3 extended cache** (plus `index-v4.yaml` metadata when loaded via index). Never make live external HTTP calls to GitHub/GitLab/rosdep/PyPI/Debian during indexing or query execution.

### 3.1 Self-Describing Distribution Metadata
Resolve `distribution_type`, `distribution_status`, and `python_version` per distro in priority order:
1. Top-level fields in the Format 3 JSON cache (`distribution_type`, `distribution_status`, `python_version`) whenever present and non-null.
2. Fallback to `index-v4.yaml` distribution fields when loaded via `--index-url` and omitted/null in the cache JSON.
3. Fallback heuristic if still absent:
   - `distribution_type`: `"ros1"` if distro name is in the closed historical ROS 1 set `{"boxturtle", "cturtle", "diamondback", "electric", "fuerte", "groovy", "hydro", "indigo", "jade", "kinetic", "lunar", "melodic", "noetic"}`, else `"ros2"`.
   - `python_version`: `2` if `distribution_type == "ros1"` and distro != `"noetic"`, else `3`.
   - `distribution_status`: `"rolling"` if distro == `"rolling"`, else `null`.

### 3.2 Source & Release Merge (`rosindex` `discovery.py` Parity)
Top-level `release_platforms` provides the merged platform map directly (`{os_name: [codename, ...]}`). For each repository `repo_name` in top-level `repositories`:
1. **Checkout / VCS fields** (from `repositories[repo_name].distribution`, `metadata`, `source_failure`, and `release_failures`):
   - When `distribution` is present, select repository spec in priority order: `source` → `doc` (when `config.fallback_src_to_doc` is true or `release` is absent) → `release` → `doc`.
   - Normalize non-null `source_failure` (`failed_info`) to `{"url": str, "version": str | null, "failed_at": str, "permanent": bool | null, "error": str | null}` (defaulting omitted optional fields to `null`).
   - Normalize optional `release_failures` (`{pkg_name: failed_release_entry}`) into a package-name-sorted map where each value is `{"url": str, "version": str | null, "tag": str | null, "failed_at": str, "permanent": bool | null, "error": str | null}` (defaulting omitted optional fields to `null`; `{}` when absent).
   - When `distribution` is absent/null and `source_failure` is present (failed-only repository entry), synthesize `uri = source_failure.url`, `vcs_type = "git"`, `version = source_failure.version or "HEAD"`, `released = false`, `failed_info = source_failure`.
   - When `distribution` and `source_failure` are both absent/null and `release_failures` is non-empty (release-failure-only repository entry), let `first` be the entry for the lexicographically first package key in `release_failures`, and synthesize `uri = first.url`, `vcs_type = "git"`, `version = first.tag or first.version or "HEAD"`, `released = false`, `failed_info = null`.
   - `uri`: `spec.url`.
   - `vcs_type`: `spec.type` (default `"git"`).
   - `released`: `true` if `"release"` block exists in `distribution`, else `false`.
   - `release_version`: `distribution.release.version` if present, else `null`.
   - `version`: for `source`/`doc`, `spec.version` (falling back to `metadata.ref` if `spec.version` is `null`, `"HEAD"`, or `"REMOTE_HEAD"`); for release-only repos, `distribution.release.tags.release` expanded for the package if available, else `distribution.release.version`.
   - `ref`: `metadata.ref` if present, else `null`.
   - `status`: `distribution.status` (`"developed"`, `"maintained"`, `"unmaintained"`, `"end-of-life"`, or `null`).
   - `status_description`: `distribution.status_description` (or `null`).
   - If `metadata` has `ignored` or `rosindex_ignore` truthy, skip indexing packages from this repository.
2. **Canonical colocated package extraction & merge**:
   - Per schema `$defs/repository_entry` and `$defs/package_entry`, keys under `repositories[repo_name].packages` are canonical ROS package names (`^[a-zA-Z0-9][a-zA-Z0-9._-]*$`), each containing optional `"source"` (requiring `package_path`, `""` for repo root) and/or `"release"` resource maps.
   - **Cross-repo moved/split packages**: If a package has `"source"` in `repo_b` and `"release"` in `repo_a`, prefer the `"source"` repository (`repo_b`) as the canonical package owner, merging missing/null fallback fields (`package.xml`, `README.md`, `CHANGELOG.rst`) and `released` / `release_version` metadata from `repo_a.packages[pkg].release`, and do not let `repo_a`'s release-only entry overwrite `repo_b`'s source entry.
   - **Package-level `release_failure` lookup**: For each indexed package `P`, attach `release_failure` from its canonical owner repository's `release_failures[P]` if present, else fall back to the lexicographically first repository whose `release_failures` contains `P` (covering moved/split packages whose release failed in another repository), else `null`. Note that `release_failures[P]` may coexist with a cached `packages[P].release["package.xml"]` (e.g., when fetching optional release resources such as `README.md` or `CHANGELOG.rst` failed); the package MUST still be indexed normally while exposing its coexisting `release_failure`.
   - **Defensive scanner-field ingestion**: Because the simplified static `rosdistro_cache_3.schema.json` allows pluggable scanner extensions via `additionalProperties` on `source_package_resources` (`string | array | object | null`) and `repository_metadata` (`true`), both servers MUST ignore unknown third-party scanner keys and defensively check runtime JSON types on built-in scanner-owned fields (`README.md`, `CHANGELOG.rst`, `readme`, `readme_filename`, `contributing`, `contributing_filename`, `launch_files`, `msg_files`, `srv_files`, `action_files`, `msg_definitions`, `srv_definitions`, `action_definitions`, `plugin_definitions`, `launch_summaries`) without failing ingestion or search indexing.
   - Within a repository, for packages with a `"source"` object: prefer `source`, merging missing/null fields (`package.xml`, `README.md`, `CHANGELOG.rst`) from `release` (local or cross-repo). Interface path lists (`launch_files`, `msg_files`, `srv_files`, `action_files`) are read strictly from `source`.
   - For packages with `"release"` only (and no `"source"` in any repository): use `release` resources, set `package_path` to `""` if `len(release_pkgs) == 1` else `pkg_name`, and expand `distribution.release.tags.release` for `browse_ref`/`raw_ref` (using `distribution.release.url` / `type` when available).
   - Replace literal `:{version}` in `package.xml` (if present) with `release_version.split("-")[0]` (or `"0.0.0"`).
   - **Repo-root README fallback**: If a package has `package_path` in `("", ".")` and no package-level `README.md`, fall back to `metadata.readme` (setting `readme_source = "repo_root"`). Otherwise `readme_source` is `"package"` (from `source`) or `"release"` (from `release`) or `null`.
   - **Structured Truncation Metadata (NO legacy sentinel regex)**:
     - Read `truncation` maps (`{"kept_lines": int, "total_lines": int}` — no leading underscore):
       - Package `README.md`: read `source.truncation["README.md"]` when `readme_source == "package"`, or `release.truncation["README.md"]` when `readme_source == "release"`, or `metadata.truncation["readme"]` when `readme_source == "repo_root"`.
       - Package `CHANGELOG.rst`: read `"CHANGELOG.rst"` from the `truncation` map of whichever resource dict (`source` or `release`) provided `changelog`.
       - Repo `contributing`: read `metadata.truncation["contributing"]`.
     - Expose `truncated: true` + `kept_lines: int` + `total_lines: int` when a `truncation` entry is present, and `truncated: false` + `kept_lines: null` + `total_lines: null` when absent. Do NOT match `"Truncated content at N of M lines"` regexes.

### 3.3 `package.xml` Parsing (REP-127 / REP-140 / REP-149)
Both Python (`catkin_pkg`) and Rust (`quick-xml`) MUST produce identical parsed results:
- **Condition evaluation context** (format 3 `condition="..."` attributes):
  - `ROS_DISTRO` = `<distro_name>`
  - `ROS_VERSION` = `"1"` if resolved `distribution_type == "ros1"` else `"2"`
  - `ROS_PYTHON_VERSION` = `str(resolved python_version)`
  - Supports `$VAR == VALUE`, `$VAR != VALUE`, `<`, `<=`, `>`, `>=`, `and`, `or`, parentheses, and quoted/unquoted literals per REP-149. Dependencies whose `condition` evaluates to `false` MUST be excluded.
- **Fields**:
  - `name`, `version`
  - `description`: collapse runs of whitespace with `' '.join(text.split())`
  - `licenses`: list of all `<license>` texts in document order (trimmed)
  - `maintainers`: `[{"name": trimmed_text, "email": attr_or_null}]`
  - `authors`: `[{"name": trimmed_text, "email": attr_or_null}]`
  - `urls`: `[{"type": attr_or_"website", "url": trimmed_text}]`
  - `build_type`: `<export><build_type>` text (default `"catkin"` if absent)
  - `is_deprecated`: `true` if `<export><deprecated>` tag exists (even if empty `<deprecated/>`), else `false`
  - `deprecated`: trimmed `<export><deprecated>` text if tag exists (`""` for empty tag), else `null`
  - `plugins`: `[{"tag": elem.tag, "plugin": elem.attrib["plugin"]}]` for all `<export>` children carrying a `plugin` attribute
  - **Normalized dependency roles (`by_tag`)** — sorted unique strings per role after condition evaluation:
    - `build_depend`: `<build_depend>` + `<depend>`
    - `build_export_depend`: `<build_export_depend>` + `<depend>` + (format 1 `<run_depend>`)
    - `buildtool_depend`: `<buildtool_depend>`
    - `buildtool_export_depend`: `<buildtool_export_depend>`
    - `exec_depend`: `<exec_depend>` + `<depend>` + (format 1 `<run_depend>`)
    - `doc_depend`: `<doc_depend>`
    - `test_depend`: `<test_depend>`
  - **Dependency partition**:
    - `all_deps` = union of all 7 active role lists
    - `ros` = sorted unique `dep` in `all_deps` where `dep` exists as a package in the same distro catalog
    - `system` = sorted unique `dep` in `all_deps` where `dep` does NOT exist in the same distro catalog

### 3.4 Pluginlib XML Parsing (`plugin_definitions`)
For each package with `plugin_definitions` (`{xml_path: xml_str | null}`):
- Iterate `(xml_path, xml_str)` where `xml_str` is a non-null XML string.
- Parse XML supporting both `<library path="...">` as the root element and `<class_libraries><library path="...">...</library></class_libraries>`. (If `<library>` omits `path`, `library_path = null`; trim non-empty `path`.)
- For every `<class>` child element inside `<library>`:
  - `xml_path`: string (relative POSIX key from `plugin_definitions`)
  - `library_path`: `str | null` (from enclosing `<library path="...">`)
  - `type`: trimmed `type` attribute (`""` if missing)
  - `base_class_type`: trimmed `base_class_type` attribute (`""` if missing)
  - `name`: trimmed `name` attribute if present and non-empty, else defaults to `type`
  - `description`: `' '.join(desc_text.split())` from `<description>` child element (`""` if absent or empty)
- Deduplicate/preserve elements and sort deterministically by `(xml_path, base_class_type, name, type)`.
- If an XML string is malformed, log a warning to `stderr` and skip that XML file rather than failing ingestion.

### 3.5 Interface Definitions & Launch Summaries
- **`msg_definitions`, `srv_definitions`, `action_definitions`**: maps `{rel_path: str | null}` inside `repositories.<repo>.packages.<pkg>.source`.
  - `has_definition = definitions_map.get(path) is not None` (an empty string `""` counts as present if non-null, though typical files are non-empty).
- **`launch_summaries`**: map `{rel_path: launch_summary | null}` matching `$defs/launch_summary`:
  - `format`: `"python"` | `"xml"` | `"yaml"`
  - `description`: `str | null`
  - `args`: `[{"name": str, "default": str | null, "description": str | null, "choices": list[str] | null}]`
  - `nodes`: `[{"package": str | null, "executable": str | null, "plugin": str | null, "name": str | null}]`
  - `includes`: `list[str]`
  - `has_summary = launch_summaries.get(path) is not None`. When `has_summary == true`, `arg_count = len(summary.args)`, `node_count = len(summary.nodes)`, `include_count = len(summary.includes)`, `format = summary.format`; when `false`, `format = null` and counts are `0`.

### 3.6 Rosdep Resolution Extraction (`rosdep_resources`)
When top-level `rosdep_resources` is present in a distro cache:
- `has_rosdep = true`; `rosdep_key_count = len(rosdep_resources.keys)`. (If omitted, `has_rosdep = false`, `rosdep_key_count = 0`.)
- For each key `K` in `rosdep_resources.keys`:
  - `raw`: object or `null`
  - `resolved`: object mapping `os_name -> {os_version -> {installer -> spec} | null}`
  - `platforms`: sorted unique OS keys in `resolved` (`sorted(resolved.keys())`)
  - `installers`: sorted unique installer keys across all non-null `{os_version -> dict}` blocks in `resolved` (excluding `null` version-masked entries)
  - `description`: deterministic first non-empty trimmed `description` string inside `packages.<pkg>.description` scanning `["debian", "ubuntu"]` first, then remaining OSes in alphabetical order, iterating sorted `os_version`, sorted `installer`, and sorted `package` keys (or `null` if none)
  - `dependants`: sorted list of ROS package names in this distro whose `dependencies.system` contains `K` (`dependants_count = len(dependants)`)
- **OS/Version Filter Rule** (for `get_system_dependency`, matching `rosdistro.Distribution.get_rosdep_resolved`):
  - If `os_name` is `null` and `os_version` is `null`: return full `resolved`.
  - If `os_name` is provided:
    - `os_entry = resolved[os_name]` if `os_name in resolved` else `resolved.get("*")`
    - If `os_version` is `null`: return `{os_name: os_entry}` if `os_entry is not None` else `{}`.
    - If `os_version` is provided:
      - If `isinstance(os_entry, dict)` and (`os_version in os_entry` or `"*" in os_entry`): `ver_val = os_entry[os_version]` if `os_version in os_entry` else `os_entry["*"]`; return `{os_name: {os_version: ver_val}}`.
      - Else if `os_name != "*"` and `isinstance(resolved.get("*"), dict)`: let `wild = resolved["*"]`; if `os_version in wild` or `"*" in wild`: `ver_val = wild[os_version]` if `os_version in wild` else `wild["*"]`; return `{os_name: {os_version: ver_val}}`.
      - Else return `{}`.

### 3.7 Derived Dependency Graph & `core_tier`
- **Reverse dependencies (`dependants`)**: For each package `P` in distro `D`, `dependants` is the sorted list of unique packages `Q` in distro `D` whose `dependencies.ros` contains `P`. `dependants_count = len(dependants)`.
- **`core_tier` classification**: Compute transitive closures over `dependencies.ros` starting from `["ros_core", "ros_base", "desktop", "desktop_full"]` in that exact priority order. A package's `core_tier` is the **first** root metapackage in that priority list whose transitive dependency set includes the package (inclusive of the root metapackage itself), or `null` if none.

### 3.8 Deterministic URL Synthesis
Let `clean_uri` normalize `git@host:owner/repo(.git)` → `https://host/owner/repo`, `git://host/path(.git)` → `https://host/path`, and strip trailing `/` and trailing `.git` from `http(s)://` URIs.
Let `browse_ref` be:
- For source/doc repos: `source.version` (or `doc.version`), falling back to `metadata.ref` if `version` is `null`/`"HEAD"`/`"REMOTE_HEAD"`.
- For release-only repos: `release.tags.release` expanded with `{package}`, `{version}`, `{upstream_version}` (`version.split('-')[0]`), falling back to `release.version`.
Let `raw_ref` be `metadata.ref` if non-empty, else `browse_ref`.
Let `pkg_subpath` be `package_path.strip("/")` (empty if `""` or `"."`).

| Host | Repo `browse_uri` | Repo `raw_uri` |
|---|---|---|
| `github.com` (`<owner>/<repo>`) | `https://github.com/{owner}/{repo}/tree/{browse_ref}` | `https://raw.githubusercontent.com/{owner}/{repo}/{raw_ref}` |
| `gitlab.com` (`<path>`) | `https://gitlab.com/{path}/-/tree/{browse_ref}` | `https://gitlab.com/{path}/-/raw/{raw_ref}` |
| `bitbucket.org` (`<owner>/<repo>`) | `https://bitbucket.org/{owner}/{repo}/src/{browse_ref}` | `https://bitbucket.org/{owner}/{repo}/raw/{raw_ref}` |
| Other hosts | `clean_uri` | `null` |

- Package `browse_uri` = `{repo_browse_uri}/{pkg_subpath}` if `pkg_subpath` else `{repo_browse_uri}` (for non-GitHub/GitLab/Bitbucket fallback hosts, keep `clean_uri`).
- Package `raw_uri` = `{repo_raw_uri}/{pkg_subpath}` if `repo_raw_uri` and `pkg_subpath` else `{repo_raw_uri}`.
- File / interface / plugin XML / doc URLs (given relative path `rel_path` within package, e.g. `msg/LaserScan.msg`, `global_planner_plugin.xml`, `README.md`):
  - `browse_uri`: `{pkg_browse_uri}/{rel_path}` (for standard hosts)
  - `raw_uri`: `{pkg_raw_uri}/{rel_path}` (or `null` if `pkg_raw_uri` is `null`).
  - For repo-root `contributing` (or repo-root `readme` when `readme_source == "repo_root"`): `{repo_browse_uri}/{filename}` and `{repo_raw_uri}/{filename}`, where `filename` uses `metadata.readme_filename` / `metadata.contributing_filename` whenever present and non-empty, falling back to RST content heuristic (`.. `, `` `_ ``, `::\n` → `README.rst` / `CONTRIBUTING.rst`, else `README.md` / `CONTRIBUTING.md`) only when omitted/null.
- **`docs_uri`**:
  - If resolved `distribution_type == "ros1"`: `https://docs.ros.org/en/{distro}/api/{pkg}/html/`
  - Otherwise (all ROS 2 / default): `https://docs.ros.org/en/{distro}/p/{pkg}/`

### 3.9 Interface Short Name Extraction
For each relative path in `msg_files`, `srv_files`, `action_files`, `launch_files`:
- `msg_files` (`kind: "msg"`): stem without `.msg` (e.g. `msg/LaserScan.msg` → `name: "LaserScan"`).
- `srv_files` (`kind: "srv"`): stem without `.srv` (e.g. `srv/ClearEntireCostmap.srv` → `name: "ClearEntireCostmap"`).
- `action_files` (`kind: "action"`): stem without `.action` (e.g. `action/NavigateToPose.action` → `name: "NavigateToPose"`).
- `launch_files` (`kind: "launch"`): filename without `.launch.py` / `.launch.xml` / `.launch.yaml` / `.launch.yml` / `.launch` / `.py` / `.xml` / `.yaml` / `.yml` (e.g. `launch/navigation_launch.py` → `name: "navigation_launch"`).

---

## 4. MCP Tools (13 Required Tools)

Every tool returns a single `TextContent` item containing a serialized JSON object (`json.dumps` / `serde_json::to_string`).
**Error semantics**: When a requested `distro`, `package`, `repo`, interface `path`, or rosdep `key` does not exist—or `rosdep_resources` is absent in `get_system_dependency`—or an argument fails validation (`limit <= 0`, `limit > 100`, `offset < 0`, `dependants_limit <= 0`, `dependants_limit > 500`, `dependants_offset < 0`, `get_package_dependencies.limit` not in `1..=500`, invalid `direction`, `depth` not in `1..=3`, invalid `kind`)—return an MCP tool error (`CallToolResult` with `isError: true`) containing a descriptive JSON or text message.

### 4.1 `list_distros()`
- **Arguments**: none.
- **Returns**:
```json
{
  "default_distro": "rolling",
  "distros": [
    {
      "name": "humble",
      "distribution_type": "ros2",
      "distribution_status": "active",
      "python_version": 3,
      "package_count": 28,
      "repo_count": 14,
      "failed_repo_count": 2,
      "release_failure_count": 2,
      "has_rosdep": true,
      "rosdep_key_count": 6,
      "plugin_count": 2,
      "interface_definition_count": 18,
      "launch_summary_count": 6,
      "release_platforms": {"ubuntu": ["jammy"]},
      "config_summary": {
        "fallback_src_to_doc": true,
        "rosdep_enabled": true,
        "enabled_release_resources": ["package.xml", "README.md", "CHANGELOG.rst"],
        "enabled_source_resources": ["package.xml", "README.md", "CHANGELOG.rst", "launch_files", "msg_files", "srv_files", "action_files", "msg_definitions", "srv_definitions", "action_definitions", "plugin_definitions", "launch_summaries"],
        "enabled_source_metadata": ["stars", "description", "tags", "last_commit_time", "contributing", "readme"]
      },
      "last_updated": "2026-12-01T00:00:00Z"
    }
  ]
}
```
(`distros` sorted by name; `last_updated` = required top-level `generated_at` in the Format 3 cache; `failed_repo_count` = number of repositories with non-null `source_failure`; `release_failure_count` = total number of per-package entries across all `repositories.<repo>.release_failures` maps in the distro; `plugin_count` = total parsed `plugin_classes` across all packages in distro; `interface_definition_count` = total non-null definitions across `msg_definitions`, `srv_definitions`, `action_definitions`; `launch_summary_count` = total non-null entries in `launch_summaries`.)

### 4.2 `search_packages`
- **Arguments**:
  - `query: str = ""`
  - `distro: str | None = None` (uses §1.3 default if omitted/null)
  - `released_only: bool = False`
  - `build_type: str | None = None` (exact case-insensitive match)
  - `license: str | None = None` (case-insensitive substring match against any element of `licenses`)
  - `maintainer: str | None = None` (case-insensitive substring match against maintainer `name` or `email`)
  - `tag: str | None = None` (case-insensitive exact match against repo `tags`)
  - `core_tier: str | None = None` (exact case-insensitive match: `"ros_core"`, `"ros_base"`, `"desktop"`, `"desktop_full"`)
  - `has_msgs: bool | None = None` (`true` => `msg_count > 0`, `false` => `msg_count == 0`, `null` => ignore)
  - `has_srvs: bool | None = None`
  - `has_actions: bool | None = None`
  - `has_launch: bool | None = None`
  - `has_plugins: bool | None = None` (`true` => `plugin_count > 0`, `false` => `plugin_count == 0`, `null` => ignore)
  - `exclude_deprecated: bool = False`
  - `limit: int = 10` (must be `1..=100`)
  - `offset: int = 0` (must be `>= 0`; if `offset >= total_matches`, returns `results: []`, `has_more: false`, `next_offset: null`)
- **Returns**:
```json
{
  "distro": "rolling",
  "query": "lidar slam",
  "total_matches": 1,
  "offset": 0,
  "limit": 10,
  "has_more": false,
  "next_offset": null,
  "results": [
    {
      "name": "slam_toolbox",
      "version": "2.8.1",
      "repo": "slam_toolbox",
      "description": "...",
      "build_type": "ament_cmake",
      "licenses": ["LGPL-2.1"],
      "released": true,
      "deprecated": false,
      "core_tier": null,
      "stars": 2400,
      "tags": ["slam", "lidar", "mapping", "ros2"],
      "dependants_count": 3,
      "last_commit_time": "2026-11-20T12:00:00Z",
      "msg_count": 0,
      "srv_count": 3,
      "action_count": 0,
      "launch_count": 2,
      "plugin_count": 0,
      "score": 12.34
    }
  ]
}
```
(Deterministic ordering across pages: `(score DESC, name ASC)` with no duplicates or gaps. BM25 indexes interface definition contents, launch summary descriptions/args/nodes, and parsed plugin classes in addition to name/repo/description/tags/readme/interfaces/maintainers/authors.)

### 4.3 `get_package`
- **Arguments**: `package: str`, `distro: str | None = None`
- **Returns**:
```json
{
  "distro": "rolling",
  "name": "nav2_planner",
  "version": "1.3.0",
  "repo": "navigation2",
  "package_path": "nav2_planner",
  "description": "...",
  "build_type": "ament_cmake",
  "licenses": ["Apache-2.0"],
  "maintainers": [{"name": "Steve Macenski", "email": "stevenmacenski@gmail.com"}],
  "authors": [{"name": "Steve Macenski", "email": "stevenmacenski@gmail.com"}],
  "urls": [{"type": "website", "url": "https://navigation.ros.org"}],
  "deprecated": null,
  "is_deprecated": false,
  "released": true,
  "release_version": "1.3.0-1",
  "release_failure": null,
  "core_tier": null,
  "plugins": [{"tag": "nav2_core", "plugin": "${prefix}/global_planner_plugin.xml"}],
  "plugin_classes": [
    {
      "xml_path": "global_planner_plugin.xml",
      "library_path": "nav2_navfn_planner",
      "name": "nav2_navfn_planner/NavfnPlanner",
      "type": "nav2_navfn_planner::NavfnPlanner",
      "base_class_type": "nav2_core::GlobalPlanner",
      "description": "Navfn global planner plugin computing Dijkstra/A* paths on 2D costmaps."
    }
  ],
  "dependencies": {
    "ros": ["nav2_core", "rclcpp"],
    "system": ["eigen"],
    "by_tag": {
      "build_depend": ["..."],
      "build_export_depend": ["..."],
      "buildtool_depend": ["ament_cmake"],
      "buildtool_export_depend": [],
      "exec_depend": ["..."],
      "doc_depend": [],
      "test_depend": ["..."]
    }
  },
  "dependants_count": 2,
  "repo_metadata": {
    "uri": "https://github.com/ros-navigation/navigation2.git",
    "vcs_type": "git",
    "version": "main",
    "ref": "...",
    "stars": 3100,
    "tags": ["navigation", "ros2"],
    "description": "...",
    "status": "maintained",
    "last_commit_time": "2026-11-28T10:00:00Z"
  },
  "interfaces": {
    "msg_files": [{"path": "...", "name": "...", "browse_uri": "...", "raw_uri": "...", "has_definition": true}],
    "srv_files": [{"path": "...", "name": "...", "browse_uri": "...", "raw_uri": "...", "has_definition": true}],
    "action_files": [{"path": "...", "name": "...", "browse_uri": "...", "raw_uri": "...", "has_definition": true}],
    "launch_files": [
      {
        "path": "launch/navigation_launch.py",
        "name": "navigation_launch",
        "browse_uri": "...",
        "raw_uri": "...",
        "has_summary": true,
        "format": "python",
        "arg_count": 3,
        "node_count": 2,
        "include_count": 1
      }
    ]
  },
  "docs": {
    "has_readme": true,
    "readme_truncated": false,
    "readme_kept_lines": null,
    "readme_total_lines": null,
    "readme_source": "package",
    "has_changelog": true,
    "changelog_truncated": false,
    "changelog_kept_lines": null,
    "changelog_total_lines": null,
    "has_contributing": true,
    "contributing_truncated": false,
    "contributing_kept_lines": null,
    "contributing_total_lines": null
  },
  "links": {
    "docs_uri": "https://docs.ros.org/en/rolling/p/nav2_planner/",
    "browse_uri": "https://github.com/ros-navigation/navigation2/tree/main/nav2_planner",
    "raw_uri": "https://raw.githubusercontent.com/ros-navigation/navigation2/<ref>/nav2_planner"
  }
}
```
(`docs.contributing_truncated`, `docs.contributing_kept_lines`, and `docs.contributing_total_lines` reflect repo-level `metadata.truncation["contributing"]`; all `*_truncated`, `*_kept_lines`, and `*_total_lines` fields are required.)

### 4.4 `get_package_docs`
- **Arguments**:
  - `package: str`
  - `distro: str | None = None`
  - `include_readme: bool = True`
  - `include_changelog: bool = False`
  - `include_contributing: bool = False`
- **Returns**:
```json
{
  "distro": "rolling",
  "package": "slam_toolbox",
  "repo": "slam_toolbox",
  "readme": {
    "present": true,
    "source": "package",
    "truncated": true,
    "kept_lines": 100,
    "total_lines": 185,
    "content": "...",
    "browse_uri": "...",
    "raw_uri": "..."
  },
  "changelog": null,
  "contributing": null
}
```
(When `include_*` is `false`, that field is `null`. When `include_*` is `true` and absent in cache, return `{"present": false, "source": null, "truncated": false, "kept_lines": null, "total_lines": null, "content": null, "browse_uri": null, "raw_uri": null}`. When `present: true` and not truncated, `truncated: false, kept_lines: null, total_lines: null`.)

### 4.5 `get_package_dependencies`
- **Arguments**:
  - `package: str`
  - `distro: str | None = None`
  - `direction: str = "both"` (`"forward"` | `"reverse"` | `"both"`)
  - `depth: int = 1` (`1..=3`)
  - `limit: int = 100` (`1..=500`; applies independently to `forward.ros` and `reverse.dependants`)
  - `offset: int = 0` (`>= 0`; applies independently to `forward.ros` and `reverse.dependants`)
- **Returns**:
```json
{
  "distro": "rolling",
  "package": "nav2_bt_navigator",
  "direction": "both",
  "depth": 1,
  "offset": 0,
  "limit": 100,
  "forward": {
    "total_ros": 1,
    "has_more": false,
    "next_offset": null,
    "ros": [{"name": "nav2_msgs", "depth": 1, "tags": ["build_depend", "build_export_depend", "exec_depend"]}],
    "system": ["behaviortree_cpp_v3"],
    "by_tag": {
      "build_depend": ["..."],
      "build_export_depend": ["..."],
      "buildtool_depend": ["ament_cmake"],
      "buildtool_export_depend": [],
      "exec_depend": ["..."],
      "doc_depend": [],
      "test_depend": []
    }
  },
  "reverse": {
    "total_dependants": 1,
    "has_more": false,
    "next_offset": null,
    "dependants": [{"name": "nav2_bringup", "depth": 1}]
  }
}
```
- When `direction == "forward"`, `"reverse"` is `null`. When `direction == "reverse"`, `"forward"` is `null`.
- For `depth > 1`, BFS over `dependencies.ros` / `dependants` avoiding cycles and recording minimum `depth` per reachable package. `forward.system` contains sorted unique external dependencies across visited packages (up to `depth - 1` hops, i.e., deps of all visited ROS packages). For `depth > 1` transitive ROS deps, `tags` lists the roles on the edge(s) reaching that node (or `[]` if aggregated).
- `forward.ros` and `reverse.dependants` MUST be deterministically sorted by `(depth ASC, name ASC)` prior to applying `[offset : offset + limit]`.

### 4.6 `search_interfaces`
- **Arguments**:
  - `query: str = ""` (empty string enumerates all interfaces matching `kind`)
  - `distro: str | None = None`
  - `kind: str | None = None` (`"msg"` | `"srv"` | `"action"` | `"launch"` | `null`)
  - `include_content: bool = False`
  - `limit: int = 20` (`1..=100`)
  - `offset: int = 0` (`>= 0`)
- **Returns**:
```json
{
  "distro": "rolling",
  "query": "NavigateToPose",
  "kind": null,
  "total_matches": 1,
  "offset": 0,
  "limit": 20,
  "has_more": false,
  "next_offset": null,
  "results": [
    {
      "package": "nav2_msgs",
      "repo": "navigation2",
      "kind": "action",
      "name": "NavigateToPose",
      "path": "action/NavigateToPose.action",
      "browse_uri": "...",
      "raw_uri": "...",
      "has_definition": true,
      "has_summary": false,
      "definition": null,
      "launch_summary": null,
      "score": 14.2
    }
  ]
}
```
(`definition` and `launch_summary` are populated ONLY when `include_content == true` and present in cache; otherwise `null`. BM25 indexes interface definition text and launch summary text/args/nodes/includes in addition to short `name`, `path`, and `package`. Deterministic ordering across pages: `(score DESC, package ASC, kind ASC, path ASC)`.)

### 4.7 `search_repos`
- **Arguments**:
  - `query: str = ""`
  - `distro: str | None = None`
  - `tag: str | None = None`
  - `status: str | None = None` (exact case-insensitive match on `status`)
  - `released_only: bool = False`
  - `limit: int = 10` (`1..=100`)
  - `offset: int = 0` (`>= 0`)
- **Returns**:
```json
{
  "distro": "rolling",
  "query": "navigation",
  "total_matches": 1,
  "offset": 0,
  "limit": 10,
  "has_more": false,
  "next_offset": null,
  "results": [
    {
      "name": "navigation2",
      "uri": "https://github.com/ros-navigation/navigation2.git",
      "vcs_type": "git",
      "version": "main",
      "ref": "...",
      "released": true,
      "status": "maintained",
      "stars": 3100,
      "tags": ["navigation", "ros2"],
      "description": "...",
      "last_commit_time": "2026-11-28T10:00:00Z",
      "packages_count": 5,
      "packages": ["nav2_bringup", "nav2_bt_navigator", "nav2_core", "nav2_msgs", "nav2_planner"],
      "failed": false,
      "release_failure_count": 0,
      "score": 11.0
    }
  ]
}
```
(Deterministic ordering across pages: `(score DESC, name ASC)`.)

### 4.8 `get_repo`
- **Arguments**: `repo: str`, `distro: str | None = None`
- **Returns** (also succeeds for repos present with `source_failure` only or `release_failures` only and no `distribution` block):
```json
{
  "distro": "rolling",
  "name": "navigation2",
  "uri": "https://github.com/ros-navigation/navigation2.git",
  "vcs_type": "git",
  "version": "main",
  "ref": "...",
  "released": true,
  "status": "maintained",
  "status_description": null,
  "stars": 3100,
  "tags": ["navigation", "ros2"],
  "description": "...",
  "last_commit_time": "2026-11-28T10:00:00Z",
  "last_update_time": "2026-12-01T00:00:00Z",
  "packages": [
    {
      "name": "nav2_msgs",
      "version": "1.3.0",
      "package_path": "nav2_msgs",
      "build_type": "ament_cmake",
      "is_deprecated": false
    }
  ],
  "has_readme": true,
  "has_contributing": true,
  "failed_info": null,
  "release_failures": {},
  "links": {
    "browse_uri": "https://github.com/ros-navigation/navigation2/tree/main",
    "raw_uri": "https://raw.githubusercontent.com/ros-navigation/navigation2/<ref>"
  }
}
```
When a repo has a non-null `source_failure`, `failed_info` is `{"url": "...", "version": ..., "failed_at": "...", "permanent": ..., "error": ...}`. When a repo has `release_failures`, `release_failures` maps each sorted failed package name to `{"url": "...", "version": ..., "tag": ..., "failed_at": "...", "permanent": ..., "error": ...}` (`{}` when none).

### 4.9 `compare_package_distros`
- **Arguments**: `package: str`
- **Error**: MCP tool error if `package` is absent across ALL loaded distros.
- **Returns**:
```json
{
  "package": "legacy_tf_bridge",
  "present_in": ["humble", "jazzy", "rolling"],
  "distros": {
    "humble": {
      "present": true,
      "version": "1.1.0",
      "released": true,
      "release_version": "1.1.0-1",
      "deprecated": null,
      "is_deprecated": false,
      "repo": "tf_tools",
      "vcs_version": "humble",
      "ref": "...",
      "build_type": "ament_cmake",
      "last_commit_time": "..."
    }
  }
}
```
Includes a key for every loaded distro (`"present": false` with `null`/`false` defaults if absent in that distro).

### 4.10 `get_interface_details` *(New)*
- **Arguments**:
  - `package: str`
  - `path: str` (relative POSIX path within package, e.g. `"msg/LaserScan.msg"`, `"launch/navigation_launch.py"`)
  - `distro: str | None = None`
- **Error**: MCP tool error (`isError: true`) if `distro`, `package`, or `path` is not found in that package's interfaces.
- **Returns**:
```json
{
  "distro": "rolling",
  "package": "nav2_msgs",
  "repo": "navigation2",
  "kind": "action",
  "name": "NavigateToPose",
  "path": "action/NavigateToPose.action",
  "browse_uri": "...",
  "raw_uri": "...",
  "definition": "geometry_msgs/PoseStamped pose\nstring behavior_tree\n---\nstd_msgs/Empty result\n---\ngeometry_msgs/PoseStamped current_pose\n",
  "launch_summary": null
}
```
(For `kind == "launch"`, `definition` is `null` and `launch_summary` is the cached summary object or `null`. For `kind` in `{"msg", "srv", "action"}`, `launch_summary` is `null` and `definition` is the cached interface text or `null`.)

### 4.11 `search_plugins` *(New)*
- **Arguments**:
  - `query: str = ""`
  - `base_class_type: str | None = None` (case-insensitive substring match against `base_class_type`)
  - `package: str | None = None` (exact package name match)
  - `distro: str | None = None`
  - `limit: int = 20` (`1..=100`)
  - `offset: int = 0` (`>= 0`)
- **Returns**:
```json
{
  "distro": "rolling",
  "query": "global planner",
  "base_class_type": "nav2_core",
  "package": null,
  "total_matches": 1,
  "offset": 0,
  "limit": 20,
  "has_more": false,
  "next_offset": null,
  "results": [
    {
      "package": "nav2_planner",
      "repo": "navigation2",
      "xml_path": "global_planner_plugin.xml",
      "library_path": "nav2_navfn_planner",
      "name": "nav2_navfn_planner/NavfnPlanner",
      "type": "nav2_navfn_planner::NavfnPlanner",
      "base_class_type": "nav2_core::GlobalPlanner",
      "description": "Navfn global planner plugin computing Dijkstra/A* paths on 2D costmaps.",
      "browse_uri": "...",
      "raw_uri": "...",
      "score": 9.5
    }
  ]
}
```
(Deterministic ordering across pages: `(score DESC, package ASC, xml_path ASC, name ASC, type ASC)`.)

### 4.12 `search_system_dependencies` *(New)*
- **Arguments**:
  - `query: str = ""`
  - `os_name: str | None = None` (filter to keys with a non-null rule resolving for `os_name`, using `*` fallback)
  - `os_version: str | None = None` (filter to keys resolving for `(os_name, os_version)` — or any OS matching `os_version` if `os_name` is `null` — with a non-null rule)
  - `installer: str | None = None` (case-insensitive exact match on extracted installer names, e.g. `"apt"`, `"pip"`, `"dnf"`)
  - `used_only: bool = False` (when `true`, require `dependants_count > 0` in this distro)
  - `distro: str | None = None`
  - `limit: int = 20` (`1..=100`)
  - `offset: int = 0` (`>= 0`)
- **Returns**:
```json
{
  "distro": "rolling",
  "query": "opencv",
  "has_rosdep": true,
  "total_matches": 1,
  "offset": 0,
  "limit": 20,
  "has_more": false,
  "next_offset": null,
  "results": [
    {
      "key": "libopencv-dev",
      "description": "development files for opencv",
      "platforms": ["debian", "fedora", "ubuntu"],
      "installers": ["apt", "dnf"],
      "dependants_count": 1,
      "sample_packages": ["image_proc"],
      "score": 8.4
    }
  ]
}
```
(If `rosdep_resources` is absent in the cache for `distro`, return `has_rosdep: false, total_matches: 0, has_more: false, next_offset: null, results: []`. `sample_packages`: up to 5 sorted package names from `dependants`. Deterministic ordering across pages: `(score DESC, key ASC)`.)

### 4.13 `get_system_dependency` *(New)*
- **Arguments**:
  - `key: str`
  - `os_name: str | None = None`
  - `os_version: str | None = None`
  - `distro: str | None = None`
  - `dependants_limit: int = 100` (`1..=500`)
  - `dependants_offset: int = 0` (`>= 0`)
- **Error**: MCP tool error (`isError: true`) if `distro` missing, `rosdep_resources` absent in that distro, `key` not found in `rosdep_resources.keys`, or pagination bounds invalid.
- **Returns**:
```json
{
  "distro": "rolling",
  "key": "libopencv-dev",
  "description": "development files for opencv",
  "platforms": ["debian", "fedora", "ubuntu"],
  "installers": ["apt", "dnf"],
  "resolved": {
    "ubuntu": {
      "noble": {
        "apt": {
          "packages": {
            "libopencv-dev": {
              "description": "development files for opencv",
              "version": "4.6.0",
              "url": "https://packages.ubuntu.com/noble/libopencv-dev"
            }
          }
        }
      }
    }
  },
  "raw": {"ubuntu": ["libopencv-dev"]},
  "dependants": {
    "total_dependants": 1,
    "offset": 0,
    "limit": 100,
    "has_more": false,
    "next_offset": null,
    "packages": ["image_proc"]
  }
}
```
(`os_name` / `os_version` filter `resolved` per §3.6 exact `*` wildcard fallback rule.)

---

## 5. MCP Resources (7 Required)

1. `ros://distros` (`mimeType: "application/json"`) — static resource returning the same JSON payload as `list_distros()`.
2. `ros://distro/{distro}/package/{pkg}` (`mimeType: "application/json"`) — resource template returning the same JSON payload as `get_package(pkg, distro)`.
3. `ros://distro/{distro}/package/{pkg}/readme` (`mimeType: "text/markdown"`) — resource template returning cached README text (package → release → repo-root fallback); returns MCP error if package/distro missing or no README exists.
4. `ros://distro/{distro}/package/{pkg}/changelog` (`mimeType: "text/plain"`) — resource template returning cached CHANGELOG text; returns MCP error if package/distro missing or no CHANGELOG exists.
5. `ros://distro/{distro}/repo/{repo}` (`mimeType: "application/json"`) — resource template returning the same JSON payload as `get_repo(repo, distro)`.
6. `ros://distro/{distro}/package/{pkg}/interface/{kind}/{name}` *(New)* — resource template returning:
   - for `kind` in `{"msg", "srv", "action"}`: cached interface definition text (`mimeType: "text/plain"`)
   - for `kind == "launch"`: serialized `launch_summary` JSON (`mimeType: "application/json"`)
   - Returns MCP error if distro/package/interface missing or if no definition/summary exists in cache.
7. `ros://distro/{distro}/system_dep/{key}` (`mimeType: "application/json"`) *(New)* — resource template returning the same JSON payload as `get_system_dependency(key, distro=distro)` (MCP error if missing).

---

## 6. MCP Prompts (3 Required)

1. `find_existing_ros_packages(task_description: str, distro: str = "rolling")`:
   - Returns structured prompt messages instructing the agent to search packages (`search_packages`), interfaces (`search_interfaces`, `get_interface_details`), plugins (`search_plugins`), and system dependencies (`search_system_dependencies`, `get_system_dependency`) for `task_description` in `distro`, inspect top candidates (`get_package`, `get_package_docs`), check dependencies (`get_package_dependencies`), and verify release/deprecation health before writing custom code.
2. `assess_package_suitability(package: str, distro: str = "rolling")`:
   - Returns structured prompt messages instructing the agent to evaluate `package` in `distro` across `get_package`, `compare_package_distros`, `get_repo`, `get_package_dependencies`, and `get_package_docs` (checking release status, deprecation, license compatibility, maintainer status, dependants count, stars, and commit recency).
3. `compose_ros_application(goal: str, distro: str = "rolling")` *(New)*:
   - Returns structured prompt messages instructing the agent to plan and compose an application for `goal` in `distro` by discovering existing packages (`search_packages`), checking exact topic/service/action contracts (`search_interfaces`, `get_interface_details`), inspecting launch arguments/nodes (`launch_summaries` via `get_package`/`get_interface_details`), finding pluginlib extension classes (`search_plugins`), and checking OS/Python system dependencies (`search_system_dependencies`, `get_system_dependency`).

---

## 7. Search Tokenization & ROS-Aware Ranking Expectations

Both SQLite FTS5 (Python) and Tantivy (Rust) MUST satisfy these domain search properties:
1. **Identifier tokenization**: Split `snake_case`, `kebab-case`, `path/slashes`, `dots`, `::` namespaces, and `CamelCase` boundaries (e.g. `nav2_bt_navigator` → `nav2 bt navigator`; `LaserScan` → `laser scan`; `NavigateToPose` → `navigate to pose`; `PointCloud2` → `point cloud 2` / `pointcloud2`; `nav2_core::GlobalPlanner` → `nav2 core global planner`) while also indexing/boosting exact identifier matches.
2. **Multi-field text signals**:
   - **Packages**: `name` (highest weight), repo `name`, `description`, repo `tags`, `readme`, interface short names & definition contents (`msg_definitions`, `srv_definitions`, `action_definitions`), launch summary descriptions/arg names/node names & executables (`launch_summaries`), parsed plugin class `name`/`type`/`base_class_type`/`description` (`plugin_classes`), `maintainers`, `authors`.
   - **Interfaces**: short `name` (highest weight), `path`, `package`, `definition` field types/names/comments, `launch_summary` description/args/nodes/includes.
   - **Plugins**: `name`, `type`, `base_class_type`, `description`, `package`, `xml_path`, `library_path`.
   - **System dependencies**: `key` (highest weight), `description`, resolved OS package names, `dependants` sample package names.
3. **ROS quality signals combined with BM25**:
   - Boost `released == true`
   - Boost `log1p(dependants_count)` and `log1p(stars)`
   - Boost recent `last_commit_time` (recency decay)
   - Small boost for `core_tier` membership
   - Significant **penalty for `is_deprecated == true`** (e.g. `0.35x` score multiplier) so active packages outrank deprecated ones for similar queries.
4. **Empty query (`query=""`)**: When `query` is empty/whitespace (pure filter query), return matching entries ranked by quality signal (`released`/`dependants_count`/`stars`/`last_commit_time`/non-deprecated for packages & repos; `dependants_count` for system deps), breaking ties deterministically as specified per tool.
