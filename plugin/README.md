# ROS Distro Plugin for Antigravity

Discover, inspect, and integrate packages, interfaces (`.msg`, `.srv`, `.action`), static launch summaries, `pluginlib` extensions, and `rosdep` system dependencies from the ROS ecosystem—or your own custom `rosdistro` fork—directly inside **Google Antigravity** (App, IDE, and `agy` CLI).

Powered by a **local, offline-capable `rosdistro-mcp` server** backed by ROS Distro Format 3 extended caches (`.json` / `.json.gz`), with zero query-time calls to GitHub, GitLab, PyPI, or `rosdep`.

---

## What's Included

| Component | Name | Purpose |
| :--- | :--- | :--- |
| **MCP Server** | `ros` (local `stdio`) | Exposes 13 discovery/inspection tools, 7 `ros://` resources, and 3 prompts via `scripts/launch-mcp.mjs`, caching prebuilt indexes per fork in `${PLUGIN_DATA}`. |
| **Always-On Rule** | `rules/AGENTS.md` | Guides agents to query the ROS catalog and verify exact interfaces/dependencies before inventing custom nodes or message definitions. |
| **Skill** | `ros-discover` | Search and vet ROS packages, repositories, interfaces, `pluginlib` classes, and `rosdep` keys across distros. |
| **Skill** | `ros-compose` | Architect multi-package ROS 2 systems using exact `.msg`/`.srv`/`.action` definitions, launch arguments, and plugin contracts. |
| **Skill** | `ros-pull-module` | Pull selected packages into a `colcon` workspace (`package.xml` + `rosdep`/`apt` for released binaries vs. pinned `.repos` + `vcs import` for source overlays). |
| **Skill** | `ros-configure-fork` | Configure, validate, prebuild, and switch custom `rosdistro` forks, local cache directories, and named profiles. |
| **Subagent** | `ros-architect` | Dedicated ROS ecosystem architect agent for deep multi-query surveys and integration blueprints. |

---

## Local `rosdistro-mcp` Binary (Zero-Install Auto-Bootstrap)

The plugin launches a local `rosdistro-mcp` server over `stdio` via Node.js (Antigravity automatically uses its bundled `agy-node` runtime if `node` is not on your `PATH`).

The launcher resolves the executable in the following order:

1. `ROSDISTRO_MCP_BIN` environment variable (or `server_bin` in `config.json`)
2. Local repository build (`../rust/target/release/rosdistro-mcp`, `../rust/target/debug/rosdistro-mcp`, or `../python/.venv/bin/rosdistro-mcp`, checked relative to both `${PLUGIN_ROOT}` and its `realpath` so symlinked checkouts work automatically)
3. Bundled binary in `${PLUGIN_ROOT}/bin/`
4. Cached release binary in `${PLUGIN_DATA}/bin/rosdistro-mcp-<version>`
5. `rosdistro-mcp` on `PATH`
6. **Automatic download from [GitHub Releases](https://github.com/tfoote/rosdistro_agy/releases)** — fetches the matching prebuilt Rust binary (`linux-x64`, `linux-arm64`, `darwin-arm64`, `darwin-x64`, `windows-x64`, or `windows-arm64`), verifies its SHA-256 checksum strictly, and caches it inside `${PLUGIN_DATA}/bin/` for offline use. *(Disable in air-gapped environments with `ROSDISTRO_MCP_NO_DOWNLOAD=1` or `"auto_download": false`.)*
7. `uvx rosdistro-mcp` fallback (if `uv` is installed)

### Optional: Pre-fetch or build locally

```bash
# Pre-fetch and SHA-256 verify the prebuilt binary for your platform
node scripts/configure.mjs install-binary

# Or build the Rust binary from source
cargo build --release --manifest-path rust/Cargo.toml
install -m 0755 rust/target/release/rosdistro-mcp ~/.local/bin/rosdistro-mcp

# Or install the Python implementation
pip install ./python   # or `uv tool install ./python`
```

---

## Installation

### Antigravity CLI (`agy`)

```bash
# Install directly from GitHub
agy plugin install https://github.com/tfoote/rosdistro_agy/tree/main/plugin

# Or validate and install from a local checkout
agy plugin validate --strict ./plugin
agy plugin install ./plugin
```

### Antigravity App / IDE (Prebuilt Release)

Download `ros-distro-antigravity-plugin-v<version>.zip` from [GitHub Releases](https://github.com/tfoote/rosdistro_agy/releases) and extract it into either:
- **Global (all projects)**: `~/.gemini/config/plugins/ros-distro`
- **Single ROS workspace**: `<your-robot-repo>/.agents/plugins/ros-distro`

---

## Testing / Installing from Source

### 1. Build the local `rosdistro-mcp` binary first

```bash
cargo build --release --manifest-path rust/Cargo.toml
```

*(Alternatively, install the Python server in `python/.venv`: `python3 -m venv python/.venv && python/.venv/bin/pip install -e python`.)*

Verify that Node.js is available (`node --version`)—Antigravity Desktop/Hub also bundles `agy-node` as a fallback when `"command": "node"` is launched by the host, though running `scripts/configure.mjs` directly in a terminal requires `node` (or `agy-node`).

### 2. Install or link the local `plugin/` directory

Choose the workflow that matches how you want to test:

#### Option A: Symlink into `~/.gemini/config/plugins/ros-distro` *(Recommended for live development)*

```bash
ln -s /abs/path/to/distro_mcp/plugin ~/.gemini/config/plugins/ros-distro
```

- Edits to `skills/`, `rules/`, `agents/`, and `scripts/` take effect live with no re-install.
- Gets full workspace trust and a real client-managed `${PLUGIN_DATA}` directory.
- `launch-mcp.mjs` resolves `fs.realpathSync(PLUGIN_ROOT)` so it automatically finds `../rust/target/release/rosdistro-mcp` in your checkout.

#### Option B: CLI install (`agy plugin install ./plugin`) *(Tests the exact end-user install path)*

```bash
agy plugin validate --strict ./plugin
agy plugin install ./plugin
```

*(Internal Google gLinux users without `agy` on `PATH` can run `/google/bin/releases/jetski-devs/tools/cli plugin validate --strict ./plugin` and `... plugin install ./plugin`.)*

- `plugin install` **copies** `./plugin` into `~/.gemini/config/plugins/ros-distro` (and refuses to overwrite an existing symlink; re-run `install` after editing files in `plugin/`).
- Because the installed copy lives outside the repo, point it at your local build so it doesn't try to download a GitHub Release binary:
  ```bash
  # Either place the binary on PATH:
  ln -sf /abs/path/to/distro_mcp/rust/target/release/rosdistro-mcp ~/.local/bin/rosdistro-mcp
  # Or record server_bin in config.json:
  node plugin/scripts/configure.mjs set --server-bin /abs/path/to/distro_mcp/rust/target/release/rosdistro-mcp
  ```

#### Option C: Register via `plugins.json` *(Zero-copy checkout registration)*

Create `~/.gemini/config/plugins.json` (global) or `<workspace>/.agents/plugins.json` (workspace-scoped):

```json
{
  "entries": [
    {
      "path": "/abs/path/to/distro_mcp",
      "include_only": ["plugin"]
    }
  ]
}
```

- `PLUGIN_ROOT` points directly at `<repo>/plugin`, so `../rust/target/release/rosdistro-mcp` is found automatically.
- **Note:** Plugins registered via `plugins.json` receive an empty `${PLUGIN_DATA}` (so `launch-mcp.mjs` falls back to `~/.config/rosdistro-mcp`) and use `plugin` as their directory prefix (`plugin_ros` instead of `ros_distro_ros`).

### 3. Verify and iterate

```bash
# Inspect effective binary, data dir, and index URL
node plugin/scripts/configure.mjs show

# Strictly validate the active Format 3 index/caches before launching in Antigravity
node plugin/scripts/configure.mjs validate

# Run the offline end-to-end plugin conformance suite
node shared/conformance/test_plugin_integration.mjs
```

- **Activation:** Because `ros-distro` declares no required MCP `variables` or sidecars, a newly installed plugin starts enabled and is discovered on the next agent turn with no app restart needed.
- **Checking the MCP server:** Plugin-bundled MCP servers do not appear in the **Manage MCP Servers** UI panel—verify by asking the agent to call `list_distros`.
- **Reloading after rebuilding Rust or changing config:** Skills, rules, and agents reload on the next turn, but an already-running stdio MCP server does not respawn automatically. Toggle **ROS Distro** off and back on under **Customizations → Plugins** (or run `/plugin disable ros-distro` then `/plugin enable ros-distro`) to restart `launch-mcp.mjs`.

---

## Parameterizing Custom `rosdistro` Forks & Offline Caches

While Format 3 extended caches are rolling out to upstream `ros/rosdistro`, the plugin manifests (`mcp.json` and `mcp_config.json`) configure a temporary plugin-level default via `ROSDISTRO_MCP_DEFAULT_INDEX_URL`:

```text
https://raw.githubusercontent.com/tfoote/rosdistro/refs/heads/master/index-v4.yaml
```

The underlying `rosdistro-mcp` server binary still keeps upstream `https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml` as its built-in default. Once Format 3 extended caches are deployed on upstream `ros/rosdistro`, removing the `ROSDISTRO_MCP_DEFAULT_INDEX_URL` entry from `plugin/mcp.json` and `plugin/mcp_config.json` (and `claude-plugin/.mcp.json`) seamlessly reverts the plugin to upstream `ros/rosdistro`.

Effective source precedence (highest to lowest):
1. Explicit CLI flags (`--index-url`, `--cache-dir`, `--prebuilt-path`)
2. Standard ROS / plugin environment variables (`ROSDISTRO_INDEX_URL`, `ROSDISTRO_MCP_CACHE_DIR`, `ROSDISTRO_MCP_PREBUILT_PATH`)
3. Persistent `config.json` profile or flat source (`scripts/configure.mjs`)
4. Plugin default (`ROSDISTRO_MCP_DEFAULT_INDEX_URL` from `mcp.json` / `mcp_config.json`)
5. Server upstream default (`https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml`)

You can point the plugin at any custom `rosdistro` fork, local checkout, or offline Format 3 cache directory in three ways:

### 1. Standard ROS Environment Variables (Shell / Devcontainer)

Antigravity MCP servers inherit your environment automatically, so existing ROS setups work with zero extra files:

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

### 2. Persistent Plugin Profiles (`scripts/configure.mjs`)

Save named fork profiles into `${PLUGIN_DATA}/config.json` (or `~/.config/rosdistro-mcp/config.json`) and switch cleanly between them:

```bash
# Save and activate a company rosdistro fork
node scripts/configure.mjs set \
  --profile acme-fork \
  --index-url https://raw.githubusercontent.com/acme-robotics/rosdistro/main/index-v4.yaml \
  --distros humble,jazzy \
  --refresh-interval 300

# Strictly validate the fork's Format 3 caches before using them
node scripts/configure.mjs validate

# Prebuild the Tantivy/SQLite index immediately for instant offline startup
node scripts/configure.mjs prebuild

# Switch back to upstream ROS anytime
node scripts/configure.mjs use upstream

# Inspect effective active configuration
node scripts/configure.mjs show
```

Because persistent prebuilt indexes are isolated by a SHA-256 fingerprint of `(source, distros, schema)` under `${PLUGIN_DATA}/prebuilt/<fingerprint>/`, switching forks never mixes cached packages and subsequent restarts boot offline in milliseconds.

### 3. Per-Repository Configuration (Teams)

To standardize a custom fork for every developer on a robotics repository, either:
- Set `ROSDISTRO_INDEX_URL` in `.devcontainer/devcontainer.json` (`containerEnv`), or
- Install the plugin under `.agents/plugins/ros-distro/` in your repository with `ROSDISTRO_MCP_CONFIG` pointing at a checked-in `rosdistro-mcp.json`.

---

## Example Prompts

- *"Find maintained ROS 2 Jazzy packages for 2D LiDAR SLAM and compare their licenses and dependencies."*
- *"Show me the exact fields of `nav2_msgs/action/NavigateToPose` and the launch arguments for `nav2_bringup`."*
- *"Design a ROS 2 perception and navigation stack for a differential-drive robot and generate the `package.xml` and `.repos` files."*
- *"Switch ROS discovery to our custom rosdistro fork at `https://raw.githubusercontent.com/acme/rosdistro/main/index-v4.yaml` and validate it."*

---

## Troubleshooting

- **Server fails to start / binary not found**: Run `node scripts/configure.mjs show` to see which binary path and index URL were resolved, then build the Rust release binary or set `ROSDISTRO_MCP_BIN`.
- **Inspecting plugin MCP status**: Plugin-bundled MCP servers are not listed in the **Manage MCP Servers** UI panel. Verify by asking the agent to call `list_distros`, or inspect `GetMcpServerStates` / run `node scripts/configure.mjs validate` directly to see stderr diagnostics.
- **Custom fork validation errors**: Run `node scripts/configure.mjs validate` for exact JSONPath schema diagnostics. Format 3 extended caches must be `.json` or `.json.gz` (legacy `.yaml.gz` and `.json.zst` extended caches are explicitly rejected).
- **Changes to `config.json` or local Rust builds didn't take effect yet**: Toggle the **ROS Distro** plugin off and back on in Antigravity (**Customizations → Installed**) so the local `stdio` server restarts with the updated config or binary.

---

## Making a Release

Releases are built and published automatically by [`.github/workflows/release.yml`](https://github.com/tfoote/rosdistro_agy/blob/main/.github/workflows/release.yml) whenever a `v*` Git tag is pushed (or on demand via `workflow_dispatch`).

### 1. Bump and Align Versions

The release workflow strictly enforces that `rust/Cargo.toml`, `plugin/plugin.json`, `claude-plugin/.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, and the pushed Git tag (`v<version>`) all match, and builds Rust with `--locked`:

1. Set the new version (e.g. `0.2.0` or `0.2.0-rc.1`) in:
   - `plugin/plugin.json` (`"version"`)
   - `claude-plugin/.claude-plugin/plugin.json` (`"version"`)
   - `.claude-plugin/marketplace.json` (`"metadata.version"` and `"plugins[0].version"`)
   - `rust/Cargo.toml` (`[package].version`)
2. Refresh `rust/Cargo.lock` so `cargo build --release --locked` succeeds in CI:
   ```bash
   cargo update --workspace --manifest-path rust/Cargo.toml
   ```
3. *(Recommended)* Keep the Python server version aligned in `python/pyproject.toml` and `python/src/rosdistro_mcp/__init__.py`.

### 2. Validate Locally Before Tagging

```bash
# Strict Rust check & unit/integration tests
RUSTFLAGS="-D warnings" cargo check --manifest-path rust/Cargo.toml --all-targets --locked
cargo test --manifest-path rust/Cargo.toml --all-targets --locked

# Antigravity & Claude Code plugin schema & end-to-end integration tests
agy plugin validate --strict ./plugin        # if agy CLI is installed
claude plugin validate .                     # if claude CLI is installed
claude plugin validate ./claude-plugin       # if claude CLI is installed
node shared/conformance/test_plugin_integration.mjs
```

Make sure the main [CI workflow](https://github.com/tfoote/rosdistro_agy/blob/main/.github/workflows/ci.yml) is green on `main`.

### 3. Optional: Dry-Run Build via `workflow_dispatch`

Before pushing a public tag, you can run **Release Prebuilt Binaries & Antigravity Plugin** manually from the GitHub Actions UI (or `gh workflow run release.yml`) with `publish_release=false` (the default). This compiles and smoke-tests all 6 platforms and uploads the `assembled-release-v<version>` workflow artifact without creating a GitHub Release.

### 4. Commit, Tag, and Push

```bash
git commit -am "Release v0.2.0"
git push origin main
git tag -a v0.2.0 -m "Release v0.2.0"
git push origin v0.2.0
```

Tags containing a hyphen after `v` (e.g. `v0.2.0-rc.1`) are automatically marked as GitHub **prereleases**.

### What Gets Published

The workflow natively builds, verifies (`--version`, `--validate-only`, and live `stdio` MCP `initialize`), checksums, and attaches the following assets to the GitHub Release:

- **Prebuilt `rosdistro-mcp` binaries (6 platforms)**:
  - `linux-x64` (`x86_64-unknown-linux-gnu`) & `linux-arm64` (`aarch64-unknown-linux-gnu`) — built in `ubuntu:22.04` (glibc 2.35) containers for compatibility across Ubuntu 22.04+ (ROS 2 Humble/Jazzy/Lyrical), Debian 12+, Jetson, and Raspberry Pi OS
  - `darwin-arm64` (`aarch64-apple-darwin`) & `darwin-x64` (`x86_64-apple-darwin`) (`MACOSX_DEPLOYMENT_TARGET=11.0`)
  - `windows-x64` (`x86_64-pc-windows-msvc`) & `windows-arm64` (`aarch64-pc-windows-msvc`)
- **`rosdistro-mcp-manifest.json`** — platform download URLs and SHA-256 checksums used by `scripts/download-bin.mjs` (resolving `v<plugin.json version>` first, falling back to `latest`).
- **`ros-distro-antigravity-plugin-v<version>.zip`** — self-contained Antigravity plugin bundle with `release-manifest.json` embedded for offline-first SHA-256 verification.
- **`ros-distro-claude-plugin-v<version>.zip`** — self-contained Claude Code plugin bundle (including `.claude-plugin/plugin.json`, `.mcp.json`, and embedded `release-manifest.json`) for offline-first SHA-256 verification.
- **`SHA256SUMS.txt`** — consolidated SHA-256 checksums for all published assets.

### 5. Post-Release Verification

Once the GitHub Release is live, verify binary auto-download and checksum validation end-to-end:

```bash
node plugin/scripts/configure.mjs install-binary --force
```

---

## License

Apache-2.0.
