---
name: ros-configure-fork
description: >-
  Configure, validate, and switch custom rosdistro forks, local Format 3 extended cache
  directories, distro subsets, or named fork profiles for the ROS Distro plugin. Use when
  the user wants to point ROS discovery at a company/private rosdistro fork, use an
  offline cache directory, include EOL/ROS 1 distros, or troubleshoot MCP server startup.
---

# Configure Custom `rosdistro` Forks and Local Caches

The ROS Distro plugin runs a local `rosdistro-mcp` server whose data source can be parameterized for any Format 3 `rosdistro` fork, local checkout, or offline cache directory.

## Configuration Precedence (Highest to Lowest)

1. **Environment variables** (inherited from the shell, devcontainer, or workspace):
   - `ROSDISTRO_INDEX_URL` — standard ROS env var (`https://...`, `file://...`, or local path to `index-v4.yaml`)
   - `ROSDISTRO_MCP_CACHE_DIR` — local directory of `<distro>-extended-cache.json(.gz)` files
   - `ROSDISTRO_MCP_DISTROS` — comma-separated distro names (e.g., `humble,jazzy,rolling`) or `all`
   - `ROSDISTRO_MCP_REFRESH_INTERVAL` — polling interval in seconds (`0` disables background refresh)
   - `ROSDISTRO_MCP_PROFILE` — named profile from `config.json`
   - `ROSDISTRO_MCP_BIN` — explicit path to a `rosdistro-mcp` executable
2. **Persistent plugin configuration (`config.json`)**:
   - Stored in `${PLUGIN_DATA}/config.json` (or `~/.config/rosdistro-mcp/config.json` outside Antigravity).
   - Supports both flat settings and named `profiles` with `active_profile`.
3. **Plugin default**: `ROSDISTRO_MCP_DEFAULT_INDEX_URL` from `mcp.json` / `mcp_config.json` (currently `https://raw.githubusercontent.com/tfoote/rosdistro/refs/heads/master/index-v4.yaml` while upstream Format 3 extended caches roll out).
4. **Server upstream default**: `https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml` (active ROS 2 distros, 900 s ETag polling) when no plugin default is configured.

Persistent prebuilt indexes are automatically stored per-source fingerprint inside `${PLUGIN_DATA}/prebuilt/<hash>/`, so switching between forks never mixes caches and subsequent sessions start offline in under a second.

## Step 1: Inspect Current Setup

Run the bundled configuration helper (`scripts/configure.mjs` inside this plugin's directory):

```bash
node <plugin_dir>/scripts/configure.mjs show
```

*(Pass `--json` for machine-readable output showing `data_dir`, `config_file`, `active_profile`, `available_profiles`, `effective_source`, and `server_binary`.)*

If `server_binary` is missing, instruct the user to build the Rust binary (`cargo build --release --manifest-path rust/Cargo.toml`), install `rosdistro-mcp` on `PATH`, or install `uv` (for `uvx rosdistro-mcp`).

## Step 2: Configure a Custom Fork or Local Cache

- **Point at a custom `rosdistro` fork (saved as a named profile)**:
  ```bash
  node <plugin_dir>/scripts/configure.mjs set \
    --profile my-fork \
    --index-url https://raw.githubusercontent.com/<org>/rosdistro/<branch>/index-v4.yaml \
    --distros humble,jazzy \
    --refresh-interval 300
  ```
- **Point at a local offline Format 3 cache directory**:
  ```bash
  node <plugin_dir>/scripts/configure.mjs set \
    --profile offline-lab \
    --cache-dir /path/to/extended-caches \
    --distros all \
    --refresh-interval 0
  ```
- **Switch between saved fork profiles**:
  ```bash
  node <plugin_dir>/scripts/configure.mjs use upstream
  node <plugin_dir>/scripts/configure.mjs use my-fork
  ```
- **Revert to default upstream ROS**:
  ```bash
  node <plugin_dir>/scripts/configure.mjs reset
  ```

## Step 3: Validate Strictly and Prebuild Before Reloading

Always validate a custom fork before activating it in Antigravity so schema or URL mistakes surface immediately with JSONPath diagnostics:

```bash
# Strictly validate Format 3 .json / .json.gz caches against Draft 2020-12 schema
node <plugin_dir>/scripts/configure.mjs validate

# Optional: prebuild the index into PLUGIN_DATA immediately for instant startup
node <plugin_dir>/scripts/configure.mjs prebuild
```

> **Format 3 requirement**: Extended caches must be Format 3 JSON / gzip-compressed JSON (`<distro>-extended-cache.json` or `.json.gz`). Legacy YAML (`*-extended-cache.yaml.gz`) and `.json.zst` caches are rejected explicitly.

## Step 4: Apply Changes in Antigravity

After updating `config.json`, tell the user to toggle the **ROS Distro** plugin off and back on (or restart Antigravity) so the local MCP server restarts with the new configuration, then verify loaded distros by calling `list_distros`.
