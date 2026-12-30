# ROS Distro Plugin for Claude Code

Discover, inspect, and integrate packages, interfaces (`.msg`, `.srv`, `.action`), static launch summaries, `pluginlib` extensions, and `rosdep` system dependencies from the ROS ecosystem—or your own custom `rosdistro` fork—directly inside **Claude Code**.

Powered by a **local, offline-capable `rosdistro-mcp` server** backed by ROS Distro Format 3 extended caches (`.json` / `.json.gz`), with zero query-time calls to GitHub, GitLab, PyPI, or `rosdep`.

---

## What's Included

| Component | Name | Purpose |
| :--- | :--- | :--- |
| **MCP Server** | `ros` (local `stdio` via `.mcp.json`) | Exposes 13 discovery/inspection tools, 7 `ros://` resources, and 3 prompts via `scripts/launch-mcp.mjs`, caching prebuilt indexes per fork in `${CLAUDE_PLUGIN_DATA}`. |
| **SessionStart Hook** | `hooks/hooks.json` | Injects concise ROS discovery routing guidance on session start, resume, and after `/compact` so Claude checks the live `ros` catalog before inventing custom nodes or message definitions. |
| **Skill** | `ros-discover` (`/ros-distro:ros-discover`) | Search and vet ROS packages, repositories, interfaces, `pluginlib` classes, and `rosdep` keys across distros. |
| **Skill** | `ros-compose` (`/ros-distro:ros-compose`) | Architect multi-package ROS 2 systems using exact `.msg`/`.srv`/`.action` definitions, launch arguments, and plugin contracts. |
| **Skill** | `ros-pull-module` (`/ros-distro:ros-pull-module`) | Pull selected packages into a `colcon` workspace (`package.xml` + `rosdep`/`apt` for released binaries vs. pinned `.repos` + `vcs import` for source overlays). |
| **Skill** | `ros-configure-fork` (`/ros-distro:ros-configure-fork`) | Configure, validate, prebuild, and switch custom `rosdistro` forks, local cache directories, and named profiles. |
| **Subagent** | `ros-architect` | Dedicated ROS ecosystem architect subagent for deep multi-query surveys and integration blueprints. |

---

## Local `rosdistro-mcp` Binary (Zero-Install Auto-Bootstrap)

The plugin launches a local `rosdistro-mcp` server over `stdio` via Node.js (`>= 18`, required by Claude Code).

The launcher resolves the executable in the following order:

1. `ROSDISTRO_MCP_BIN` environment variable (or `server_bin` in `config.json`)
2. Local repository build (`../rust/target/release/rosdistro-mcp`, `../rust/target/debug/rosdistro-mcp`, or `../python/.venv/bin/rosdistro-mcp`, checked relative to both `${CLAUDE_PLUGIN_ROOT}` and its `realpath`)
3. Bundled binary in `${CLAUDE_PLUGIN_ROOT}/bin/`
4. Cached release binary in `${CLAUDE_PLUGIN_DATA}/bin/rosdistro-mcp-<version>`
5. `rosdistro-mcp` on `PATH`
6. **Automatic download from [GitHub Releases](https://github.com/tfoote/rosdistro_agy/releases)** — fetches the matching prebuilt Rust binary (`linux-x64`, `linux-arm64`, `darwin-arm64`, `darwin-x64`, `windows-x64`, or `windows-arm64`), verifies its SHA-256 checksum strictly, and caches it inside `${CLAUDE_PLUGIN_DATA}/bin/` for offline use. *(Disable in air-gapped environments with `ROSDISTRO_MCP_NO_DOWNLOAD=1` or `"auto_download": false`.)*
7. `uvx rosdistro-mcp` fallback (if `uv` is installed)

### Optional: Pre-fetch or build locally

```bash
# Pre-fetch and SHA-256 verify the prebuilt binary for your platform
node claude-plugin/scripts/configure.mjs install-binary

# Or build the Rust binary from source
cargo build --release --manifest-path rust/Cargo.toml
install -m 0755 rust/target/release/rosdistro-mcp ~/.local/bin/rosdistro-mcp

# Or install the Python implementation
pip install ./python   # or `uv tool install ./python`
```

---

## Installation

### 1. From GitHub via Claude Code Marketplace (Recommended)

This repository includes a root marketplace catalog at `.claude-plugin/marketplace.json`.

**Inside a Claude Code session:**

```text
/plugin marketplace add tfoote/rosdistro_agy
/plugin install ros-distro@rosdistro-mcp
```

**Or from your terminal shell:**

```bash
claude plugin marketplace add tfoote/rosdistro_agy
claude plugin install ros-distro@rosdistro-mcp
```

Choose `user` scope to enable ROS discovery across all repositories, or `project` scope to share it with your team in `.claude/settings.json`.

### 2. From a Local Checkout (Development / Testing)

```bash
# Validate both the marketplace catalog and the plugin manifest
claude plugin validate .
claude plugin validate ./claude-plugin

# Launch a session with the local plugin directory loaded directly
claude --plugin-dir ./claude-plugin
```

### 3. From a GitHub Release Archive

Download `ros-distro-claude-plugin-v<version>.zip` from [GitHub Releases](https://github.com/tfoote/rosdistro_agy/releases) (which embeds pinned SHA-256 checksums in `release-manifest.json` for offline-first binary verification), extract it, and load it with:

```bash
claude --plugin-dir /path/to/extracted-ros-distro-claude-plugin
```

---

## Parameterizing Custom `rosdistro` Forks & Offline Caches

While Format 3 extended caches are rolling out to upstream `ros/rosdistro`, `.mcp.json` sets a temporary plugin-level default via `ROSDISTRO_MCP_DEFAULT_INDEX_URL`:

```text
https://raw.githubusercontent.com/tfoote/rosdistro/refs/heads/master/index-v4.yaml
```

The underlying `rosdistro-mcp` server still defaults to upstream `https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml`, so removing `ROSDISTRO_MCP_DEFAULT_INDEX_URL` from `.mcp.json` once upstream deploys Format 3 caches reverts cleanly to upstream. Higher-precedence overrides (`ROSDISTRO_INDEX_URL`, `ROSDISTRO_MCP_CACHE_DIR`, or `configure.mjs` profiles) always win over the plugin default.

You can point the plugin at any custom `rosdistro` fork, local checkout, or offline Format 3 cache directory in three ways (highest to lowest precedence):

### 1. Standard ROS Environment Variables (Shell / Devcontainer)

Claude Code MCP servers inherit your shell/devcontainer environment automatically, so existing ROS setups work with zero extra files:

```bash
export ROSDISTRO_INDEX_URL="https://raw.githubusercontent.com/my-org/rosdistro/main/index-v4.yaml"
export ROSDISTRO_MCP_DISTROS="humble,jazzy"   # or "all"
export ROSDISTRO_MCP_REFRESH_INTERVAL=300     # 0 for strictly offline
```

For an air-gapped local Format 3 cache directory:

```bash
export ROSDISTRO_MCP_CACHE_DIR="/opt/ros-extended-caches"
export ROSDISTRO_MCP_REFRESH_INTERVAL=0
```

### 2. Persistent Plugin Profiles (`scripts/configure.mjs` or `/ros-distro:ros-configure-fork`)

Ask Claude to run `/ros-distro:ros-configure-fork`, or manage named fork profiles directly in `${CLAUDE_PLUGIN_DATA}/config.json` (or `~/.config/rosdistro-mcp/config.json`):

```bash
# Save and activate a company rosdistro fork
node claude-plugin/scripts/configure.mjs set \
  --profile acme-fork \
  --index-url https://raw.githubusercontent.com/acme-robotics/rosdistro/main/index-v4.yaml \
  --distros humble,jazzy \
  --refresh-interval 300

# Strictly validate the fork's Format 3 caches before using them
node claude-plugin/scripts/configure.mjs validate

# Prebuild the Tantivy/SQLite index immediately for instant offline startup
node claude-plugin/scripts/configure.mjs prebuild

# Switch back to upstream ROS anytime
node claude-plugin/scripts/configure.mjs use upstream

# Inspect effective active configuration
node claude-plugin/scripts/configure.mjs show
```

Because persistent prebuilt indexes are isolated by a SHA-256 fingerprint of `(source, distros, schema)` under `${CLAUDE_PLUGIN_DATA}/prebuilt/<fingerprint>/`, switching forks never mixes cached packages and subsequent restarts boot offline in milliseconds.

### 3. Per-Repository Configuration (Teams)

To standardize the plugin and a custom fork for every developer on a robotics repository:
- Add `tfoote/rosdistro_agy` and `ros-distro@rosdistro-mcp` via `project` scope (`/plugin install ros-distro@rosdistro-mcp`), and
- Set `ROSDISTRO_INDEX_URL` (or `ROSDISTRO_MCP_CONFIG`) in `.devcontainer/devcontainer.json` (`containerEnv`) or your team shell profile.

---

## Example Prompts & Slash Skills

You can either describe your robotics task naturally or invoke a skill directly:

- `/ros-distro:ros-discover` — *"Find maintained ROS 2 Jazzy packages for 2D LiDAR SLAM and compare their licenses and dependencies."*
- `/ros-distro:ros-compose` — *"Design a ROS 2 navigation stack using existing Nav2 packages, exact action interfaces, and launch arguments."*
- `/ros-distro:ros-pull-module` — *"Pull the right ROS 2 camera calibration and AprilTag packages into my workspace with `package.xml` and `.repos` entries."*
- `/ros-distro:ros-configure-fork` — *"Switch ROS discovery to our custom rosdistro fork at `https://raw.githubusercontent.com/acme/rosdistro/main/index-v4.yaml` and validate it."*

---

## Troubleshooting

- **Inspect MCP server status**: Run `/mcp` inside Claude Code to verify the `ros` server is connected and inspect its 13 tools (`mcp__plugin_ros-distro_ros__*`).
- **Inspect hooks**: Run `/hooks` inside Claude Code to confirm the `SessionStart` routing hook is loaded.
- **Server fails to start / binary not found**: Run `node claude-plugin/scripts/configure.mjs show` to see which binary path was checked, then run `install-binary`, build the Rust release binary, or set `ROSDISTRO_MCP_BIN`.
- **Custom fork validation errors**: Run `node claude-plugin/scripts/configure.mjs validate` for exact JSONPath schema diagnostics. Format 3 extended caches must be `.json` or `.json.gz` (legacy `.yaml.gz` and `.json.zst` extended caches are explicitly rejected).
- **Changes to `config.json` didn't take effect yet**: Run `/reload-plugins` (or reconnect `ros` via `/mcp`, or restart Claude Code) so the local `stdio` server restarts with the updated config.

---

## Release Alignment

Releases are built and published automatically by [`.github/workflows/release.yml`](https://github.com/tfoote/rosdistro_agy/blob/main/.github/workflows/release.yml) on `v*` tag pushes. Keep versions aligned across:
- `rust/Cargo.toml`
- `plugin/plugin.json`
- `claude-plugin/.claude-plugin/plugin.json`
- `.claude-plugin/marketplace.json` (`metadata.version` and `plugins[].version`)

Each release publishes `ros-distro-claude-plugin-v<version>.zip` alongside `ros-distro-antigravity-plugin-v<version>.zip` and all 6 platform `rosdistro-mcp` binaries. See [`plugin/README.md`](../plugin/README.md#making-a-release) for the full release checklist.

---

## License

Apache-2.0.
