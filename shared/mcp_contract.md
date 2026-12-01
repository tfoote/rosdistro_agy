# ROS Distro V3 Cache MCP Server — Canonical Contract

This document is the **single source of truth** for both the Python (`python/`) and Rust (`rust/`) MCP server implementations and the shared black-box conformance/benchmark suite (`shared/conformance/`). Both implementations MUST match this contract identically.

---

## 1. CLI Contract

Both binaries (`rosdistro-mcp` in Python and `rosdistro-mcp` in Rust) MUST expose the following identical CLI flags:

| Flag | Type / Values | Default | Behavior |
|---|---|---|---|
| `--transport` | `http` \| `stdio` | `http` | Transport mode (`http` = stateless Streamable HTTP + ops routes; `stdio` = JSON-RPC over stdin/stdout). |
| `--host` | string | `127.0.0.1` | Bind address for `--transport http`. |
| `--port` | integer | `8000` | Bind port for `--transport http`. |
| `--cache-dir` | path (optional) | `None` | Local directory containing `<distro>-extended-cache.yaml` and/or `<distro>-extended-cache.yaml.gz` files. |
| `--index-url` | string (optional) | `None` | `http://`, `https://`, `file://`, or local filesystem path to `index-v4.yaml` (or v2/v3 index). If neither `--cache-dir`, `--index-url`, nor `--prebuilt-path` is given, default to `https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml`. |
| `--distros` | CSV or `all` (optional) | `None` | Comma-separated distro names (e.g. `humble,jazzy,rolling`) or `all`. See §1.2 for default selection rules. |
| `--refresh-interval` | integer (seconds) | `900` | Background polling interval in seconds. `0` disables background refresh. |
| `--schema-path` | path (optional) | bundled `rosdistro_cache_3.schema.json` | Override path to JSON Schema Draft 2020-12 file used for strict cache validation. |
| `--prebuilt-path` | path (optional) | `None` | Path to prebuilt index artifact (file or directory depending on implementation). When passed without `--prebuild`, load immediately on startup; when passed with `--prebuild`, write the prebuilt artifact here. |
| `--prebuild` | boolean flag | `false` | Ingest, strictly validate, compile prebuilt artifact to `--prebuilt-path` (default `./prebuilt` if `--prebuilt-path` omitted), and exit `0` (or non-zero on error) without starting the server. |
| `--validate-only` | boolean flag | `false` | Validate all resolved cache files strictly against `--schema-path` and exit `0` if valid, or non-zero with schema JSONPath / error details on `stderr` if invalid. Accepts optional positional `[CACHE_FILES...]` OR discovers caches via `--cache-dir` / `--index-url`. |

### 1.1 Stdout Hygiene (`--transport stdio`)
When `--transport stdio` is active, **`stdout` MUST contain ONLY valid newline-delimited MCP JSON-RPC messages**. All startup logs, warnings, validation diagnostics, and debug messages MUST go exclusively to `stderr`.

### 1.2 Cache Source Discovery & `--distros` Filtering
1. **Local Directory Mode (`--cache-dir` without `--index-url`)**:
   - Scan `--cache-dir` for files matching `<distro>-extended-cache.yaml` and `<distro>-extended-cache.yaml.gz`.
   - Deduplicate by `<distro>`: if both `<distro>-extended-cache.yaml` and `<distro>-extended-cache.yaml.gz` exist in `--cache-dir`, prefer the uncompressed `.yaml` file (matching `rosdistro._find_local_cache_file`), and index `<distro>` once.
   - Ignore `index-v4.yaml` or legacy `<distro>-cache.yaml(.gz)` files in `--cache-dir` unless explicitly using `--index-url`.
   - If `--distros` is omitted or `all`: load all discovered `<distro>` caches. If `--distros` is a CSV list: load only those distros; fail fast if any named distro is missing from `--cache-dir`.
2. **Index Mode (`--index-url`)**:
   - Load index YAML (supports `index` version `2`, `3`, and `4`).
   - Resolve relative URLs against the directory/base URL of `--index-url`, preserving any `?query` suffix from `--index-url`.
   - For each distro in `index.distributions`:
     - Cache URL = `extended_distribution_cache` if explicitly present; otherwise auto-derive from `distribution_cache` via `_derive_extended_cache_url`:
       - `*-cache.yaml.gz` → `*-extended-cache.yaml.gz`
       - `*-cache.yaml` → `*-extended-cache.yaml`
       - `*.yaml.gz` → `*-extended.yaml.gz`
       - `*.yaml` → `*-extended.yaml`
       - otherwise `<base>-extended` (preserving `?query`).
   - **Default `--distros` selection in Index Mode** (when `--distros` is omitted):
     - If index version `>= 4` and distros have `distribution_type` / `distribution_status`, select ONLY distributions where:
       `distribution_type == "ros2"` AND `distribution_status in {"active", "rolling", "prerelease"}`
       (explicitly excluding `"end-of-life"` such as `iron` and `"ros1"` distros such as `noetic`).
     - If `--distros all`: select all distributions in the index.
     - If `--distros` is a CSV list: select exactly those distributions (fail fast if any named distro is absent from the index).
   - If both `--index-url` and `--cache-dir` are passed and `--index-url` references local relative cache files, resolve relative URLs against `--index-url`'s base; if `--cache-dir` also exists, implementations may optionally read/cache matching `<distro>-extended-cache.yaml(.gz)` locally only when `--index-url` is not overridden by newer remote `ETag`.

### 1.3 Default Distro Resolution Rule (in Tools)
When an MCP tool accepts an optional `distro` argument and the caller omits it or passes `null`:
1. Return `"rolling"` if `"rolling"` is in the loaded distros.
2. Otherwise return the first loaded distro in priority order: `["rolling", "lyrical", "kilted", "jazzy", "humble"]`.
3. Otherwise return the alphabetically first loaded distro.

---

## 2. Lifecycle, Validation, and Ops HTTP Endpoints

### 2.1 Fail-Fast vs. Live Background Reload
- **Strict Validation Rule**: Every V3 cache payload (`.yaml` or `.yaml.gz`, with YAML `&`/`*` anchors/aliases resolved) MUST be validated against `shared/rosdistro_cache_3.schema.json` using JSON Schema Draft 2020-12 **before** indexing.
- **Initial Startup, `--validate-only`, and `--prebuild`**: **Fail fast**. On any YAML parse error, missing file/HTTP error, or schema validation failure, log the failing distro/file and schema JSONPath/error message to `stderr` and exit with a non-zero exit code.
- **Live Background Refresh (`--refresh-interval > 0`)**:
  - For HTTP/HTTPS sources: use `If-None-Match` (`ETag`) and `If-Modified-Since` (`Last-Modified`) headers to avoid re-downloading unchanged files (`304 Not Modified`).
  - For local `--cache-dir` / `file://` sources: check file mtime + SHA-256 content hash; skip rebuild if unchanged.
  - On valid change: build the new index snapshot off the request hot path and swap atomically (`snapshot_generation += 1`, update `loaded_at`, `last_refresh_status = "ok"`, `last_refresh_error = null`).
  - On invalid reload (network error, YAML error, or Draft 2020-12 schema failure): **reject the invalid cache, keep serving the last known-good snapshot** (HTTP `/readyz` remains `200`, `snapshot_generation` unchanged), set `last_refresh_status = "error"`, and populate `last_refresh_error` with a descriptive message naming the failing distro/file and schema violation.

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

## 3. V3 Cache Extraction, `package.xml` Parsing, Graph & URL Rules

All indexing is **100% self-contained to the V3 extended cache** (plus `index-v4.yaml` metadata when loaded via index). Never make live external HTTP calls to GitHub/GitLab/rosdep/PyPI/Debian during indexing or query execution.

### 3.1 Source & Release Merge (`rosindex` `discovery.py` Parity)
For each repository `repo_name` in `distribution_file.repositories`:
1. **Checkout / VCS fields**:
   - Select repository spec in priority order: `source` → `doc` (when `config.fallback_src_to_doc` is true or `doc` is present) → `release`.
   - `uri`: `spec.url`.
   - `vcs_type`: `spec.type` (default `"git"`).
   - `released`: `true` if `"release"` block exists in `distribution_file.repositories[repo_name]`, else `false`.
   - `release_version`: `release.version` if present, else `null`.
   - `version`: for `source`/`doc`, `spec.version` (falling back to `source_repo_resources[repo_name]["_ref"]` if `spec.version` is `null`, `"HEAD"`, or `"REMOTE_HEAD"`); for release-only repos, `release.tags.release` expanded for the package if available, else `release.version`.
   - `ref`: `source_repo_resources[repo_name]["_ref"]` if present, else `null`.
   - `status`: `repo.status` (e.g. `"maintained"`, `"developed"`, `"end-of-life"`, or `null`).
   - `status_description`: `repo.status_description` (or `null`).
   - If `source_repo_resources[repo_name]` has `_ignored` or `_rosindex_ignore` truthy, skip indexing packages from this source repo.
2. **Package extraction & merge**:
   - Exclude `_`-prefixed metadata keys in `source_repo_resources[repo_name]`.
   - Prefer `source_repo_resources[repo_name][pkg_name]`, merging missing/null fields (`package.xml`, `README.md`, `CHANGELOG.rst`, `launch_files`, `msg_files`, `srv_files`, `action_files`) from `release_resources[pkg_name]`.
   - If `source_repo_resources[repo_name]` has **no** packages (e.g., release-only repo or failed source crawl), synthesize packages from `distribution_file.repositories[repo_name].release`: package list is `release.packages` if non-empty else `[repo_name]`. For each package in `release_resources`, set `package_path` to `""` if `len(release_pkgs) == 1` else `pkg_name`.
   - Replace literal `:{version}` in `package.xml` (if present) with `release_version.split("-")[0]` (or `"0.0.0"`).
   - **Repo-root README fallback**: If a package has `package_path` in `("", ".")` and no package-level `README.md`, fall back to `source_repo_resources[repo_name]["_readme"]` (setting `readme_source = "repo_root"`). Otherwise `readme_source` is `"package"` (from `source_repo_resources`) or `"release"` (from `release_resources`) or `null`.
   - **Truncation detection**: A doc string (`readme`, `changelog`, `contributing`) is marked `truncated = true` if its final line matches regex `^Truncated content at \d+ of \d+ lines$`.

### 3.2 `package.xml` Parsing (REP-127 / REP-140 / REP-149)
Both Python (`catkin_pkg`) and Rust (`quick-xml`) MUST produce identical parsed results:
- **Condition evaluation context** (format 3 `condition="..."` attributes):
  - `ROS_DISTRO` = `<distro_name>`
  - `ROS_VERSION` = `"1"` if `distribution_type == "ros1"` else `"2"`
  - `ROS_PYTHON_VERSION` = `str(python_version)` if specified in index, else `"3"`
  - Supports `$VAR == VALUE`, `$VAR != VALUE`, `and`, `or`, parentheses, and quoted/unquoted literals per REP-149. Dependencies whose `condition` evaluates to `false` MUST be excluded.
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
  - **Per-package status override**: if `distribution_file.repositories[repo].status_per_package[pkg]` sets `status` / `status_description`, expose or reflect appropriately (while keeping repo status in `repo_metadata`).

### 3.3 Derived Dependency Graph & `core_tier`
- **Reverse dependencies (`dependants`)**: For each package `P` in distro `D`, `dependants` is the sorted list of unique packages `Q` in distro `D` whose `dependencies.ros` contains `P`. `dependants_count = len(dependants)`.
- **`core_tier` classification**: Compute transitive closures over `dependencies.ros` starting from `["ros_core", "ros_base", "desktop", "desktop_full"]` in that exact priority order. A package's `core_tier` is the **first** root metapackage in that priority list whose transitive dependency set includes the package (inclusive of the root metapackage itself), or `null` if none.

### 3.4 Deterministic URL Synthesis
Let `clean_uri` normalize `git@host:owner/repo(.git)` → `https://host/owner/repo`, `git://host/path(.git)` → `https://host/path`, and strip trailing `/` and trailing `.git` from `http(s)://` URIs.
Let `browse_ref` be:
- For source/doc repos: `source.version` (or `doc.version`), falling back to `_ref` if `version` is `null`/`"HEAD"`/`"REMOTE_HEAD"`.
- For release-only repos: `release.tags.release` expanded with `{package}`, `{version}`, `{upstream_version}` (`version.split('-')[0]`), falling back to `release.version`.
Let `raw_ref` be `_ref` (from `source_repo_resources`) if non-empty, else `browse_ref`.
Let `pkg_subpath` be `package_path.strip("/")` (empty if `""` or `"."`).

| Host | Repo `browse_uri` | Repo `raw_uri` |
|---|---|---|
| `github.com` (`<owner>/<repo>`) | `https://github.com/{owner}/{repo}/tree/{browse_ref}` | `https://raw.githubusercontent.com/{owner}/{repo}/{raw_ref}` |
| `gitlab.com` (`<path>`) | `https://gitlab.com/{path}/-/tree/{browse_ref}` | `https://gitlab.com/{path}/-/raw/{raw_ref}` |
| `bitbucket.org` (`<owner>/<repo>`) | `https://bitbucket.org/{owner}/{repo}/src/{browse_ref}` | `https://bitbucket.org/{owner}/{repo}/raw/{raw_ref}` |
| Other hosts | `clean_uri` | `null` |

- Package `browse_uri` = `{repo_browse_uri}/{pkg_subpath}` if `pkg_subpath` else `{repo_browse_uri}` (for non-GitHub/GitLab/Bitbucket fallback hosts, keep `clean_uri`).
- Package `raw_uri` = `{repo_raw_uri}/{pkg_subpath}` if `repo_raw_uri` and `pkg_subpath` else `{repo_raw_uri}`.
- Interface / doc file URLs (given relative path `rel_path` within package, e.g. `msg/LaserScan.msg`, `README.md`):
  - `browse_uri`: `{pkg_browse_uri}/{rel_path}` (for standard hosts)
  - `raw_uri`: `{pkg_raw_uri}/{rel_path}` (or `null` if `pkg_raw_uri` is `null`).
  - For repo-root `contributing` (or repo-root `readme` when `readme_source == "repo_root"`): `{repo_browse_uri}/{filename}` and `{repo_raw_uri}/{filename}` (`filename` inferred as `README.rst` / `CONTRIBUTING.rst` if content looks like RST (`.. `, `` `_ ``, `::\n`), else `README.md` / `CONTRIBUTING.md`, or `README.md` for package-level).
- **`docs_uri`**:
  - If `distribution_type == "ros1"`: `https://docs.ros.org/en/{distro}/api/{pkg}/html/`
  - Otherwise (all ROS 2 / default): `https://docs.ros.org/en/{distro}/p/{pkg}/`

### 3.5 Interface Short Name Extraction
For each relative path in `msg_files`, `srv_files`, `action_files`, `launch_files`:
- `msg_files` (`kind: "msg"`): stem without `.msg` (e.g. `msg/LaserScan.msg` → `name: "LaserScan"`).
- `srv_files` (`kind: "srv"`): stem without `.srv` (e.g. `srv/ClearEntireCostmap.srv` → `name: "ClearEntireCostmap"`).
- `action_files` (`kind: "action"`): stem without `.action` (e.g. `action/NavigateToPose.action` → `name: "NavigateToPose"`).
- `launch_files` (`kind: "launch"`): filename without `.launch.py` / `.launch.xml` / `.launch.yaml` / `.launch.yml` / `.launch` / `.py` / `.xml` / `.yaml` / `.yml` (e.g. `launch/navigation_launch.py` → `name: "navigation_launch"`).

---

## 4. MCP Tools (9 Required Tools)

Every tool returns a single `TextContent` item containing a serialized JSON object (`json.dumps` / `serde_json::to_string`).
**Error semantics**: When a requested `distro`, `package`, or `repo` does not exist—or an argument fails validation (`limit <= 0`, `limit > 100`, invalid `direction`, `depth` not in `1..=3`, invalid `kind`)—return an MCP tool error (`CallToolResult` with `isError: true`) containing a descriptive JSON or text message (e.g. `{"error": "...", "code": "NOT_FOUND"}` or `"INVALID_ARGUMENT"`).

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
      "release_platforms": {"ubuntu": ["jammy"]},
      "config_summary": {
        "fallback_src_to_doc": true,
        "enabled_release_resources": ["package.xml", "README.md", "CHANGELOG.rst"],
        "enabled_source_resources": ["package.xml", "README.md", "CHANGELOG.rst", "launch_files", "msg_files", "srv_files", "action_files"],
        "enabled_source_metadata": ["stars", "description", "tags", "last_commit_time", "contributing", "readme"]
      },
      "last_updated": "2026-12-01T00:00:00Z"
    }
  ]
}
```
(`distros` sorted by name; `last_updated` = max `_last_update_time` in that distro's `source_repo_resources`, or `loaded_at` if none.)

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
      "score": 12.34
    }
  ]
}
```
(`total_matches` is total matching packages before applying `offset`/`limit`. `has_more` is `offset + len(results) < total_matches`; `next_offset` is `offset + len(results)` when `has_more` is `true`, else `null`. Results MUST have deterministic ordering `(score DESC, name ASC)` across pages with no duplicates or gaps.)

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
  "core_tier": null,
  "plugins": [{"tag": "nav2_core", "plugin": "${prefix}/global_planner_plugin.xml"}],
  "dependencies": {
    "ros": ["nav2_core", "rclcpp"],
    "system": ["eigen"],
    "by_tag": {
      "build_depend": [...],
      "build_export_depend": [...],
      "buildtool_depend": ["ament_cmake"],
      "buildtool_export_depend": [],
      "exec_depend": [...],
      "doc_depend": [],
      "test_depend": [...]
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
    "msg_files": [{"path": "...", "name": "...", "browse_uri": "...", "raw_uri": "..."}],
    "srv_files": [...],
    "action_files": [...],
    "launch_files": [...]
  },
  "docs": {
    "has_readme": true,
    "readme_truncated": false,
    "readme_source": "package",
    "has_changelog": true,
    "changelog_truncated": false,
    "has_contributing": true
  },
  "links": {
    "docs_uri": "https://docs.ros.org/en/rolling/p/nav2_planner/",
    "browse_uri": "https://github.com/ros-navigation/navigation2/tree/main/nav2_planner",
    "raw_uri": "https://raw.githubusercontent.com/ros-navigation/navigation2/<ref>/nav2_planner"
  }
}
```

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
    "content": "...",
    "browse_uri": "...",
    "raw_uri": "..."
  },
  "changelog": null,
  "contributing": null
}
```
(When `include_*` is `false`, that field is `null`. When `include_*` is `true` and absent in cache, return `{"present": false, "source": null, "truncated": false, "content": null, "browse_uri": null, "raw_uri": null}`.)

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
      "build_depend": [...],
      "build_export_depend": [...],
      "buildtool_depend": [...],
      "buildtool_export_depend": [...],
      "exec_depend": [...],
      "doc_depend": [...],
      "test_depend": [...]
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
- `forward.ros` and `reverse.dependants` MUST be deterministically sorted by `(depth ASC, name ASC)` prior to applying `[offset : offset + limit]`. `has_more` / `next_offset` reflect whether additional items remain beyond `offset + len(slice)`.

### 4.6 `search_interfaces`
- **Arguments**:
  - `query: str = ""` (empty string enumerates all interfaces matching `kind`)
  - `distro: str | None = None`
  - `kind: str | None = None` (`"msg"` | `"srv"` | `"action"` | `"launch"` | `null`)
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
      "score": 14.2
    }
  ]
}
```
(Deterministic ordering across pages: `(score DESC, package ASC, kind ASC, path ASC)`.)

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
      "packages_count": 4,
      "packages": ["nav2_bringup", "nav2_bt_navigator", "nav2_msgs", "nav2_planner"],
      "failed": false,
      "score": 11.0
    }
  ]
}
```
(Deterministic ordering across pages: `(score DESC, name ASC)`.)

### 4.8 `get_repo`
- **Arguments**: `repo: str`, `distro: str | None = None`
- **Returns** (also succeeds for repos present only in `failed_source_repos`):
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
  "links": {
    "browse_uri": "https://github.com/ros-navigation/navigation2/tree/main",
    "raw_uri": "https://raw.githubusercontent.com/ros-navigation/navigation2/<ref>"
  }
}
```
When a repo appears in `failed_source_repos`, `failed_info` is `{"url": "...", "version": ..., "failed_at": "...", "permanent": ..., "error": ...}`.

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
      "repo": "legacy_tf_bridge",
      "vcs_version": "humble",
      "ref": "...",
      "build_type": "ament_cmake",
      "last_commit_time": "..."
    }
  }
}
```
Includes a key for every loaded distro (`"present": false` with `null`/`false` defaults if absent in that distro).

---

## 5. MCP Resources (5 Required)

1. `ros://distros` (`mimeType: "application/json"`) — static resource returning the same JSON payload as `list_distros()`.
2. `ros://distro/{distro}/package/{pkg}` (`mimeType: "application/json"`) — resource template returning the same JSON payload as `get_package(pkg, distro)`.
3. `ros://distro/{distro}/package/{pkg}/readme` (`mimeType: "text/markdown"`) — resource template returning cached README text (package → release → repo-root fallback); returns MCP error if package/distro missing or no README exists.
4. `ros://distro/{distro}/package/{pkg}/changelog` (`mimeType: "text/plain"`) — resource template returning cached CHANGELOG text; returns MCP error if package/distro missing or no CHANGELOG exists.
5. `ros://distro/{distro}/repo/{repo}` (`mimeType: "application/json"`) — resource template returning the same JSON payload as `get_repo(repo, distro)`.

---

## 6. MCP Prompts (2 Required)

1. `find_existing_ros_packages(task_description: str, distro: str = "rolling")`:
   - Returns structured prompt messages instructing the agent to search packages (`search_packages`) and interfaces (`search_interfaces`) for `task_description` in `distro`, inspect top candidates (`get_package`, `get_package_docs`), check dependencies (`get_package_dependencies`), and verify release/deprecation health before writing custom code.
2. `assess_package_suitability(package: str, distro: str = "rolling")`:
   - Returns structured prompt messages instructing the agent to evaluate `package` in `distro` across `get_package`, `compare_package_distros`, `get_repo`, `get_package_dependencies`, and `get_package_docs` (checking release status, deprecation, license compatibility, maintainer status, dependants count, stars, and commit recency).

---

## 7. Search Tokenization & ROS-Aware Ranking Expectations

Both SQLite FTS5 (Python) and Tantivy (Rust) MUST satisfy these domain search properties:
1. **Identifier tokenization**: Split `snake_case`, `kebab-case`, `path/slashes`, `dots`, and `CamelCase` boundaries (e.g. `nav2_bt_navigator` → `nav2 bt navigator`; `LaserScan` → `laser scan`; `NavigateToPose` → `navigate to pose`; `PointCloud2` → `point cloud 2` / `pointcloud2`) while also indexing/boosting exact identifier matches.
2. **Multi-field text signals**: Package `name` (highest weight), repo `name`, `description`, repo `tags`, package `readme` text, interface short names (`msg_files`, `srv_files`, `action_files`, `launch_files`), `maintainers`, `authors`.
3. **ROS quality signals combined with BM25**:
   - Boost `released == true`
   - Boost `log1p(dependants_count)` and `log1p(stars)`
   - Boost recent `last_commit_time` (recency decay)
   - Small boost for `core_tier` membership
   - Significant **penalty for `is_deprecated == true`** (e.g. `0.35x` score multiplier) so active packages outrank deprecated ones for similar queries.
4. **Empty query (`query=""`)**: When `query` is empty/whitespace (pure filter query), return matching packages/repos ranked by ROS quality score (`released`, `dependants_count`, `stars`, `last_commit_time`, non-deprecated), breaking ties alphabetically by `name`.
