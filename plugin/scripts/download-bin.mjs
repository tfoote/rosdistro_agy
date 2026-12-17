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
 * Zero-dependency SHA-256-verified GitHub Release binary downloader for `rosdistro-mcp`.
 *
 * Fetches prebuilt cross-platform Rust binaries from `tfoote/rosdistro_agy` (or a custom
 * manifest/mirror), verifies SHA-256 strictly before extracting, and caches the executable
 * inside `${PLUGIN_DATA}/bin/` (or `${CLAUDE_PLUGIN_DATA}/bin/`) as `rosdistro-mcp-<version>(.exe)`.
 *
 * All diagnostics go strictly to `stderr` so MCP `stdio` JSON-RPC framing on `stdout` is untouched.
 */

import { spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import {
  DEFAULT_RELEASE_REPO,
  PLUGIN_ROOT,
  PLUGIN_VERSION,
  getPlatformKey,
  isExecutableFile,
  sanitizeOptional,
} from "./config-lib.mjs";

function logStderr(msg) {
  process.stderr.write(`[ros-distro-plugin] ${msg}\n`);
}

function isAutoDownloadDisabled(configData, env = process.env) {
  const envFlag = sanitizeOptional(env.ROSDISTRO_MCP_NO_DOWNLOAD);
  if (envFlag && ["1", "true", "yes", "on"].includes(envFlag.toLowerCase())) {
    return true;
  }
  if (configData && configData.auto_download === false) {
    return true;
  }
  return false;
}

function validateDownloadUrl(urlStr, allowLocalHttp) {
  let parsed;
  try {
    parsed = new URL(urlStr);
  } catch {
    throw new Error(`Invalid binary download URL: ${urlStr}`);
  }
  if (parsed.protocol === "https:") return;
  if (
    allowLocalHttp &&
    parsed.protocol === "http:" &&
    (parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost")
  ) {
    return;
  }
  throw new Error(`Refusing insecure non-HTTPS binary download URL: ${urlStr}`);
}

async function fetchBuffer(urlStr, { allowLocalHttp = false, timeoutMs = 60000 } = {}) {
  validateDownloadUrl(urlStr, allowLocalHttp);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(urlStr, {
      redirect: "follow",
      signal: controller.signal,
      headers: { "User-Agent": `ros-distro-plugin/${PLUGIN_VERSION}` },
    });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status} ${res.statusText} fetching ${urlStr}`);
    }
    const buf = Buffer.from(await res.arrayBuffer());
    return buf;
  } finally {
    clearTimeout(timer);
  }
}

async function loadReleaseManifest({ configData, env = process.env }) {
  // 1. Explicit manifest URL override (e.g., private mirror or local test server)
  const explicitManifestUrl =
    sanitizeOptional(env.ROSDISTRO_MCP_MANIFEST_URL) ||
    sanitizeOptional(configData?.release_manifest_url);
  if (explicitManifestUrl) {
    const raw = await fetchBuffer(explicitManifestUrl, {
      allowLocalHttp: true,
      timeoutMs: 30000,
    });
    return {
      manifest: JSON.parse(raw.toString("utf8")),
      source: explicitManifestUrl,
      allowLocalHttp: true,
    };
  }

  // 2. Embedded pinned release manifest shipped inside release plugin zip
  const embeddedPath = path.join(PLUGIN_ROOT, "release-manifest.json");
  if (fs.existsSync(embeddedPath)) {
    const parsed = JSON.parse(fs.readFileSync(embeddedPath, "utf8"));
    return {
      manifest: parsed,
      source: embeddedPath,
      allowLocalHttp: false,
    };
  }

  // 3. GitHub Releases manifest for pinned plugin version, falling back to latest release
  const repo =
    sanitizeOptional(env.ROSDISTRO_MCP_RELEASE_REPO) ||
    sanitizeOptional(configData?.release_repo) ||
    DEFAULT_RELEASE_REPO;

  const candidateUrls = [
    `https://github.com/${repo}/releases/download/v${PLUGIN_VERSION}/rosdistro-mcp-manifest.json`,
    `https://github.com/${repo}/releases/latest/download/rosdistro-mcp-manifest.json`,
  ];

  let lastErr = null;
  for (const url of candidateUrls) {
    try {
      const raw = await fetchBuffer(url, { allowLocalHttp: false, timeoutMs: 30000 });
      return {
        manifest: JSON.parse(raw.toString("utf8")),
        source: url,
        allowLocalHttp: false,
      };
    } catch (err) {
      lastErr = err;
    }
  }
  throw new Error(
    `Failed to load release manifest from ${repo}: ${lastErr ? lastErr.message : "unknown error"}`
  );
}

function extractArchive(archivePath, format, stagingDir) {
  if (format === "tar.gz") {
    const res = spawnSync("tar", ["-xzf", archivePath, "-C", stagingDir], {
      encoding: "utf8",
    });
    if (res.error) throw res.error;
    if (res.status !== 0) {
      throw new Error(`tar extraction failed (exit ${res.status}): ${res.stderr}`);
    }
    return;
  }

  if (format === "zip") {
    if (process.platform === "win32") {
      const ps = spawnSync(
        "powershell.exe",
        [
          "-NoProfile",
          "-NonInteractive",
          "-Command",
          `Expand-Archive -LiteralPath '${archivePath.replace(/'/g, "''")}' -DestinationPath '${stagingDir.replace(/'/g, "''")}' -Force`,
        ],
        { encoding: "utf8" }
      );
      if (ps.error) throw ps.error;
      if (ps.status !== 0) {
        throw new Error(`Expand-Archive failed (exit ${ps.status}): ${ps.stderr}`);
      }
      return;
    }
    // Unix fallback for .zip archives (e.g. cross-platform tests)
    const unzip = spawnSync("unzip", ["-oq", archivePath, "-d", stagingDir], {
      encoding: "utf8",
    });
    if (!unzip.error && unzip.status === 0) return;

    const py = spawnSync(
      "python3",
      ["-m", "zipfile", "-e", archivePath, stagingDir],
      { encoding: "utf8" }
    );
    if (!py.error && py.status === 0) return;

    throw new Error(
      `Failed to extract zip archive ${archivePath} (install unzip or python3)`
    );
  }

  throw new Error(`Unsupported release archive format: ${format}`);
}

/**
 * Download, SHA-256 verify, extract, and cache the platform `rosdistro-mcp` binary inside
 * `${dataDir}/bin/rosdistro-mcp-<version>(.exe)`.
 */
export async function ensureReleaseBinary({
  dataDir,
  configData,
  env = process.env,
  force = false,
}) {
  if (!force && isAutoDownloadDisabled(configData, env)) {
    return null;
  }

  const platKey = getPlatformKey();
  if (!platKey) {
    throw new Error(
      `Unsupported OS/arch for prebuilt binaries: ${process.platform}/${process.arch}`
    );
  }

  const { manifest, source, allowLocalHttp } = await loadReleaseManifest({
    configData,
    env,
  });
  const entry = manifest?.platforms?.[platKey];
  if (!entry || !entry.url || !entry.sha256 || !entry.binary || !entry.format) {
    throw new Error(
      `Release manifest (${source}) does not contain a valid entry for platform '${platKey}'`
    );
  }
  if (!/^[a-f0-9]{64}$/i.test(entry.sha256)) {
    throw new Error(
      `Release manifest (${source}) has invalid SHA-256 for '${platKey}': ${entry.sha256}`
    );
  }

  const version = sanitizeOptional(manifest.version) || PLUGIN_VERSION;
  const exe = process.platform === "win32" ? ".exe" : "";
  const binDir = path.join(dataDir, "bin");
  const targetBin = path.join(binDir, `rosdistro-mcp-${version}${exe}`);

  if (!force && isExecutableFile(targetBin)) {
    return { command: targetBin, prefixArgs: [], source: `plugin-data-release-${version}` };
  }

  fs.mkdirSync(binDir, { recursive: true });
  const stagingDir = fs.mkdtempSync(path.join(binDir, `.download-${process.pid}-`));
  try {
    logStderr(`Downloading prebuilt rosdistro-mcp (${platKey}, v${version}) from ${entry.url}`);
    const archiveBytes = await fetchBuffer(entry.url, {
      allowLocalHttp,
      timeoutMs: 120000,
    });

    const actualSha = crypto
      .createHash("sha256")
      .update(archiveBytes)
      .digest("hex");
    if (actualSha.toLowerCase() !== entry.sha256.toLowerCase()) {
      throw new Error(
        `SHA-256 verification failed for ${entry.asset || entry.url}: expected ${entry.sha256}, got ${actualSha}`
      );
    }

    const archivePath = path.join(
      stagingDir,
      path.basename(entry.asset || `rosdistro-mcp.${entry.format}`)
    );
    fs.writeFileSync(archivePath, archiveBytes);

    const extractDir = path.join(stagingDir, "extracted");
    fs.mkdirSync(extractDir, { recursive: true });
    extractArchive(archivePath, entry.format, extractDir);

    const extractedBin = path.join(extractDir, path.basename(entry.binary));
    if (!fs.existsSync(extractedBin)) {
      throw new Error(
        `Archive ${entry.asset || entry.url} did not contain expected binary '${entry.binary}'`
      );
    }

    if (process.platform !== "win32") {
      fs.chmodSync(extractedBin, 0o755);
    }

    const tmpDest = path.join(binDir, `.rosdistro-mcp-${version}.${process.pid}.tmp${exe}`);
    fs.copyFileSync(extractedBin, tmpDest);
    if (process.platform !== "win32") {
      fs.chmodSync(tmpDest, 0o755);
    }
    fs.renameSync(tmpDest, targetBin);

    logStderr(`Verified SHA-256 and installed ${targetBin}`);
    return { command: targetBin, prefixArgs: [], source: `downloaded-release-${version}` };
  } finally {
    fs.rmSync(stagingDir, { recursive: true, force: true });
  }
}
