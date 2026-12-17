// Copyright 2026 Intrinsic Innovation LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

/**
 * Shared configuration, profile, and server-binary resolution for the ROS Distro
 * plugin (`launch-mcp.mjs`, `configure.mjs`, and `download-bin.mjs`), supporting
 * both Google Antigravity (`PLUGIN_ROOT` / `PLUGIN_DATA`) and Claude Code
 * (`CLAUDE_PLUGIN_ROOT` / `CLAUDE_PLUGIN_DATA`).
 *
 * Zero external dependencies — runs on Node.js >= 18 or Antigravity's bundled `agy-node`.
 */

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const DEFAULT_INDEX_URL =
  "https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml";
export const DEFAULT_REFRESH_INTERVAL = 900;
export const DEFAULT_RELEASE_REPO = "tfoote/rosdistro_agy";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const DEFAULT_PLUGIN_ROOT = path.resolve(__dirname, "..");
const DEFAULT_IS_CLAUDE_PLUGIN =
  fs.existsSync(path.join(DEFAULT_PLUGIN_ROOT, ".claude-plugin", "plugin.json")) &&
  !fs.existsSync(path.join(DEFAULT_PLUGIN_ROOT, "plugin.json"));

export const PLUGIN_ROOT = DEFAULT_IS_CLAUDE_PLUGIN
  ? sanitizeOptional(process.env.CLAUDE_PLUGIN_ROOT) ||
    sanitizeOptional(process.env.PLUGIN_ROOT) ||
    DEFAULT_PLUGIN_ROOT
  : sanitizeOptional(process.env.PLUGIN_ROOT) ||
    sanitizeOptional(process.env.CLAUDE_PLUGIN_ROOT) ||
    DEFAULT_PLUGIN_ROOT;

function readPluginVersion() {
  const candidates = [
    path.join(PLUGIN_ROOT, "plugin.json"),
    path.join(PLUGIN_ROOT, ".claude-plugin", "plugin.json"),
  ];
  for (const manifestPath of candidates) {
    try {
      if (!fs.existsSync(manifestPath)) continue;
      const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
      const version = sanitizeOptional(manifest?.version);
      if (version) return version;
    } catch {
      // Try next manifest path
    }
  }
  return "0.1.0";
}

export const PLUGIN_VERSION = readPluginVersion();

export function getPlatformKey(platform = process.platform, arch = process.arch) {
  const osMap = {
    linux: "linux",
    darwin: "darwin",
    win32: "windows",
  };
  const archMap = {
    x64: "x64",
    arm64: "arm64",
  };
  const osKey = osMap[platform];
  const archKey = archMap[arch];
  return osKey && archKey ? `${osKey}-${archKey}` : null;
}

export function sanitizeOptional(raw) {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (
    (trimmed.startsWith("${") && trimmed.endsWith("}")) ||
    (trimmed.startsWith("<") && trimmed.endsWith(">"))
  ) {
    return null;
  }
  return trimmed;
}

const IS_CLAUDE_PLUGIN =
  fs.existsSync(path.join(PLUGIN_ROOT, ".claude-plugin", "plugin.json")) &&
  !fs.existsSync(path.join(PLUGIN_ROOT, "plugin.json"));

/**
 * Determine the persistent data directory (prefers the active host's plugin data dir
 * — `PLUGIN_DATA` for Antigravity or `CLAUDE_PLUGIN_DATA` for Claude Code — then
 * `ROSDISTRO_MCP_DATA_DIR`, then XDG / OS standard user config/cache dir).
 */
export function resolveDataDir(env = process.env) {
  const orderedHostVars = IS_CLAUDE_PLUGIN
    ? [env.CLAUDE_PLUGIN_DATA, env.PLUGIN_DATA]
    : [env.PLUGIN_DATA, env.CLAUDE_PLUGIN_DATA];
  for (const raw of orderedHostVars) {
    const resolved = sanitizeOptional(raw);
    if (resolved) return path.resolve(resolved);
  }

  const fromEnv = sanitizeOptional(env.ROSDISTRO_MCP_DATA_DIR);
  if (fromEnv) return path.resolve(fromEnv);

  if (process.platform === "win32") {
    const appData = env.LOCALAPPDATA || env.APPDATA || os.homedir();
    return path.join(appData, "rosdistro-mcp");
  }
  const xdgConfig = sanitizeOptional(env.XDG_CONFIG_HOME);
  if (xdgConfig) {
    return path.join(xdgConfig, "rosdistro-mcp");
  }
  return path.join(os.homedir(), ".config", "rosdistro-mcp");
}

/**
 * Determine the user-level fallback config file path (`~/.config/rosdistro-mcp/config.json`).
 */
export function resolveUserFallbackConfigPath(env = process.env) {
  if (process.platform === "win32") {
    const appData = env.APPDATA || env.LOCALAPPDATA || os.homedir();
    return path.join(appData, "rosdistro-mcp", "config.json");
  }
  const xdgConfig = sanitizeOptional(env.XDG_CONFIG_HOME);
  if (xdgConfig) {
    return path.join(xdgConfig, "rosdistro-mcp", "config.json");
  }
  return path.join(os.homedir(), ".config", "rosdistro-mcp", "config.json");
}

/**
 * Locate the effective config file path:
 * 1. Explicit `ROSDISTRO_MCP_CONFIG` env var
 * 2. `${PLUGIN_DATA}/config.json` (when it exists)
 * 3. `~/.config/rosdistro-mcp/config.json` (when it exists)
 */
export function findConfigFile(dataDir, env = process.env) {
  const explicit = sanitizeOptional(env.ROSDISTRO_MCP_CONFIG);
  if (explicit) return path.resolve(explicit);

  const pluginCfg = path.join(dataDir, "config.json");
  if (fs.existsSync(pluginCfg)) return pluginCfg;

  const userCfg = resolveUserFallbackConfigPath(env);
  if (userCfg !== pluginCfg && fs.existsSync(userCfg)) return userCfg;

  return null;
}

export function readConfigFileSafe(configPath) {
  if (!configPath || !fs.existsSync(configPath)) return null;
  const raw = fs.readFileSync(configPath, "utf8");
  const parsed = JSON.parse(raw);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error(`Config file ${configPath} must contain a JSON object`);
  }
  return parsed;
}

export function isExecutableFile(filePath) {
  try {
    const st = fs.statSync(filePath);
    if (!st.isFile()) return false;
    if (process.platform === "win32") return true;
    fs.accessSync(filePath, fs.constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

export function findOnPath(cmdName, env = process.env) {
  const pathEnv = env.PATH || "";
  const sep = process.platform === "win32" ? ";" : ":";
  const exts =
    process.platform === "win32"
      ? (env.PATHEXT || ".EXE;.CMD;.BAT;.COM").split(";")
      : [""];
  for (const dir of pathEnv.split(sep)) {
    if (!dir) continue;
    for (const ext of exts) {
      const candidate = path.join(dir, cmdName + ext);
      if (isExecutableFile(candidate)) return candidate;
    }
  }
  return null;
}

/**
 * Resolve a locally available `rosdistro-mcp` executable (no network calls).
 *
 * Resolution order:
 * 1. `ROSDISTRO_MCP_BIN` env var or `server_bin` in config.json
 * 2. Local monorepo development builds relative to `PLUGIN_ROOT` (Rust release, Rust debug, Python venv)
 * 3. Bundled binary inside `${PLUGIN_ROOT}/bin/`
 * 4. Cached versioned/unversioned binary inside `${PLUGIN_DATA}/bin/`
 * 5. `rosdistro-mcp` on `PATH`
 * 6. Optionally `uvx rosdistro-mcp` fallback (when `allowUvxFallback` is true)
 */
export function resolveServerCommand({
  dataDir,
  configData,
  env = process.env,
  allowUvxFallback = true,
}) {
  const exe = process.platform === "win32" ? ".exe" : "";

  const explicitBin =
    sanitizeOptional(env.ROSDISTRO_MCP_BIN) ||
    sanitizeOptional(configData?.server_bin);
  if (explicitBin) {
    const resolved = path.resolve(explicitBin);
    if (!isExecutableFile(resolved)) {
      throw new Error(
        `Configured ROSDISTRO_MCP_BIN / server_bin is not an executable file: ${resolved}`
      );
    }
    return { command: resolved, prefixArgs: [], source: "explicit" };
  }

  const localCandidates = [
    [
      path.resolve(PLUGIN_ROOT, "..", "rust", "target", "release", `rosdistro-mcp${exe}`),
      "workspace-rust-release",
    ],
    [
      path.resolve(PLUGIN_ROOT, "..", "rust", "target", "debug", `rosdistro-mcp${exe}`),
      "workspace-rust-debug",
    ],
    [
      process.platform === "win32"
        ? path.resolve(PLUGIN_ROOT, "..", "python", ".venv", "Scripts", "rosdistro-mcp.exe")
        : path.resolve(PLUGIN_ROOT, "..", "python", ".venv", "bin", "rosdistro-mcp"),
      "workspace-python-venv",
    ],
    [
      path.resolve(PLUGIN_ROOT, "bin", `rosdistro-mcp${exe}`),
      "plugin-bundled",
    ],
    [
      path.resolve(dataDir, "bin", `rosdistro-mcp-${PLUGIN_VERSION}${exe}`),
      `plugin-data-release-${PLUGIN_VERSION}`,
    ],
    [
      path.resolve(dataDir, "bin", `rosdistro-mcp${exe}`),
      "plugin-data-bin",
    ],
  ];

  for (const [candidate, source] of localCandidates) {
    if (isExecutableFile(candidate)) {
      return { command: candidate, prefixArgs: [], source };
    }
  }

  const onPath = findOnPath("rosdistro-mcp", env);
  if (onPath) {
    return { command: onPath, prefixArgs: [], source: "PATH" };
  }

  if (allowUvxFallback) {
    return resolveUvxFallback({ configData, env });
  }

  return null;
}

export function resolveUvxFallback({ configData, env = process.env }) {
  const uvx = findOnPath("uvx", env);
  if (!uvx) return null;
  const pkgSpec =
    sanitizeOptional(env.ROSDISTRO_MCP_UVX_SPEC) ||
    sanitizeOptional(configData?.uvx_package) ||
    "rosdistro-mcp";
  return { command: uvx, prefixArgs: [pkgSpec], source: "uvx" };
}

/**
 * Build CLI arguments passed to `rosdistro-mcp` for a given mode (`stdio`, `validate`, `prebuild`).
 */
export function buildServerArgs({
  mode,
  dataDir,
  configPath,
  extraArgs = [],
}) {
  const args = [];
  if (mode === "stdio") {
    args.push("--transport", "stdio");
  } else if (mode === "validate") {
    args.push("--validate-only");
  } else if (mode === "prebuild") {
    args.push("--prebuild");
  }
  if (dataDir) {
    args.push("--data-dir", dataDir);
  }
  // Only pass --config-file explicitly if it lives outside <dataDir>/config.json
  if (configPath && path.resolve(configPath) !== path.resolve(dataDir, "config.json")) {
    args.push("--config-file", configPath);
  }
  args.push(...extraArgs);
  return args;
}

/**
 * Compute a human-readable summary of the effective configuration without running the server.
 */
export function summarizeEffectiveConfig(env = process.env, { dataDirOverride } = {}) {
  const override = sanitizeOptional(dataDirOverride);
  const dataDir = override ? path.resolve(override) : resolveDataDir(env);
  const configPath = findConfigFile(dataDir, env);
  const configData = readConfigFileSafe(configPath);
  const serverCmd = resolveServerCommand({ dataDir, configData, env });

  const requestedProfile = sanitizeOptional(env.ROSDISTRO_MCP_PROFILE);
  const activeProfile =
    requestedProfile || sanitizeOptional(configData?.active_profile) || null;
  const profiles =
    configData?.profiles && typeof configData.profiles === "object"
      ? configData.profiles
      : {};
  const prof = activeProfile ? profiles[activeProfile] || null : null;

  const envIndex = sanitizeOptional(env.ROSDISTRO_INDEX_URL);
  const envCache = sanitizeOptional(env.ROSDISTRO_MCP_CACHE_DIR);
  const envPrebuilt = sanitizeOptional(env.ROSDISTRO_MCP_PREBUILT_PATH);
  const envHasSource = Boolean(envIndex || envCache || envPrebuilt);

  const cfgIndex = sanitizeOptional(prof?.index_url ?? configData?.index_url);
  const cfgCache = sanitizeOptional(prof?.cache_dir ?? configData?.cache_dir);
  const cfgPrebuilt = sanitizeOptional(prof?.prebuilt_path ?? configData?.prebuilt_path);

  const effectiveSource = envHasSource
    ? {
        origin: "env",
        index_url: envIndex,
        cache_dir: envCache,
        prebuilt_path: envPrebuilt,
      }
    : cfgIndex || cfgCache || cfgPrebuilt
      ? {
          origin: activeProfile ? `config.json (profile: ${activeProfile})` : "config.json",
          index_url: cfgIndex,
          cache_dir: cfgCache,
          prebuilt_path: cfgPrebuilt,
        }
      : {
          origin: "default",
          index_url: DEFAULT_INDEX_URL,
          cache_dir: null,
          prebuilt_path: null,
        };

  const distros =
    sanitizeOptional(env.ROSDISTRO_MCP_DISTROS) ||
    sanitizeOptional(prof?.distros) ||
    sanitizeOptional(configData?.distros) ||
    null;

  const refreshRaw =
    sanitizeOptional(env.ROSDISTRO_MCP_REFRESH_INTERVAL) ??
    prof?.refresh_interval ??
    configData?.refresh_interval ??
    DEFAULT_REFRESH_INTERVAL;

  const releaseRepo =
    sanitizeOptional(env.ROSDISTRO_MCP_RELEASE_REPO) ||
    sanitizeOptional(configData?.release_repo) ||
    DEFAULT_RELEASE_REPO;

  return {
    plugin_root: PLUGIN_ROOT,
    plugin_version: PLUGIN_VERSION,
    platform: getPlatformKey(),
    release_repo: releaseRepo,
    data_dir: dataDir,
    config_file: configPath,
    default_config_target: path.join(dataDir, "config.json"),
    active_profile: activeProfile,
    available_profiles: Object.keys(profiles).sort(),
    effective_source: effectiveSource,
    distros: distros || "default (active ROS 2 distros)",
    refresh_interval: Number(refreshRaw),
    server_binary: serverCmd,
  };
}
