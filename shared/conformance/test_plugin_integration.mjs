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
 * End-to-end integration test for both the `plugin/` (Antigravity) and `claude-plugin/`
 * (Claude Code + `.claude-plugin/marketplace.json`) bundles:
 *  - Verifies manifests, version alignment, MCP schemas, tool name length budgets, skills,
 *    rules/hooks, agents, logo/license, and shared script byte-for-byte parity.
 *  - Exercises `configure.mjs` (set, validate, prebuild, use, show --json, --data-dir, reset)
 *    and `session-start.mjs` hook output.
 *  - Exercises `launch-mcp.mjs` over real MCP stdio JSON-RPC against the Rust binary for both
 *    Antigravity (`PLUGIN_ROOT` / `PLUGIN_DATA`) and Claude Code (`CLAUDE_PLUGIN_ROOT` /
 *    `CLAUDE_PLUGIN_DATA`), verifying profile switching, isolated prebuilt caching,
 *    `ROSDISTRO_INDEX_URL` overrides, and SHA-256-verified release binary downloads.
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
const CLAUDE_PLUGIN_DIR = path.join(REPO_ROOT, "claude-plugin");
const MARKETPLACE_PATH = path.join(REPO_ROOT, ".claude-plugin", "marketplace.json");
const FIXTURES_DIR = path.join(REPO_ROOT, "shared", "fixtures");
const CONFIGURE_SCRIPT = path.join(PLUGIN_DIR, "scripts", "configure.mjs");
const LAUNCH_SCRIPT = path.join(PLUGIN_DIR, "scripts", "launch-mcp.mjs");
const CLAUDE_CONFIGURE_SCRIPT = path.join(CLAUDE_PLUGIN_DIR, "scripts", "configure.mjs");
const CLAUDE_LAUNCH_SCRIPT = path.join(CLAUDE_PLUGIN_DIR, "scripts", "launch-mcp.mjs");
const CLAUDE_SESSION_START_SCRIPT = path.join(CLAUDE_PLUGIN_DIR, "scripts", "session-start.mjs");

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

async function callStdioMcp(env, requests, launchScript = LAUNCH_SCRIPT) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [launchScript], {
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
  const pluginDefaultIndexUrl = mcpSpec.mcpServers.ros.env?.ROSDISTRO_MCP_DEFAULT_INDEX_URL;
  assert.equal(
    mcpNative.mcpServers.ros.env?.ROSDISTRO_MCP_DEFAULT_INDEX_URL,
    pluginDefaultIndexUrl,
    "mcp.json and mcp_config.json must declare identical ROSDISTRO_MCP_DEFAULT_INDEX_URL"
  );
  if (pluginDefaultIndexUrl !== undefined) {
    assert.match(
      pluginDefaultIndexUrl,
      /^https:\/\/.+index-v4\.yaml$/,
      "ROSDISTRO_MCP_DEFAULT_INDEX_URL must be an https:// URL to index-v4.yaml"
    );
  }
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

  // 1b. Static Claude Code plugin & marketplace hygiene checks (mirroring `claude plugin validate --strict`)
  const cargoToml = fs.readFileSync(path.join(REPO_ROOT, "rust", "Cargo.toml"), "utf8");
  const cargoVersionMatch = cargoToml.match(/^version\s*=\s*"([^"]+)"/m);
  assert.ok(cargoVersionMatch, "expected [package].version in rust/Cargo.toml");
  const cargoVersion = cargoVersionMatch[1];
  assert.equal(manifest.version, cargoVersion, "plugin/plugin.json version must match rust/Cargo.toml");

  assert.ok(fs.existsSync(MARKETPLACE_PATH), "missing .claude-plugin/marketplace.json");
  const marketplace = JSON.parse(fs.readFileSync(MARKETPLACE_PATH, "utf8"));
  assert.match(
    marketplace.name,
    /^[a-z0-9]+(?:-[a-z0-9]+)*$/,
    "marketplace name must be strict kebab-case"
  );
  assert.doesNotMatch(
    marketplace.name,
    /(claude|anthropic|official)/i,
    "marketplace name must not use reserved Claude/Anthropic words"
  );
  assert.equal(
    marketplace.$schema,
    undefined,
    "omit $schema in marketplace.json to avoid reserved-word validator false positives"
  );
  assert.ok(marketplace.owner?.name, "marketplace.owner.name is required");
  assert.ok(marketplace.metadata?.description, "marketplace.metadata.description is required");
  assert.equal(
    marketplace.metadata?.version,
    cargoVersion,
    "marketplace.metadata.version must match rust/Cargo.toml"
  );
  assert.ok(Array.isArray(marketplace.plugins) && marketplace.plugins.length >= 1);
  const marketplaceEntry = marketplace.plugins.find((p) => p.name === manifest.name);
  assert.ok(marketplaceEntry, `marketplace must list plugin '${manifest.name}'`);
  assert.equal(marketplaceEntry.source, "./claude-plugin");
  assert.equal(
    marketplaceEntry.version,
    cargoVersion,
    "marketplace plugin entry version must match rust/Cargo.toml"
  );
  assert.ok(
    !marketplaceEntry.source.includes(".."),
    "marketplace relative plugin source must not escape repo root"
  );

  const claudeManifestPath = path.join(CLAUDE_PLUGIN_DIR, ".claude-plugin", "plugin.json");
  assert.ok(fs.existsSync(claudeManifestPath), `missing ${claudeManifestPath}`);
  const claudeManifest = JSON.parse(fs.readFileSync(claudeManifestPath, "utf8"));
  assert.equal(claudeManifest.name, manifest.name, "Claude plugin name must match Antigravity plugin");
  assert.equal(claudeManifest.version, cargoVersion, "Claude plugin version must match rust/Cargo.toml");
  const allowedClaudeManifestKeys = new Set([
    "name",
    "displayName",
    "version",
    "description",
    "author",
    "homepage",
    "repository",
    "license",
    "keywords",
  ]);
  for (const key of Object.keys(claudeManifest)) {
    assert.ok(
      allowedClaudeManifestKeys.has(key),
      `unexpected or auto-discovered key '${key}' in claude-plugin/.claude-plugin/plugin.json`
    );
  }
  assert.ok(fs.existsSync(path.join(CLAUDE_PLUGIN_DIR, "README.md")), "missing claude-plugin/README.md");
  assert.ok(fs.existsSync(path.join(CLAUDE_PLUGIN_DIR, "LICENSE")), "missing claude-plugin/LICENSE");

  const claudeMcp = JSON.parse(fs.readFileSync(path.join(CLAUDE_PLUGIN_DIR, ".mcp.json"), "utf8"));
  assert.deepEqual(
    Object.keys(claudeMcp.mcpServers),
    Object.keys(mcpNative.mcpServers),
    "claude-plugin/.mcp.json must declare identical server keys to Antigravity"
  );
  assert.equal(claudeMcp.mcpServers.ros.type, "stdio");
  assert.equal(claudeMcp.mcpServers.ros.command, "node");
  assert.deepEqual(claudeMcp.mcpServers.ros.args, ["${CLAUDE_PLUGIN_ROOT}/scripts/launch-mcp.mjs"]);
  assert.equal(claudeMcp.mcpServers.ros.env?.CLAUDE_PLUGIN_ROOT, "${CLAUDE_PLUGIN_ROOT}");
  assert.equal(claudeMcp.mcpServers.ros.env?.CLAUDE_PLUGIN_DATA, "${CLAUDE_PLUGIN_DATA}");
  assert.equal(
    claudeMcp.mcpServers.ros.env?.ROSDISTRO_MCP_DEFAULT_INDEX_URL,
    pluginDefaultIndexUrl,
    "claude-plugin/.mcp.json must match plugin/mcp.json ROSDISTRO_MCP_DEFAULT_INDEX_URL"
  );
  for (const serverName of Object.keys(claudeMcp.mcpServers)) {
    const claudePrefix = `mcp__plugin_${claudeManifest.name}_${serverName}__`;
    const longestTool = "search_system_dependencies";
    assert.ok(
      claudePrefix.length + longestTool.length <= 64,
      `Claude MCP tool name "${claudePrefix}${longestTool}" exceeds 64 chars`
    );
  }

  // Claude Code SessionStart hook schema & execution check
  const claudeHooksPath = path.join(CLAUDE_PLUGIN_DIR, "hooks", "hooks.json");
  assert.ok(fs.existsSync(claudeHooksPath), `missing ${claudeHooksPath}`);
  const claudeHooks = JSON.parse(fs.readFileSync(claudeHooksPath, "utf8"));
  assert.ok(
    claudeHooks.hooks && Array.isArray(claudeHooks.hooks.SessionStart),
    "hooks/hooks.json must wrap SessionStart inside top-level 'hooks' object"
  );
  const startHookCmd = claudeHooks.hooks.SessionStart[0]?.hooks?.[0]?.command || "";
  assert.match(
    startHookCmd,
    /\$\{CLAUDE_PLUGIN_ROOT\}\/scripts\/session-start\.mjs/,
    "SessionStart hook must invoke ${CLAUDE_PLUGIN_ROOT}/scripts/session-start.mjs"
  );
  const hookRun = runNode(CLAUDE_SESSION_START_SCRIPT, [], {});
  assert.equal(hookRun.status, 0, `session-start.mjs failed: ${hookRun.stderr}`);
  const hookPayload = JSON.parse(hookRun.stdout);
  assert.equal(hookPayload.hookSpecificOutput?.hookEventName, "SessionStart");
  const ctx = hookPayload.hookSpecificOutput?.additionalContext || "";
  for (const token of [
    "list_distros",
    "get_interface_details",
    "ros-discover",
    "ros-compose",
    "ros-pull-module",
    "ros-configure-fork",
    "ros-architect",
  ]) {
    assert.ok(ctx.includes(token), `SessionStart additionalContext missing '${token}'`);
  }

  // Claude Code subagent frontmatter hygiene (no Antigravity-only or security-ignored keys)
  const claudeAgentText = fs.readFileSync(
    path.join(CLAUDE_PLUGIN_DIR, "agents", "ros-architect.md"),
    "utf8"
  );
  const fmMatch = claudeAgentText.match(/^---\n([\s\S]*?)\n---\n/);
  assert.ok(fmMatch, "claude-plugin/agents/ros-architect.md missing YAML frontmatter");
  const fmKeys = fmMatch[1]
    .split("\n")
    .filter((l) => l.trim() && !l.startsWith(" "))
    .map((l) => l.split(":")[0].trim());
  const allowedAgentKeys = new Set([
    "name",
    "description",
    "model",
    "effort",
    "maxTurns",
    "autoCompactWindow",
    "tools",
    "disallowedTools",
    "skills",
    "memory",
    "background",
    "omitClaudeMd",
    "isolation",
  ]);
  for (const key of fmKeys) {
    assert.ok(
      allowedAgentKeys.has(key),
      `unsupported/ignored plugin agent frontmatter key '${key}' in claude-plugin/agents/ros-architect.md`
    );
  }

  // Skills parity between Antigravity and Claude Code
  const agySkills = fs.readdirSync(path.join(PLUGIN_DIR, "skills")).sort();
  const claudeSkills = fs.readdirSync(path.join(CLAUDE_PLUGIN_DIR, "skills")).sort();
  assert.deepEqual(claudeSkills, agySkills, "Claude Code plugin must ship the exact same 4 skills");
  for (const skillDir of claudeSkills) {
    const claudeSkillFile = path.join(CLAUDE_PLUGIN_DIR, "skills", skillDir, "SKILL.md");
    assert.ok(fs.existsSync(claudeSkillFile), `missing ${claudeSkillFile}`);
    const content = fs.readFileSync(claudeSkillFile, "utf8");
    assert.match(
      content,
      new RegExp(`^---\\nname: ${skillDir}\\n`),
      `Claude skill ${skillDir} frontmatter name must match folder name`
    );
    if (skillDir === "ros-configure-fork") {
      assert.ok(content.includes("${CLAUDE_PLUGIN_ROOT}"), "Claude configure skill must use ${CLAUDE_PLUGIN_ROOT}");
      assert.ok(content.includes("${CLAUDE_PLUGIN_DATA}"), "Claude configure skill must use ${CLAUDE_PLUGIN_DATA}");
      assert.ok(content.includes("/reload-plugins"), "Claude configure skill must mention /reload-plugins");
      assert.ok(!content.includes("Antigravity"), "Claude configure skill must not reference Antigravity");
    } else {
      const agySkillContent = fs.readFileSync(
        path.join(PLUGIN_DIR, "skills", skillDir, "SKILL.md"),
        "utf8"
      );
      assert.equal(
        content,
        agySkillContent,
        `skill ${skillDir}/SKILL.md drifted between plugin/ and claude-plugin/`
      );
    }
  }

  // Shared script byte-for-byte parity & Apache-2.0 header check
  for (const scriptName of ["config-lib.mjs", "configure.mjs", "download-bin.mjs", "launch-mcp.mjs"]) {
    const agyBytes = fs.readFileSync(path.join(PLUGIN_DIR, "scripts", scriptName), "utf8");
    const claudeBytes = fs.readFileSync(path.join(CLAUDE_PLUGIN_DIR, "scripts", scriptName), "utf8");
    assert.equal(
      claudeBytes,
      agyBytes,
      `scripts/${scriptName} drifted between plugin/ and claude-plugin/`
    );
    assert.ok(
      agyBytes.includes("Apache License, Version 2.0"),
      `scripts/${scriptName} missing Apache-2.0 header`
    );
  }
  assert.ok(
    fs.readFileSync(CLAUDE_SESSION_START_SCRIPT, "utf8").includes("Apache License, Version 2.0"),
    "session-start.mjs missing Apache-2.0 header"
  );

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
    // 2a. Verify plugin-level default index URL resolution, future removal fallback, and live stdio boot
    const defaultShow = runNode(CONFIGURE_SCRIPT, ["show", "--json"], baseEnv);
    assert.equal(defaultShow.status, 0, `default configure show failed: ${defaultShow.stderr}`);
    const defaultSummary = JSON.parse(defaultShow.stdout);
    if (pluginDefaultIndexUrl) {
      assert.equal(defaultSummary.effective_source.origin, "plugin-default");
      assert.equal(defaultSummary.effective_source.index_url, pluginDefaultIndexUrl);
    }

    // Explicitly clearing ROSDISTRO_MCP_DEFAULT_INDEX_URL simulates removing it from mcp.json later
    const upstreamFallbackShow = runNode(CONFIGURE_SCRIPT, ["show", "--json"], {
      ...baseEnv,
      ROSDISTRO_MCP_DEFAULT_INDEX_URL: "",
    });
    assert.equal(
      upstreamFallbackShow.status,
      0,
      `upstream fallback show failed: ${upstreamFallbackShow.stderr}`
    );
    const upstreamFallbackSummary = JSON.parse(upstreamFallbackShow.stdout);
    assert.equal(upstreamFallbackSummary.effective_source.origin, "default");
    assert.equal(
      upstreamFallbackSummary.effective_source.index_url,
      "https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml"
    );

    // Live stdio MCP startup using ROSDISTRO_MCP_DEFAULT_INDEX_URL with zero config.json / user env
    const defaultDataDir = fs.mkdtempSync(path.join(os.tmpdir(), "ros-distro-default-url-e2e-"));
    try {
      const defaultSession = await callStdioMcp(
        {
          ...baseEnv,
          PLUGIN_DATA: defaultDataDir,
          ROSDISTRO_MCP_DEFAULT_INDEX_URL: path.join(FIXTURES_DIR, "index-v4.yaml"),
          ROSDISTRO_MCP_DISTROS: "humble,rolling",
          ROSDISTRO_MCP_REFRESH_INTERVAL: "0",
        },
        [
          {
            jsonrpc: "2.0",
            id: 1,
            method: "initialize",
            params: {
              protocolVersion: "2025-03-26",
              capabilities: {},
              clientInfo: { name: "plugin-default-url-e2e", version: "1.0.0" },
            },
          },
          { jsonrpc: "2.0", method: "notifications/initialized" },
          { jsonrpc: "2.0", id: 2, method: "tools/call", params: { name: "list_distros", arguments: {} } },
        ]
      );
      assert.equal(
        defaultSession.code,
        0,
        `plugin-default stdio session failed:\n${defaultSession.stderr}`
      );
      const defaultDistros = JSON.parse(defaultSession.responses.get(2).result.content[0].text);
      assert.deepEqual(
        defaultDistros.distros.map((d) => d.name),
        ["humble", "rolling"]
      );
    } finally {
      fs.rmSync(defaultDataDir, { recursive: true, force: true });
    }

    // 2b. Verify symlinked PLUGIN_ROOT still discovers ../rust/target/release/rosdistro-mcp via realpath
    const symTmp = fs.mkdtempSync(path.join(os.tmpdir(), "ros-distro-symlink-e2e-"));
    try {
      const fakeRepo = path.join(symTmp, "repo");
      const fakePlugin = path.join(fakeRepo, "plugin");
      const fakeReleaseDir = path.join(fakeRepo, "rust", "target", "release");
      const fakeBin = path.join(
        fakeReleaseDir,
        process.platform === "win32" ? "rosdistro-mcp.exe" : "rosdistro-mcp"
      );
      fs.cpSync(PLUGIN_DIR, fakePlugin, { recursive: true });
      fs.mkdirSync(fakeReleaseDir, { recursive: true });
      fs.writeFileSync(fakeBin, "#!/bin/sh\nexit 0\n", { mode: 0o755 });

      const symlinkPlugin = path.join(symTmp, "installed-ros-distro");
      fs.symlinkSync(fakePlugin, symlinkPlugin, "dir");

      const symShow = runNode(
        path.join(symlinkPlugin, "scripts", "configure.mjs"),
        ["show", "--json"],
        {
          ...baseEnv,
          PLUGIN_ROOT: symlinkPlugin,
          PLUGIN_DATA: path.join(symTmp, "data"),
          ROSDISTRO_MCP_BIN: "",
          PATH: path.dirname(process.execPath) + ":/usr/bin:/bin",
        }
      );
      assert.equal(symShow.status, 0, `symlink configure show failed: ${symShow.stderr}`);
      const symSummary = JSON.parse(symShow.stdout);
      assert.equal(symSummary.server_binary?.source, "workspace-rust-release");
      assert.equal(
        fs.realpathSync(symSummary.server_binary.command),
        fs.realpathSync(fakeBin)
      );
    } finally {
      fs.rmSync(symTmp, { recursive: true, force: true });
    }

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
    //    (also confirms config.json profile overrides ROSDISTRO_MCP_DEFAULT_INDEX_URL)
    const useRes = runNode(CONFIGURE_SCRIPT, ["use", "fork-cache"], baseEnv);
    assert.equal(useRes.status, 0, `configure use failed: ${useRes.stderr}`);

    const session2 = await callStdioMcp(
      {
        ...baseEnv,
        ROSDISTRO_MCP_DEFAULT_INDEX_URL: path.join(FIXTURES_DIR, "index-v4.yaml"),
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
          ROSDISTRO_MCP_BIN: "",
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

    // 7. Real Claude Code plugin E2E test using CLAUDE_PLUGIN_ROOT & CLAUDE_PLUGIN_DATA
    const claudeTmp = fs.mkdtempSync(path.join(os.tmpdir(), "ros-distro-claude-e2e-"));
    const claudeEnv = {
      PLUGIN_ROOT: "",
      PLUGIN_DATA: "",
      CLAUDE_PLUGIN_ROOT: CLAUDE_PLUGIN_DIR,
      CLAUDE_PLUGIN_DATA: claudeTmp,
      ROSDISTRO_INDEX_URL: "",
      ROSDISTRO_MCP_CACHE_DIR: "",
      ROSDISTRO_MCP_DISTROS: "",
      ROSDISTRO_MCP_PREBUILT_PATH: "",
      ROSDISTRO_MCP_PROFILE: "",
      ROSDISTRO_MCP_CONFIG: "",
      ROSDISTRO_MCP_REFRESH_INTERVAL: "",
    };
    try {
      // Cross-host isolation: CLAUDE_PLUGIN_DATA wins over a stray PLUGIN_DATA for claude-plugin
      const isoShow = runNode(
        CLAUDE_CONFIGURE_SCRIPT,
        ["show", "--json"],
        { ...claudeEnv, PLUGIN_DATA: "/tmp/should-not-be-used-by-claude-plugin" }
      );
      assert.equal(isoShow.status, 0, `claude configure show failed: ${isoShow.stderr}`);
      const isoSummary = JSON.parse(isoShow.stdout);
      assert.equal(isoSummary.plugin_root, CLAUDE_PLUGIN_DIR);
      assert.equal(isoSummary.plugin_version, claudeManifest.version);
      assert.equal(isoSummary.data_dir, claudeTmp);

      // Unexpanded --data-dir "${CLAUDE_PLUGIN_DATA}" safely falls back to env CLAUDE_PLUGIN_DATA
      const unexpandedSet = runNode(
        CLAUDE_CONFIGURE_SCRIPT,
        [
          "set",
          "--data-dir",
          "${CLAUDE_PLUGIN_DATA}",
          "--profile",
          "claude-fork",
          "--index-url",
          path.join(FIXTURES_DIR, "index-v4.yaml"),
          "--distros",
          "jazzy,rolling",
          "--refresh-interval",
          "0",
        ],
        claudeEnv
      );
      assert.equal(unexpandedSet.status, 0, `claude configure set failed: ${unexpandedSet.stderr}`);
      assert.ok(
        fs.existsSync(path.join(claudeTmp, "config.json")),
        "expected config.json written to CLAUDE_PLUGIN_DATA"
      );

      const claudeVal = runNode(
        CLAUDE_CONFIGURE_SCRIPT,
        ["validate", "--data-dir", claudeTmp],
        claudeEnv
      );
      assert.equal(claudeVal.status, 0, `claude configure validate failed: ${claudeVal.stderr}`);

      const claudeSession = await callStdioMcp(
        claudeEnv,
        [
          {
            jsonrpc: "2.0",
            id: 1,
            method: "initialize",
            params: {
              protocolVersion: "2025-03-26",
              capabilities: {},
              clientInfo: { name: "claude-code-e2e-test", version: "1.0.0" },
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
        ],
        CLAUDE_LAUNCH_SCRIPT
      );
      assert.equal(claudeSession.code, 0, `claude stdio session failed:\n${claudeSession.stderr}`);
      assert.equal(claudeSession.responses.get(2).result.tools.length, 13);
      const claudeDistros = JSON.parse(claudeSession.responses.get(3).result.content[0].text);
      assert.deepEqual(
        claudeDistros.distros.map((d) => d.name),
        ["jazzy", "rolling"]
      );
      const claudeSearch = JSON.parse(claudeSession.responses.get(4).result.content[0].text);
      assert.equal(claudeSearch.results[0].name, "slam_toolbox");

      const claudePrebuiltDirs = fs
        .readdirSync(path.join(claudeTmp, "prebuilt"))
        .filter((d) => !d.startsWith("."));
      assert.equal(
        claudePrebuiltDirs.length,
        1,
        `expected 1 prebuilt cache inside CLAUDE_PLUGIN_DATA, got ${claudePrebuiltDirs}`
      );
    } finally {
      fs.rmSync(claudeTmp, { recursive: true, force: true });
    }

    console.log("PASS: Antigravity & Claude Code plugin static checks, SessionStart hook, fork profiles, prebuilt isolation, SHA-256 binary download, and stdio MCP E2E all succeeded.");
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

main().catch((err) => {
  console.error("FAIL:", err);
  process.exit(1);
});
