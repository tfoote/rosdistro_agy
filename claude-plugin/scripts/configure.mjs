#!/usr/bin/env node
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
 * Configuration helper for the ROS Distro plugin (Antigravity & Claude Code).
 *
 * Manages custom `rosdistro` forks, local Format 3 cache directories, named profiles,
 * prebuilt release binary installation, strict Draft 2020-12 fork validation, and
 * prebuilt index warming in `${PLUGIN_DATA}/config.json`, `${CLAUDE_PLUGIN_DATA}/config.json`,
 * or `~/.config/rosdistro-mcp/config.json`.
 */

import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import {
  DEFAULT_INDEX_URL,
  DEFAULT_REFRESH_INTERVAL,
  buildServerArgs,
  findConfigFile,
  readConfigFileSafe,
  resolveDataDir,
  resolveServerCommand,
  resolveUvxFallback,
  sanitizeOptional,
  summarizeEffectiveConfig,
} from "./config-lib.mjs";
import { ensureReleaseBinary } from "./download-bin.mjs";

const USAGE = `Usage: node configure.mjs <command> [options]

Commands:
  show [--json]                       Show active source, profiles, data dir, and resolved binary
  set [options]                       Save a custom rosdistro fork or local cache dir to config.json
      --index-url <url|path>          HTTP(S), file://, or local path to index-v4.yaml
      --cache-dir <dir>               Local directory of <distro>-extended-cache.json(.gz) files
      --distros <csv|all>             Comma-separated distro names (e.g. humble,jazzy) or 'all'
      --refresh-interval <seconds>    Background polling interval (0 = strictly offline)
      --schema-path <path>            Optional custom Draft 2020-12 schema JSON path
      --server-bin <path>             Optional explicit path to rosdistro-mcp executable
      --profile <name>                Save into a named profile and make it active
      --no-activate                   When used with --profile, save without switching active_profile
      --config-file <path>            Explicit config.json target path
  use <profile> [--config-file <p>]   Switch active_profile to an existing named profile
  delete-profile <name>               Delete a named profile from config.json
  install-binary [--force]            Download & SHA-256-verify prebuilt rosdistro-mcp binary into data-dir
  validate [--profile <name>]         Strictly validate the active fork/cache via --validate-only
  prebuild [--profile <name>]         Prebuild the active fork/cache into data-dir immediately
  reset [--config-file <path>]        Remove config.json to revert to upstream ROS defaults

Global options (supported by all commands):
  --data-dir <dir>                    Override persistent plugin data directory
`;

function parseFlags(argv) {
  const positionals = [];
  const flags = {};
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--help" || arg === "-h") {
      flags.help = true;
    } else if (arg === "--json" || arg === "--no-activate" || arg === "--force") {
      flags[arg.slice(2)] = true;
    } else if (arg.startsWith("--")) {
      const eq = arg.indexOf("=");
      if (eq !== -1) {
        flags[arg.slice(2, eq)] = arg.slice(eq + 1);
      } else {
        const key = arg.slice(2);
        if (i + 1 >= argv.length) {
          throw new Error(`Missing value for flag --${key}`);
        }
        flags[key] = argv[++i];
      }
    } else {
      positionals.push(arg);
    }
  }
  return { positionals, flags };
}

function resolveCliDataDir(flags) {
  const explicit = sanitizeOptional(flags["data-dir"]);
  if (explicit) return path.resolve(explicit);
  return resolveDataDir(process.env);
}

function getWritableConfigPath(dataDir, flags) {
  if (flags["config-file"]) return path.resolve(flags["config-file"]);
  const existing = findConfigFile(dataDir, process.env);
  return existing || path.join(dataDir, "config.json");
}

function writeJsonAtomic(filePath, obj) {
  const dir = path.dirname(filePath);
  fs.mkdirSync(dir, { recursive: true });
  const tmp = `${filePath}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(obj, null, 2) + "\n", "utf8");
  fs.renameSync(tmp, filePath);
}

function cmdShow(flags) {
  const summary = summarizeEffectiveConfig(process.env, {
    dataDirOverride: flags["data-dir"],
  });
  if (flags.json) {
    process.stdout.write(JSON.stringify(summary, null, 2) + "\n");
    return;
  }
  console.log("ROS Distro MCP Plugin Configuration");
  console.log("-----------------------------------");
  console.log(`Plugin root:       ${summary.plugin_root}`);
  console.log(`Plugin version:    ${summary.plugin_version}`);
  console.log(`Platform:          ${summary.platform || `${process.platform}/${process.arch}`}`);
  console.log(`Release repo:      ${summary.release_repo}`);
  console.log(`Data dir:          ${summary.data_dir}`);
  console.log(
    `Config file:       ${summary.config_file || `(none; writes go to ${summary.default_config_target})`}`
  );
  console.log(`Active profile:    ${summary.active_profile || "(none)"}`);
  console.log(
    `Saved profiles:    ${summary.available_profiles.length ? summary.available_profiles.join(", ") : "(none)"}`
  );
  console.log(`Source origin:     ${summary.effective_source.origin}`);
  if (summary.effective_source.index_url) {
    console.log(`Index URL:         ${summary.effective_source.index_url}`);
  }
  if (summary.effective_source.cache_dir) {
    console.log(`Cache dir:         ${summary.effective_source.cache_dir}`);
  }
  if (summary.effective_source.prebuilt_path) {
    console.log(`Prebuilt path:     ${summary.effective_source.prebuilt_path}`);
  }
  console.log(`Distros:           ${summary.distros}`);
  console.log(`Refresh interval:  ${summary.refresh_interval}s`);
  console.log(
    `Server binary:     ${
      summary.server_binary
        ? `${summary.server_binary.command} ${summary.server_binary.prefixArgs.join(" ")} (${summary.server_binary.source})`.trim()
        : "(not cached yet — auto-downloads on first launch, or run `install-binary`)"
    }`
  );
}

function cmdSet(flags) {
  const dataDir = resolveCliDataDir(flags);
  const cfgPath = getWritableConfigPath(dataDir, flags);
  const cfg = readConfigFileSafe(cfgPath) || {};

  const indexUrl = sanitizeOptional(flags["index-url"]);
  const cacheDir = sanitizeOptional(flags["cache-dir"]);
  const distros = sanitizeOptional(flags.distros);
  const schemaPath = sanitizeOptional(flags["schema-path"]);
  const serverBin = sanitizeOptional(flags["server-bin"]);
  const profileName = sanitizeOptional(flags.profile);

  let refreshInterval;
  if (flags["refresh-interval"] !== undefined) {
    const parsed = Number(flags["refresh-interval"]);
    if (!Number.isInteger(parsed) || parsed < 0) {
      throw new Error(
        `Invalid --refresh-interval "${flags["refresh-interval"]}" (expected non-negative integer)`
      );
    }
    refreshInterval = parsed;
  }

  if (
    !indexUrl &&
    !cacheDir &&
    !distros &&
    refreshInterval === undefined &&
    !schemaPath &&
    !serverBin
  ) {
    throw new Error(
      "Specify at least one setting (--index-url, --cache-dir, --distros, --refresh-interval, --schema-path, or --server-bin)"
    );
  }

  if (serverBin) {
    cfg.server_bin = path.resolve(serverBin);
  }

  const applySourceFields = (target) => {
    if (indexUrl) {
      target.index_url = indexUrl;
      if (!cacheDir) delete target.cache_dir;
    }
    if (cacheDir) {
      target.cache_dir = path.resolve(cacheDir);
      if (!indexUrl) delete target.index_url;
    }
    if (distros) {
      target.distros = distros;
    }
    if (refreshInterval !== undefined) {
      target.refresh_interval = refreshInterval;
    }
    if (schemaPath) {
      target.schema_path = path.resolve(schemaPath);
    }
  };

  if (profileName) {
    if (!cfg.profiles || typeof cfg.profiles !== "object") {
      cfg.profiles = {
        upstream: {
          index_url: DEFAULT_INDEX_URL,
          refresh_interval: DEFAULT_REFRESH_INTERVAL,
        },
      };
    }
    const prof = { ...(cfg.profiles[profileName] || {}) };
    applySourceFields(prof);
    cfg.profiles[profileName] = prof;
    if (!flags["no-activate"]) {
      cfg.active_profile = profileName;
    }
  } else {
    applySourceFields(cfg);
    if (indexUrl || cacheDir) {
      delete cfg.active_profile;
    }
  }

  writeJsonAtomic(cfgPath, cfg);
  console.log(`Saved configuration to ${cfgPath}`);
  if (profileName) {
    console.log(
      `Profile '${profileName}' updated${flags["no-activate"] ? "" : " and activated"}.`
    );
  }
  console.log(
    "Next: run `node configure.mjs validate` to verify the fork, then reload the ROS Distro plugin (toggle it in Antigravity, or run `/reload-plugins` / restart Claude Code)."
  );
}

function cmdUse(positionals, flags) {
  const profileName = sanitizeOptional(positionals[0]);
  if (!profileName) {
    throw new Error("Usage: node configure.mjs use <profile>");
  }
  const dataDir = resolveCliDataDir(flags);
  const cfgPath = getWritableConfigPath(dataDir, flags);
  const cfg = readConfigFileSafe(cfgPath);
  if (!cfg || !cfg.profiles || !cfg.profiles[profileName]) {
    const avail = cfg?.profiles ? Object.keys(cfg.profiles).sort() : [];
    throw new Error(
      `Profile '${profileName}' not found in ${cfgPath} (available: ${avail.join(", ") || "none"})`
    );
  }
  cfg.active_profile = profileName;
  writeJsonAtomic(cfgPath, cfg);
  console.log(`Active profile switched to '${profileName}' in ${cfgPath}.`);
  console.log(
    "Reload the ROS Distro plugin (toggle it in Antigravity, or run `/reload-plugins` / restart Claude Code) to apply immediately."
  );
}

function cmdDeleteProfile(positionals, flags) {
  const profileName = sanitizeOptional(positionals[0]);
  if (!profileName) {
    throw new Error("Usage: node configure.mjs delete-profile <profile>");
  }
  const dataDir = resolveCliDataDir(flags);
  const cfgPath = getWritableConfigPath(dataDir, flags);
  const cfg = readConfigFileSafe(cfgPath);
  if (!cfg?.profiles?.[profileName]) {
    throw new Error(`Profile '${profileName}' does not exist in ${cfgPath}`);
  }
  delete cfg.profiles[profileName];
  if (cfg.active_profile === profileName) {
    delete cfg.active_profile;
  }
  writeJsonAtomic(cfgPath, cfg);
  console.log(`Deleted profile '${profileName}' from ${cfgPath}.`);
}

async function cmdInstallBinary(flags) {
  const dataDir = resolveCliDataDir(flags);
  fs.mkdirSync(dataDir, { recursive: true });
  const configPath = flags["config-file"]
    ? path.resolve(flags["config-file"])
    : findConfigFile(dataDir, process.env);
  const configData = readConfigFileSafe(configPath);
  const installed = await ensureReleaseBinary({
    dataDir,
    configData,
    env: process.env,
    force: Boolean(flags.force),
  });
  if (!installed) {
    throw new Error("Binary download was skipped because auto-download is disabled.");
  }
  console.log(`Installed verified binary at ${installed.command} (${installed.source})`);
}

async function cmdRunServer(mode, flags) {
  const dataDir = resolveCliDataDir(flags);
  fs.mkdirSync(dataDir, { recursive: true });
  const configPath = flags["config-file"]
    ? path.resolve(flags["config-file"])
    : findConfigFile(dataDir, process.env);
  const configData = readConfigFileSafe(configPath);
  let server = resolveServerCommand({
    dataDir,
    configData,
    env: process.env,
    allowUvxFallback: false,
  });
  if (!server) {
    try {
      server = await ensureReleaseBinary({ dataDir, configData, env: process.env });
    } catch (err) {
      console.error(`[ros-distro-plugin] Prebuilt binary download failed: ${err.message}`);
    }
  }
  if (!server) {
    server = resolveUvxFallback({ configData, env: process.env });
  }
  if (!server) {
    throw new Error(
      "Could not locate or download `rosdistro-mcp`. Run `node configure.mjs install-binary`, build from source (`cargo build --release --manifest-path rust/Cargo.toml`), put it on PATH, or install `uvx`."
    );
  }
  const extraArgs = [];
  if (flags.profile) extraArgs.push("--profile", flags.profile);
  const args = [
    ...server.prefixArgs,
    ...buildServerArgs({
      mode,
      dataDir,
      configPath,
      configData,
      env: process.env,
      extraArgs,
    }),
  ];
  const res = spawnSync(server.command, args, {
    stdio: "inherit",
    env: process.env,
  });
  if (res.error) throw res.error;
  process.exit(res.status ?? 0);
}

function cmdReset(flags) {
  const dataDir = resolveCliDataDir(flags);
  const cfgPath = getWritableConfigPath(dataDir, flags);
  if (fs.existsSync(cfgPath)) {
    fs.unlinkSync(cfgPath);
    console.log(`Removed ${cfgPath}. Reverted to default ROS configuration.`);
  } else {
    console.log(`No config file at ${cfgPath}; already using default ROS configuration.`);
  }
}

async function main() {
  const [command, ...rest] = process.argv.slice(2);
  if (!command || command === "--help" || command === "-h" || command === "help") {
    console.log(USAGE);
    process.exit(0);
  }
  const { positionals, flags } = parseFlags(rest);
  if (flags.help) {
    console.log(USAGE);
    process.exit(0);
  }

  switch (command) {
    case "show":
      cmdShow(flags);
      break;
    case "set":
      cmdSet(flags);
      break;
    case "use":
      cmdUse(positionals, flags);
      break;
    case "delete-profile":
      cmdDeleteProfile(positionals, flags);
      break;
    case "install-binary":
      await cmdInstallBinary(flags);
      break;
    case "validate":
      await cmdRunServer("validate", flags);
      break;
    case "prebuild":
      await cmdRunServer("prebuild", flags);
      break;
    case "reset":
      cmdReset(flags);
      break;
    default:
      throw new Error(`Unknown command '${command}'. Run with --help for usage.`);
  }
}

main().catch((err) => {
  console.error(`Error: ${err.message}`);
  process.exit(1);
});
