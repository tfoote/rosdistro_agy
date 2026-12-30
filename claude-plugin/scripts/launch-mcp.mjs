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
 * MCP stdio launcher for `rosdistro-mcp` (Antigravity & Claude Code plugins).
 *
 * - Keeps stdout 100% pure JSON-RPC (all launcher diagnostics go strictly to stderr).
 * - Resolves the local `rosdistro-mcp` binary (explicit override, dev build, bundled/cached binary, PATH).
 * - If not installed locally, downloads and SHA-256-verifies the prebuilt platform binary from
 *   GitHub Releases (`tfoote/rosdistro_agy`) into `${PLUGIN_DATA}/bin/` (or `${CLAUDE_PLUGIN_DATA}/bin/`),
 *   falling back to `uvx` if offline.
 * - Wires persistent `--data-dir` (`PLUGIN_DATA`, `CLAUDE_PLUGIN_DATA`, or OS fallback) so custom
 *   rosdistro forks and upstream indexes cache prebuilt snapshots cleanly across restarts and work offline.
 */

import { spawn } from "node:child_process";
import fs from "node:fs";
import {
  buildServerArgs,
  findConfigFile,
  readConfigFileSafe,
  resolveDataDir,
  resolveServerCommand,
  resolveUvxFallback,
} from "./config-lib.mjs";
import { ensureReleaseBinary } from "./download-bin.mjs";

function logStderr(msg) {
  process.stderr.write(`[ros-distro-plugin] ${msg}\n`);
}

async function main() {
  const dataDir = resolveDataDir(process.env);
  fs.mkdirSync(dataDir, { recursive: true });

  const configPath = findConfigFile(dataDir, process.env);
  let configData = null;
  try {
    configData = readConfigFileSafe(configPath);
  } catch (err) {
    logStderr(`Invalid configuration file (${configPath}): ${err.message}`);
    process.exit(1);
  }

  let server;
  try {
    // Check local native binaries first (zero network calls)
    server = resolveServerCommand({
      dataDir,
      configData,
      env: process.env,
      allowUvxFallback: false,
    });
  } catch (err) {
    logStderr(err.message);
    process.exit(1);
  }

  // If no local native binary exists yet, bootstrap the SHA-256-verified prebuilt release binary
  if (!server) {
    try {
      server = await ensureReleaseBinary({ dataDir, configData, env: process.env });
    } catch (err) {
      logStderr(`Prebuilt binary download failed: ${err.message}`);
    }
  }

  // Fallback to uvx if available
  if (!server) {
    server = resolveUvxFallback({ configData, env: process.env });
  }

  if (!server) {
    logStderr(
      [
        "Could not locate or download the `rosdistro-mcp` executable.",
        "Install or build it using one of the following options:",
        "  1. Prebuilt release binary: node scripts/configure.mjs install-binary",
        "  2. Build from source (Rust): cargo build --release --manifest-path rust/Cargo.toml",
        "     (or place `rosdistro-mcp` on PATH / set ROSDISTRO_MCP_BIN=/path/to/rosdistro-mcp)",
        "  3. Python / uvx: install `uv` (https://docs.astral.sh/uv/) or `pip install rosdistro-mcp`",
      ].join("\n")
    );
    process.exit(1);
  }

  const serverArgs = [
    ...server.prefixArgs,
    ...buildServerArgs({
      mode: "stdio",
      dataDir,
      configPath,
      configData,
      env: process.env,
      extraArgs: process.argv.slice(2),
    }),
  ];

  logStderr(
    `Launching ${server.command} (${server.source}) with data-dir=${dataDir}${
      configPath ? `, config=${configPath}` : ""
    }`
  );

  const child = spawn(server.command, serverArgs, {
    stdio: ["inherit", "inherit", "inherit"],
    env: process.env,
  });

  const forwardSignal = (sig) => {
    if (!child.killed) {
      child.kill(sig);
    }
  };
  process.on("SIGINT", () => forwardSignal("SIGINT"));
  process.on("SIGTERM", () => forwardSignal("SIGTERM"));

  child.on("error", (err) => {
    logStderr(`Failed to spawn ${server.command}: ${err.message}`);
    process.exit(1);
  });

  child.on("exit", (code, signal) => {
    if (signal) {
      process.kill(process.pid, signal);
    } else {
      process.exit(code ?? 0);
    }
  });
}

main().catch((err) => {
  logStderr(`Fatal launcher error: ${err.message}`);
  process.exit(1);
});
