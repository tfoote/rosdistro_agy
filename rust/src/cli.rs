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

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::path::{Component, Path, PathBuf};

use anyhow::{Context, Result, bail};
use clap::{Parser, ValueEnum};
use serde::Deserialize;
use sha2::{Digest, Sha256};

use crate::prebuilt::PREBUILT_FORMAT_VERSION;

pub const DEFAULT_INDEX_URL: &str =
    "https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml";
pub const DEFAULT_REFRESH_INTERVAL: u64 = 900;

#[derive(Debug, Clone, Copy, PartialEq, Eq, ValueEnum)]
pub enum TransportMode {
    Http,
    Stdio,
}

#[derive(Debug, Clone, Parser)]
#[command(
    name = "rosdistro-mcp",
    version,
    about = "Self-contained ROS Distro V3 Extended Cache MCP Server"
)]
pub struct Cli {
    /// Transport mode (`http` = stateless Streamable HTTP + ops routes; `stdio` = JSON-RPC over stdin/stdout)
    #[arg(long, value_enum, default_value_t = TransportMode::Http)]
    pub transport: TransportMode,

    /// Bind address for `--transport http`
    #[arg(long, env = "ROSDISTRO_MCP_HOST", default_value = "127.0.0.1")]
    pub host: String,

    /// Bind port for `--transport http`
    #[arg(long, env = "ROSDISTRO_MCP_PORT", default_value_t = 8000)]
    pub port: u16,

    /// Local directory containing `<distro>-extended-cache.json` and/or `.json.gz` files (env: `ROSDISTRO_MCP_CACHE_DIR`)
    #[arg(long)]
    pub cache_dir: Option<PathBuf>,

    /// `http://`, `https://`, `file://`, or local filesystem path to `index-v4.yaml` (env: `ROSDISTRO_INDEX_URL`)
    #[arg(long)]
    pub index_url: Option<String>,

    /// Comma-separated distro names (e.g. `humble,jazzy,rolling`) or `all` (env: `ROSDISTRO_MCP_DISTROS`)
    #[arg(long)]
    pub distros: Option<String>,

    /// Background polling interval in seconds (`0` disables background refresh; default `900`, env: `ROSDISTRO_MCP_REFRESH_INTERVAL`)
    #[arg(long)]
    pub refresh_interval: Option<u64>,

    /// Override path to JSON Schema Draft 2020-12 file used for strict cache validation
    #[arg(long)]
    pub schema_path: Option<PathBuf>,

    /// Path to prebuilt index directory (load on startup, or write target with `--prebuild`; env: `ROSDISTRO_MCP_PREBUILT_PATH`)
    #[arg(long)]
    pub prebuilt_path: Option<PathBuf>,

    /// Persistent data directory for auto-prebuilt indexes and optional `config.json` (env: `ROSDISTRO_MCP_DATA_DIR`)
    #[arg(long)]
    pub data_dir: Option<PathBuf>,

    /// Path to JSON configuration file for custom rosdistro forks/profiles (env: `ROSDISTRO_MCP_CONFIG`)
    #[arg(long)]
    pub config_file: Option<PathBuf>,

    /// Named profile inside `config.json` to activate (env: `ROSDISTRO_MCP_PROFILE`)
    #[arg(long)]
    pub profile: Option<String>,

    /// Ingest, strictly validate, compile prebuilt artifact to `--prebuilt-path`, and exit
    #[arg(long, default_value_t = false)]
    pub prebuild: bool,

    /// Strictly validate all resolved cache files against `--schema-path` and exit
    #[arg(long, default_value_t = false)]
    pub validate_only: bool,

    /// Optional positional cache files for `--validate-only`
    pub cache_files: Vec<PathBuf>,
}

/// Optional JSON configuration file supporting both flat fields and named rosdistro fork profiles.
#[derive(Debug, Clone, Default, Deserialize)]
pub struct FileConfig {
    #[serde(default)]
    pub active_profile: Option<String>,
    #[serde(default)]
    pub profiles: BTreeMap<String, ProfileConfig>,
    #[serde(default)]
    pub index_url: Option<String>,
    #[serde(default)]
    pub cache_dir: Option<String>,
    #[serde(default)]
    pub distros: Option<String>,
    #[serde(default)]
    pub refresh_interval: Option<u64>,
    #[serde(default)]
    pub prebuilt_path: Option<String>,
    #[serde(default)]
    pub schema_path: Option<String>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct ProfileConfig {
    #[serde(default)]
    pub index_url: Option<String>,
    #[serde(default)]
    pub cache_dir: Option<String>,
    #[serde(default)]
    pub distros: Option<String>,
    #[serde(default)]
    pub refresh_interval: Option<u64>,
    #[serde(default)]
    pub prebuilt_path: Option<String>,
    #[serde(default)]
    pub schema_path: Option<String>,
}

/// Fully resolved server configuration after applying precedence:
/// CLI flags > environment variables > JSON config file (`profiles.<active>` > top-level) > defaults.
#[derive(Debug, Clone)]
pub struct ResolvedCliConfig {
    pub transport: TransportMode,
    pub host: String,
    pub port: u16,
    pub cache_dir: Option<PathBuf>,
    pub index_url: Option<String>,
    pub distros: Option<String>,
    pub refresh_interval: u64,
    pub schema_path: Option<PathBuf>,
    pub prebuilt_path: Option<PathBuf>,
    pub data_dir: Option<PathBuf>,
    pub config_file: Option<PathBuf>,
    pub active_profile: Option<String>,
    pub prebuild: bool,
    pub validate_only: bool,
    pub cache_files: Vec<PathBuf>,
}

/// Return a trimmed non-empty env value, treating blank values and unexpanded `${VAR}`/`<VAR>`
/// placeholders as unset so optional plugin variables never break startup.
fn read_sanitized_env(key: &str) -> Option<String> {
    let raw = std::env::var(key).ok()?;
    sanitize_optional_str(&raw)
}

fn sanitize_optional_str(raw: &str) -> Option<String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return None;
    }
    if (trimmed.starts_with("${") && trimmed.ends_with('}'))
        || (trimmed.starts_with('<') && trimmed.ends_with('>'))
    {
        return None;
    }
    Some(trimmed.to_string())
}

fn resolve_config_path(base_dir: &Path, raw: &str) -> PathBuf {
    let p = PathBuf::from(raw);
    if p.is_absolute() { p } else { base_dir.join(p) }
}

/// Canonicalize `path`, falling back to canonicalizing the deepest existing ancestor and
/// re-appending any non-existent trailing components. This keeps `--data-dir` fingerprints
/// stable on macOS (`/var` -> `/private/var`) and Windows (8.3 short paths & `\\?\` prefixes)
/// even when the leaf `cache_dir` is deleted or offline during cached boot.
fn canonicalize_best_effort(path: &Path) -> PathBuf {
    if let Ok(canon) = std::fs::canonicalize(path) {
        return canon;
    }

    let abs = if path.is_absolute() {
        path.to_path_buf()
    } else {
        std::env::current_dir()
            .map(|cwd| cwd.join(path))
            .unwrap_or_else(|_| path.to_path_buf())
    };

    let mut normalized = PathBuf::new();
    for comp in abs.components() {
        match comp {
            Component::CurDir => {}
            Component::ParentDir => {
                if matches!(
                    normalized.components().next_back(),
                    Some(Component::Normal(_))
                ) {
                    normalized.pop();
                } else {
                    normalized.push(comp);
                }
            }
            _ => normalized.push(comp),
        }
    }

    let mut ancestor = normalized.clone();
    let mut tail: Vec<OsString> = Vec::new();
    while let Some(name) = ancestor.file_name().map(OsString::from) {
        if !ancestor.pop() {
            break;
        }
        tail.push(name);
        if let Ok(mut resolved) = std::fs::canonicalize(&ancestor) {
            for part in tail.into_iter().rev() {
                resolved.push(part);
            }
            return resolved;
        }
    }

    normalized
}

fn normalize_distros_key(distros: Option<&str>) -> String {
    let Some(raw) = distros.and_then(sanitize_optional_str) else {
        return "default".to_string();
    };
    if raw.eq_ignore_ascii_case("all") {
        return "all".to_string();
    }
    let mut parts: Vec<String> = raw
        .split(',')
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    parts.sort();
    parts.dedup();
    if parts.is_empty() {
        "default".to_string()
    } else {
        parts.join(",")
    }
}

impl Cli {
    /// Resolve the effective index URL when neither `--cache-dir`, `--index-url`,
    /// `--prebuilt-path`, nor positional cache files are provided.
    pub fn effective_index_url(&self) -> Option<String> {
        if let Some(url) = &self.index_url {
            return Some(url.clone());
        }
        if self.cache_dir.is_none()
            && self.prebuilt_path.is_none()
            && (!self.validate_only || self.cache_files.is_empty())
        {
            return Some(DEFAULT_INDEX_URL.to_string());
        }
        None
    }

    /// Resolve the output path for `--prebuild` (defaults to `./prebuilt`).
    pub fn effective_prebuild_output(&self) -> PathBuf {
        self.prebuilt_path
            .clone()
            .unwrap_or_else(|| PathBuf::from("./prebuilt"))
    }

    /// Resolve layered configuration from CLI flags, environment variables, and optional `config.json`.
    pub fn resolve(&self) -> Result<ResolvedCliConfig> {
        self.resolve_with_env_lookup(read_sanitized_env)
    }

    /// Testable configuration resolver accepting a custom environment lookup function.
    pub fn resolve_with_env_lookup<F>(&self, env_get: F) -> Result<ResolvedCliConfig>
    where
        F: Fn(&str) -> Option<String>,
    {
        let data_dir = self
            .data_dir
            .clone()
            .or_else(|| env_get("ROSDISTRO_MCP_DATA_DIR").map(PathBuf::from));

        let explicit_config_file = self
            .config_file
            .clone()
            .or_else(|| env_get("ROSDISTRO_MCP_CONFIG").map(PathBuf::from));

        let (config_file, loaded_cfg): (Option<PathBuf>, Option<(PathBuf, FileConfig)>) =
            if let Some(cfg_path) = explicit_config_file {
                let raw = std::fs::read_to_string(&cfg_path).with_context(|| {
                    format!("failed to read config file {}", cfg_path.display())
                })?;
                let parsed: FileConfig = serde_json::from_str(&raw).with_context(|| {
                    format!("failed to parse JSON config file {}", cfg_path.display())
                })?;
                let base_dir = cfg_path
                    .parent()
                    .unwrap_or_else(|| Path::new("."))
                    .to_path_buf();
                (Some(cfg_path), Some((base_dir, parsed)))
            } else if let Some(ref dd) = data_dir {
                let candidate = dd.join("config.json");
                if candidate.is_file() {
                    let raw = std::fs::read_to_string(&candidate).with_context(|| {
                        format!("failed to read plugin config file {}", candidate.display())
                    })?;
                    let parsed: FileConfig = serde_json::from_str(&raw).with_context(|| {
                        format!(
                            "failed to parse JSON plugin config file {}",
                            candidate.display()
                        )
                    })?;
                    (Some(candidate), Some((dd.clone(), parsed)))
                } else {
                    (None, None)
                }
            } else {
                (None, None)
            };

        let requested_profile = self
            .profile
            .as_deref()
            .and_then(sanitize_optional_str)
            .or_else(|| env_get("ROSDISTRO_MCP_PROFILE"));

        // Extract config-file layer (merging active profile over flat top-level keys)
        let mut active_profile: Option<String> = None;
        let mut cfg_index_url: Option<String> = None;
        let mut cfg_cache_dir: Option<PathBuf> = None;
        let mut cfg_distros: Option<String> = None;
        let mut cfg_refresh_interval: Option<u64> = None;
        let mut cfg_prebuilt_path: Option<PathBuf> = None;
        let mut cfg_schema_path: Option<PathBuf> = None;

        if let Some((ref base_dir, ref file_cfg)) = loaded_cfg {
            cfg_index_url = file_cfg
                .index_url
                .as_deref()
                .and_then(sanitize_optional_str);
            cfg_cache_dir = file_cfg
                .cache_dir
                .as_deref()
                .and_then(sanitize_optional_str)
                .map(|p| resolve_config_path(base_dir, &p));
            cfg_distros = file_cfg.distros.as_deref().and_then(sanitize_optional_str);
            cfg_refresh_interval = file_cfg.refresh_interval;
            cfg_prebuilt_path = file_cfg
                .prebuilt_path
                .as_deref()
                .and_then(sanitize_optional_str)
                .map(|p| resolve_config_path(base_dir, &p));
            cfg_schema_path = file_cfg
                .schema_path
                .as_deref()
                .and_then(sanitize_optional_str)
                .map(|p| resolve_config_path(base_dir, &p));

            let chosen_profile = requested_profile.clone().or_else(|| {
                file_cfg
                    .active_profile
                    .as_deref()
                    .and_then(sanitize_optional_str)
            });

            if let Some(prof_name) = chosen_profile {
                let Some(prof) = file_cfg.profiles.get(&prof_name) else {
                    let available: Vec<&str> =
                        file_cfg.profiles.keys().map(String::as_str).collect();
                    bail!(
                        "unknown rosdistro-mcp profile '{}' in {} (available profiles: {:?})",
                        prof_name,
                        config_file
                            .as_ref()
                            .map_or_else(|| "<config>".to_string(), |p| p.display().to_string()),
                        available
                    );
                };
                active_profile = Some(prof_name);
                // Profile source fields replace top-level source fields cleanly when present.
                let prof_index = prof.index_url.as_deref().and_then(sanitize_optional_str);
                let prof_cache = prof
                    .cache_dir
                    .as_deref()
                    .and_then(sanitize_optional_str)
                    .map(|p| resolve_config_path(base_dir, &p));
                let prof_prebuilt = prof
                    .prebuilt_path
                    .as_deref()
                    .and_then(sanitize_optional_str)
                    .map(|p| resolve_config_path(base_dir, &p));
                if prof_index.is_some() || prof_cache.is_some() || prof_prebuilt.is_some() {
                    cfg_index_url = prof_index;
                    cfg_cache_dir = prof_cache;
                    cfg_prebuilt_path = prof_prebuilt;
                }
                if let Some(d) = prof.distros.as_deref().and_then(sanitize_optional_str) {
                    cfg_distros = Some(d);
                }
                if let Some(r) = prof.refresh_interval {
                    cfg_refresh_interval = Some(r);
                }
                if let Some(s) = prof
                    .schema_path
                    .as_deref()
                    .and_then(sanitize_optional_str)
                    .map(|p| resolve_config_path(base_dir, &p))
                {
                    cfg_schema_path = Some(s);
                }
            }
        } else if let Some(prof_name) = requested_profile {
            bail!(
                "profile '{}' was requested, but no config.json file was found (pass --config-file or --data-dir)",
                prof_name
            );
        }

        // Source resolution by layer so explicit CLI `--cache-dir` is never shadowed by an env/config `index_url`.
        let env_index_url = env_get("ROSDISTRO_INDEX_URL");
        let env_cache_dir = env_get("ROSDISTRO_MCP_CACHE_DIR").map(PathBuf::from);
        let env_prebuilt_path = env_get("ROSDISTRO_MCP_PREBUILT_PATH").map(PathBuf::from);

        let cli_has_source =
            self.index_url.is_some() || self.cache_dir.is_some() || self.prebuilt_path.is_some();
        let env_has_source =
            env_index_url.is_some() || env_cache_dir.is_some() || env_prebuilt_path.is_some();

        let (index_url, cache_dir, prebuilt_path) = if cli_has_source {
            (
                self.index_url.as_deref().and_then(sanitize_optional_str),
                self.cache_dir.clone(),
                self.prebuilt_path.clone(),
            )
        } else if env_has_source {
            (env_index_url, env_cache_dir, env_prebuilt_path)
        } else {
            (cfg_index_url, cfg_cache_dir, cfg_prebuilt_path)
        };

        let distros = self
            .distros
            .as_deref()
            .and_then(sanitize_optional_str)
            .or_else(|| env_get("ROSDISTRO_MCP_DISTROS"))
            .or(cfg_distros);

        let env_refresh_interval = match env_get("ROSDISTRO_MCP_REFRESH_INTERVAL") {
            Some(raw) => Some(raw.parse::<u64>().with_context(|| {
                format!("invalid ROSDISTRO_MCP_REFRESH_INTERVAL value '{raw}' (expected non-negative integer)")
            })?),
            None => None,
        };
        let refresh_interval = self
            .refresh_interval
            .or(env_refresh_interval)
            .or(cfg_refresh_interval)
            .unwrap_or(DEFAULT_REFRESH_INTERVAL);

        let schema_path = self.schema_path.clone().or(cfg_schema_path);

        Ok(ResolvedCliConfig {
            transport: self.transport,
            host: self.host.clone(),
            port: self.port,
            cache_dir,
            index_url,
            distros,
            refresh_interval,
            schema_path,
            prebuilt_path,
            data_dir,
            config_file,
            active_profile,
            prebuild: self.prebuild,
            validate_only: self.validate_only,
            cache_files: self.cache_files.clone(),
        })
    }
}

impl ResolvedCliConfig {
    /// Resolve the effective index URL when neither `--cache-dir`, `--index-url`,
    /// `--prebuilt-path`, nor positional cache files are provided.
    pub fn effective_index_url(&self) -> Option<String> {
        if let Some(url) = &self.index_url {
            return Some(url.clone());
        }
        if self.cache_dir.is_none()
            && self.prebuilt_path.is_none()
            && (!self.validate_only || self.cache_files.is_empty())
        {
            return Some(DEFAULT_INDEX_URL.to_string());
        }
        None
    }

    /// Resolve the output path for `--prebuild` (defaults to `./prebuilt`).
    pub fn effective_prebuild_output(&self) -> PathBuf {
        self.prebuilt_path
            .clone()
            .unwrap_or_else(|| PathBuf::from("./prebuilt"))
    }

    /// Compute a deterministic 16-hex-character fingerprint of the active source configuration
    /// so `--data-dir` isolates prebuilt caches per rosdistro fork, distro subset, and schema.
    pub fn source_fingerprint(&self, schema_sha256: &str) -> String {
        let mut hasher = Sha256::new();
        hasher.update(format!("v{PREBUILT_FORMAT_VERSION}\n").as_bytes());
        hasher.update(schema_sha256.as_bytes());
        hasher.update(b"\n");
        if let Some(url) = self.effective_index_url() {
            hasher.update(b"index:");
            hasher.update(url.as_bytes());
            hasher.update(b"\n");
            if let Some(ref cd) = self.cache_dir {
                let canon = canonicalize_best_effort(cd);
                hasher.update(b"cache_overlay:");
                hasher.update(canon.to_string_lossy().as_bytes());
                hasher.update(b"\n");
            }
        } else if let Some(ref cd) = self.cache_dir {
            let canon = canonicalize_best_effort(cd);
            hasher.update(b"cache_dir:");
            hasher.update(canon.to_string_lossy().as_bytes());
            hasher.update(b"\n");
        }
        hasher.update(b"distros:");
        hasher.update(normalize_distros_key(self.distros.as_deref()).as_bytes());
        hasher.update(b"\n");
        let digest = crate::schema::hex_encode(&hasher.finalize());
        digest[..16].to_string()
    }
}
