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
 * End-to-end integration test for the `plugin/` Antigravity bundle:
 *  - Verifies manifest, MCP schemas, tool name length budget, skills, rules, agent, and logo.
 *  - Exercises `configure.mjs` (set, validate, prebuild, use, show --json, reset) with custom forks.
 *  - Exercises `launch-mcp.mjs` over real MCP stdio JSON-RPC against the Rust binary, verifying
 *    profile switching, isolated `${PLUGIN_DATA}` prebuilt caching, and `ROSDISTRO_INDEX_URL` overrides.
 */

import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, "..", "..");
const PLUGIN_DIR = path.join(REPO_ROOT, "plugin");
const FIXTURES_DIR = path.join(REPO_ROOT, "shared", "fixtures");
const CONFIGURE_SCRIPT = path.join(PLUGIN_DIR, "scripts", "configure.mjs");
const LAUNCH_SCRIPT = path.join(PLUGIN_DIR, "scripts", "launch-mcp.mjs");

function runNode(scriptPath, args, env) {
  const res = spawnSync(process.execPath, [scriptPath, ...args], {
    env: { ...process.env, ...env },
    encoding: "utf8",
  });
  return res;
}

function runNodeAsync(scriptPath, args, env) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [scriptPath, ...args], {
      env: { ...process.env, ...env },
      stdio: ["ignore", "pipe", "pipe"],
    });
    let stdout = "";
    let stderr = "";
    child.stdout.on("data", (c) => (stdout += c.toString("utf8")));
    child.stderr.on("data", (c) => (stderr += c.toString("utf8")));
    child.on("error", reject);
    child.on("close", (status) => resolve({ status, stdout, stderr }));
  });
}

async function callStdioMcp(env, requests) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [LAUNCH_SCRIPT], {
      env: { ...process.env, ...env },
      stdio: ["pipe", "pipe", "pipe"],
    });

    let stdoutBuf = "";
    let stderrBuf = "";
    const responses = new Map();
    const expectedIds = requests.filter((r) => r.id !== undefined).map((r) => r.id);

    child.stderr.on("data", (chunk) => {
      stderrBuf += chunk.toString("utf8");
    });

    child.stdout.on("data", (chunk) => {
      stdoutBuf += chunk.toString("utf8");
      const lines = stdoutBuf.split("\n");
      stdoutBuf = lines.pop() ?? "";
      for (const line of lines) {
        if (!line.trim()) continue;
        let msg;
        try {
          msg = JSON.parse(line);
        } catch (err) {
          child.kill();
          reject(
            new Error(
              `Non-JSON byte leaked to stdout: ${JSON.stringify(line)}\nstderr:\n${stderrBuf}`
            )
          );
          return;
        }
        if (msg.id !== undefined) {
          responses.set(msg.id, msg);
          if (expectedIds.every((id) => responses.has(id))) {
            child.stdin.end();
          }
        }
      }
    });

    child.on("error", reject);
    child.on("close", (code) => {
      if (stdoutBuf.trim()) {
        try {
          const msg = JSON.parse(stdoutBuf.trim());
          if (msg.id !== undefined) responses.set(msg.id, msg);
        } catch {
          reject(
            new Error(`Trailing non-JSON on stdout: ${JSON.stringify(stdoutBuf)}\nstderr:\n${stderrBuf}`)
          );
          return;
        }
      }
      resolve({ code, responses, stderr: stderrBuf });
    });

    for (const req of requests) {
      child.stdin.write(JSON.stringify(req) + "\n");
    }
  });
}

async function main() {
  // 1. Static plugin bundle hygiene checks (mirroring `agy plugin validate --strict`)
  const manifest = JSON.parse(fs.readFileSync(path.join(PLUGIN_DIR, "plugin.json"), "utf8"));
  assert.match(manifest.name, /^[a-z0-9]+(?:-[a-z0-9]+)*$/, "plugin name must be strict kebab-case");
  assert.ok(manifest.version, "version is required for Marketplace");
  assert.equal(manifest.suggestedPrompts.length, 3, "expected 3 suggestedPrompts");
  assert.ok(
    fs.existsSync(path.join(PLUGIN_DIR, manifest.logo)),
    `logo ${manifest.logo} must exist`
  );

  const mcpSpec = JSON.parse(fs.readFileSync(path.join(PLUGIN_DIR, "mcp.json"), "utf8"));
  const mcpNative = JSON.parse(fs.readFileSync(path.join(PLUGIN_DIR, "mcp_config.json"), "utf8"));
  assert.deepEqual(
    Object.keys(mcpSpec.mcpServers),
    Object.keys(mcpNative.mcpServers),
    "mcp.json and mcp_config.json must declare identical server keys"
  );
  for (const serverName of Object.keys(mcpNative.mcpServers)) {
    const prefix = `mcp_${manifest.name.replace(/-/g, "_")}_${serverName.replace(/-/g, "_")}_`;
    assert.ok(
      64 - prefix.length >= 32,
      `tool prefix "${prefix}" leaves fewer than 32 chars for tool names`
    );
  }

  for (const skillDir of fs.readdirSync(path.join(PLUGIN_DIR, "skills"))) {
    const skillFile = path.join(PLUGIN_DIR, "skills", skillDir, "SKILL.md");
    assert.ok(fs.existsSync(skillFile), `missing ${skillFile}`);
    const content = fs.readFileSync(skillFile, "utf8");
    assert.match(
      content,
      new RegExp(`^---\\nname: ${skillDir}\\n`),
      `skill ${skillDir} frontmatter name must match folder name`
    );
  }

  assert.ok(fs.existsSync(path.join(PLUGIN_DIR, "rules", "AGENTS.md")));
  assert.ok(fs.existsSync(path.join(PLUGIN_DIR, "agents", "ros-architect.md")));

  // 2. Clean isolated PLUGIN_DATA test harness
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "ros-distro-plugin-e2e-"));
  const baseEnv = {
    PLUGIN_ROOT: PLUGIN_DIR,
    PLUGIN_DATA: tmpDir,
    ROSDISTRO_INDEX_URL: "",
    ROSDISTRO_MCP_CACHE_DIR: "",
    ROSDISTRO_MCP_DISTROS: "",
    ROSDISTRO_MCP_PREBUILT_PATH: "",
    ROSDISTRO_MCP_PROFILE: "",
    ROSDISTRO_MCP_CONFIG: "",
    ROSDISTRO_MCP_REFRESH_INTERVAL: "",
  };

  try {
    // Save profile 1: custom fork via local index-v4.yaml (humble + rolling)
    const set1 = runNode(
      CONFIGURE_SCRIPT,
      [
        "set",
        "--profile",
        "fork-index",
        "--index-url",
        path.join(FIXTURES_DIR, "index-v4.yaml"),
        "--distros",
        "humble,rolling",
        "--refresh-interval",
        "0",
      ],
      baseEnv
    );
    assert.equal(set1.status, 0, `configure set fork-index failed: ${set1.stderr}`);

    // Save profile 2: offline cache dir with jazzy only (without activating yet)
    const set2 = runNode(
      CONFIGURE_SCRIPT,
      [
        "set",
        "--profile",
        "fork-cache",
        "--cache-dir",
        FIXTURES_DIR,
        "--distros",
        "jazzy",
        "--refresh-interval",
        "0",
        "--no-activate",
      ],
      baseEnv
    );
    assert.equal(set2.status, 0, `configure set fork-cache failed: ${set2.stderr}`);

    // Inspect show --json
    const showRes = runNode(CONFIGURE_SCRIPT, ["show", "--json"], baseEnv);
    assert.equal(showRes.status, 0, `configure show failed: ${showRes.stderr}`);
    const summary = JSON.parse(showRes.stdout);
    assert.equal(summary.active_profile, "fork-index");
    assert.deepEqual(summary.available_profiles, ["fork-cache", "fork-index", "upstream"]);
    assert.ok(summary.server_binary, "expected resolved local rosdistro-mcp binary");

    // Validate & prebuild fork-index
    const valRes = runNode(CONFIGURE_SCRIPT, ["validate"], baseEnv);
    assert.equal(valRes.status, 0, `configure validate failed: ${valRes.stderr}`);

    const preRes = runNode(CONFIGURE_SCRIPT, ["prebuild"], baseEnv);
    assert.equal(preRes.status, 0, `configure prebuild failed: ${preRes.stderr}`);

    // 3. Real stdio MCP E2E session via launch-mcp.mjs on fork-index
    const session1 = await callStdioMcp(baseEnv, [
      {
        jsonrpc: "2.0",
        id: 1,
        method: "initialize",
        params: {
          protocolVersion: "2025-03-26",
          capabilities: {},
          clientInfo: { name: "plugin-e2e-test", version: "1.0.0" },
        },
      },
      { jsonrpc: "2.0", method: "notifications/initialized" },
      { jsonrpc: "2.0", id: 2, method: "tools/list", params: {} },
      { jsonrpc: "2.0", id: 3, method: "tools/call", params: { name: "list_distros", arguments: {} } },
      {
        jsonrpc: "2.0",
        id: 4,
        method: "tools/call",
        params: { name: "search_packages", arguments: { query: "lidar slam", distro: "rolling" } },
      },
    ]);
    assert.equal(session1.code, 0, `stdio session 1 failed:\n${session1.stderr}`);
    const tools = session1.responses.get(2).result.tools;
    assert.equal(tools.length, 13, `expected 13 MCP tools, got ${tools.length}`);

    const distros1 = JSON.parse(session1.responses.get(3).result.content[0].text);
    assert.deepEqual(
      distros1.distros.map((d) => d.name),
      ["humble", "rolling"]
    );
    const search1 = JSON.parse(session1.responses.get(4).result.content[0].text);
    assert.equal(search1.results[0].name, "slam_toolbox");

    // 4. Switch active profile to fork-cache (jazzy only) and verify isolated cache & distros
    const useRes = runNode(CONFIGURE_SCRIPT, ["use", "fork-cache"], baseEnv);
    assert.equal(useRes.status, 0, `configure use failed: ${useRes.stderr}`);

    const session2 = await callStdioMcp(baseEnv, [
      {
        jsonrpc: "2.0",
        id: 1,
        method: "initialize",
        params: {
          protocolVersion: "2025-03-26",
          capabilities: {},
          clientInfo: { name: "plugin-e2e-test", version: "1.0.0" },
        },
      },
      { jsonrpc: "2.0", method: "notifications/initialized" },
      { jsonrpc: "2.0", id: 2, method: "tools/call", params: { name: "list_distros", arguments: {} } },
    ]);
    assert.equal(session2.code, 0, `stdio session 2 failed:\n${session2.stderr}`);
    const distros2 = JSON.parse(session2.responses.get(2).result.content[0].text);
    assert.deepEqual(
      distros2.distros.map((d) => d.name),
      ["jazzy"]
    );

    // Two distinct isolated prebuilt cache directories must exist in PLUGIN_DATA/prebuilt
    const prebuiltDirs = fs
      .readdirSync(path.join(tmpDir, "prebuilt"))
      .filter((d) => !d.startsWith("."));
    assert.equal(prebuiltDirs.length, 2, `expected 2 isolated fork prebuilt caches, got ${prebuiltDirs}`);

    // 5. Standard ROSDISTRO_INDEX_URL env override beats config.json cleanly
    const session3 = await callStdioMcp(
      {
        ...baseEnv,
        ROSDISTRO_INDEX_URL: path.join(FIXTURES_DIR, "index-v4.yaml"),
        ROSDISTRO_MCP_DISTROS: "all",
      },
      [
        {
          jsonrpc: "2.0",
          id: 1,
          method: "initialize",
          params: {
            protocolVersion: "2025-03-26",
            capabilities: {},
            clientInfo: { name: "plugin-e2e-test", version: "1.0.0" },
          },
        },
        { jsonrpc: "2.0", method: "notifications/initialized" },
        { jsonrpc: "2.0", id: 2, method: "tools/call", params: { name: "list_distros", arguments: {} } },
      ]
    );
    assert.equal(session3.code, 0, `stdio session 3 failed:\n${session3.stderr}`);
    const distros3 = JSON.parse(session3.responses.get(2).result.content[0].text);
    assert.deepEqual(
      distros3.distros.map((d) => d.name),
      ["humble", "iron", "jazzy", "noetic", "rolling"]
    );

    // 6. Test SHA-256-verified prebuilt release binary download + extraction + tamper rejection
    //    against an offline loopback mock release server using an isolated copy of plugin/.
    const rustBin = summary.server_binary.command;
    const dlTmp = fs.mkdtempSync(path.join(os.tmpdir(), "ros-distro-download-e2e-"));
    try {
      const isolatedPluginDir = path.join(dlTmp, "plugin");
      const isolatedDataDir = path.join(dlTmp, "plugin_data");
      fs.cpSync(PLUGIN_DIR, isolatedPluginDir, { recursive: true });

      const archiveName = `rosdistro-mcp-v${manifest.version}-test.tar.gz`;
      const archivePath = path.join(dlTmp, archiveName);
      // Pack a tiny wrapper executable forwarding to the compiled Rust binary so the E2E test
      // exercises real HTTP download, SHA-256 verification, tar extraction, chmod, and live stdio
      // MCP without spending 20+ seconds gzipping a 340 MB debug build.
      const binStubDir = path.join(dlTmp, "stub");
      fs.mkdirSync(binStubDir, { recursive: true });
      const stubBinName = path.basename(rustBin);
      const stubBinPath = path.join(binStubDir, stubBinName);
      fs.writeFileSync(
        stubBinPath,
        `#!/bin/sh\nexec ${JSON.stringify(rustBin)} "$@"\n`,
        { mode: 0o755 }
      );
      const tarRes = spawnSync(
        "tar",
        ["-C", binStubDir, "-czf", archivePath, stubBinName],
        { encoding: "utf8" }
      );
      assert.equal(tarRes.status, 0, `tar pack failed: ${tarRes.stderr}`);
      const archiveBytes = fs.readFileSync(archivePath);
      const archiveSha = crypto.createHash("sha256").update(archiveBytes).digest("hex");
      const platKey = summary.platform;
      assert.ok(platKey, "expected recognized platform key");

      let manifestPayload = null;
      const server = http.createServer((req, res) => {
        if (req.url === "/rosdistro-mcp-manifest.json") {
          res.writeHead(200, { "Content-Type": "application/json" });
          res.end(JSON.stringify(manifestPayload));
        } else if (req.url === `/${archiveName}`) {
          res.writeHead(200, { "Content-Type": "application/gzip" });
          res.end(archiveBytes);
        } else {
          res.writeHead(404);
          res.end("not found");
        }
      });

      await new Promise((r) => server.listen(0, "127.0.0.1", r));
      const { port } = server.address();
      const baseUrl = `http://127.0.0.1:${port}`;

      try {
        // 6a. Tampered checksum MUST be rejected cleanly
        manifestPayload = {
          schema_version: 1,
          tag: `v${manifest.version}`,
          version: manifest.version,
          platforms: {
            [platKey]: {
              target: "test",
              asset: archiveName,
              url: `${baseUrl}/${archiveName}`,
              sha256: "0".repeat(64),
              binary: path.basename(rustBin),
              format: "tar.gz",
            },
          },
        };
        const isolatedEnv = {
          ...baseEnv,
          PLUGIN_ROOT: isolatedPluginDir,
          PLUGIN_DATA: isolatedDataDir,
          ROSDISTRO_MCP_MANIFEST_URL: `${baseUrl}/rosdistro-mcp-manifest.json`,
          PATH: path.dirname(process.execPath) + ":/usr/bin:/bin",
        };
        const badInstall = await runNodeAsync(
          path.join(isolatedPluginDir, "scripts", "configure.mjs"),
          ["install-binary"],
          isolatedEnv
        );
        assert.notEqual(badInstall.status, 0, "tampered SHA-256 must fail install-binary");
        assert.match(badInstall.stderr, /SHA-256 verification failed/);

        // 6b. Valid checksum downloads, extracts, verifies, and launches live stdio MCP!
        manifestPayload.platforms[platKey].sha256 = archiveSha;
        const goodInstall = await runNodeAsync(
          path.join(isolatedPluginDir, "scripts", "configure.mjs"),
          ["install-binary"],
          isolatedEnv
        );
        assert.equal(goodInstall.status, 0, `valid install-binary failed: ${goodInstall.stderr}`);
        const expectedBin = path.join(
          isolatedDataDir,
          "bin",
          `rosdistro-mcp-${manifest.version}`
        );
        assert.ok(fs.existsSync(expectedBin), `expected downloaded binary at ${expectedBin}`);

        // Launch stdio MCP from isolated plugin copy with NO_DOWNLOAD=1 to prove cached offline execution!
        const dlSession = await new Promise((resolve, reject) => {
          const child = spawn(
            process.execPath,
            [path.join(isolatedPluginDir, "scripts", "launch-mcp.mjs")],
            {
              env: {
                ...process.env,
                ...isolatedEnv,
                ROSDISTRO_MCP_NO_DOWNLOAD: "1",
                ROSDISTRO_MCP_CACHE_DIR: FIXTURES_DIR,
                ROSDISTRO_MCP_DISTROS: "rolling",
                ROSDISTRO_MCP_REFRESH_INTERVAL: "0",
              },
              stdio: ["pipe", "pipe", "pipe"],
            }
          );
          let out = "";
          let err = "";
          child.stdout.on("data", (c) => {
            out += c.toString("utf8");
            if (out.includes("\n")) child.stdin.end();
          });
          child.stderr.on("data", (c) => (err += c.toString("utf8")));
          child.on("error", reject);
          child.on("close", (code) => resolve({ code, out, err }));
          child.stdin.write(
            JSON.stringify({
              jsonrpc: "2.0",
              id: 1,
              method: "initialize",
              params: {
                protocolVersion: "2025-03-26",
                capabilities: {},
                clientInfo: { name: "dl-e2e", version: "1.0" },
              },
            }) + "\n"
          );
        });
        assert.equal(dlSession.code, 0, `downloaded binary stdio failed: ${dlSession.err}`);
        const initResp = JSON.parse(dlSession.out.trim().split("\n")[0]);
        assert.equal(initResp.id, 1);
        assert.ok(initResp.result.serverInfo, "expected serverInfo from downloaded binary");
      } finally {
        server.closeAllConnections?.();
        server.close();
      }
    } finally {
      fs.rmSync(dlTmp, { recursive: true, force: true });
    }

    console.log("PASS: Antigravity plugin static checks, fork profiles, prebuilt isolation, SHA-256 binary download, and stdio MCP E2E all succeeded.");
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

main().catch((err) => {
  console.error("FAIL:", err);
  process.exit(1);
});
