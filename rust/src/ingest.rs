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

use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

use anyhow::{Context, Result, anyhow, bail};
use chrono::Utc;
use reqwest::StatusCode;
use reqwest::header::{ETAG, IF_MODIFIED_SINCE, IF_NONE_MATCH, LAST_MODIFIED};
use serde_json::{Map, Value};
use sha2::{Digest, Sha256};
use url::Url;

use crate::cache_format::{check_format3_extension, parse_format3_cache_bytes};
use crate::model::{
    CORE_TIER_PRIORITY, CatalogSnapshot, ConfigSummary, DistroCatalog, FailedReleaseInfo,
    FailedRepoInfo, FlatInterfaceRecord, FlatPluginRecord, InterfaceEntry, LaunchInterfaceEntry,
    PackageDependencies, PackageDocContents, PackageDocsSummary, PackageInterfaces, PackageLinks,
    PackageRecord, PackageStatusOverride, RepoLinks, RepoMetadataSnapshot, RepoRecord,
    RosdepRecord,
};
use crate::package_xml::{ConditionContext, parse_package_xml};
use crate::plugin_xml::{PluginClassRecord, parse_plugin_definitions};
use crate::schema::CacheSchemaValidator;
use crate::urls::{
    derive_extended_cache_url, expand_release_tag, file_urls, looks_like_rst, short_interface_name,
    synthesize_urls,
};
use crate::yaml_parse::parse_index_yaml;

const ROS1_DISTROS: &[&str] = &[
    "boxturtle",
    "cturtle",
    "diamondback",
    "electric",
    "fuerte",
    "groovy",
    "hydro",
    "indigo",
    "jade",
    "kinetic",
    "lunar",
    "melodic",
    "noetic",
];

#[derive(Debug, Clone)]
pub enum CacheSourceSpec {
    CacheDir {
        cache_dir: PathBuf,
        distros_filter: Option<String>,
    },
    IndexUrl {
        index_url: String,
        cache_dir: Option<PathBuf>,
        distros_filter: Option<String>,
    },
}

/// Optional index-level metadata hints; top-level fields in Format 3 cache JSON take priority (§3.1).
#[derive(Debug, Clone)]
pub struct DistroMeta {
    pub name: String,
    pub index_distribution_type: Option<String>,
    pub index_distribution_status: Option<String>,
    pub index_python_version: Option<u32>,
}

impl DistroMeta {
    pub fn from_name_only(distro: &str) -> Self {
        Self {
            name: distro.to_string(),
            index_distribution_type: None,
            index_distribution_status: None,
            index_python_version: None,
        }
    }
}

#[derive(Debug, Clone)]
pub enum CacheLocation {
    LocalFile(PathBuf),
    HttpUrl(String),
}

impl CacheLocation {
    pub fn display_label(&self) -> String {
        match self {
            CacheLocation::LocalFile(p) => p.display().to_string(),
            CacheLocation::HttpUrl(u) => u.clone(),
        }
    }
}

#[derive(Debug, Clone)]
pub struct ResolvedCacheTarget {
    pub meta: DistroMeta,
    pub location: CacheLocation,
}

#[derive(Debug, Clone)]
struct HttpCondState {
    etag: Option<String>,
    last_modified: Option<String>,
}

#[derive(Debug, Clone)]
struct LocalFileState {
    path: PathBuf,
    mtime: Option<SystemTime>,
    file_size: u64,
    sha256: [u8; 32],
}

pub enum RefreshOutcome {
    Unchanged,
    Updated(CatalogSnapshot),
}

/// Stateful source loader supporting initial fail-fast ingestion and conditional background refresh.
pub struct IngestionClient {
    source: CacheSourceSpec,
    http: reqwest::Client,
    index_http_cond: Option<HttpCondState>,
    index_local_state: Option<LocalFileState>,
    last_index_targets: Vec<ResolvedCacheTarget>,
    distro_http_cond: BTreeMap<String, HttpCondState>,
    distro_local_state: BTreeMap<String, LocalFileState>,
    cached_distros: BTreeMap<String, DistroCatalog>,
}

impl IngestionClient {
    pub fn new(source: CacheSourceSpec) -> Result<Self> {
        let http = reqwest::Client::builder()
            .timeout(Duration::from_secs(60))
            .user_agent(concat!("rosdistro-mcp/", env!("CARGO_PKG_VERSION")))
            .build()
            .context("failed to build HTTP client")?;
        Ok(Self {
            source,
            http,
            index_http_cond: None,
            index_local_state: None,
            last_index_targets: Vec::new(),
            distro_http_cond: BTreeMap::new(),
            distro_local_state: BTreeMap::new(),
            cached_distros: BTreeMap::new(),
        })
    }

    /// Perform initial fail-fast load of all configured caches.
    pub async fn load_initial(
        &mut self,
        validator: &CacheSchemaValidator,
    ) -> Result<CatalogSnapshot> {
        match self.refresh(validator, true).await? {
            RefreshOutcome::Updated(snap) => Ok(snap),
            RefreshOutcome::Unchanged => bail!("initial load unexpectedly reported unchanged"),
        }
    }

    /// Validate all discovered targets strictly against Draft 2020-12 without building search indexes.
    pub async fn validate_all(&mut self, validator: &CacheSchemaValidator) -> Result<Vec<String>> {
        let targets = self.resolve_targets_fresh().await?;
        if targets.is_empty() {
            bail!("no Format 3 extended cache (.json / .json.gz) files discovered");
        }
        let mut validated = Vec::with_capacity(targets.len());
        for target in &targets {
            let loc_label = target.location.display_label();
            check_format3_extension(&loc_label, &loc_label)?;
            let bytes = self.fetch_bytes_unconditional(&target.location).await?;
            let label = format!("distro '{}' ({loc_label})", target.meta.name);
            let json_val = parse_format3_cache_bytes(&bytes, &loc_label)?;
            validator.validate(&json_val, &label)?;
            validated.push(label);
        }
        Ok(validated)
    }

    /// Perform conditional refresh (HTTP `If-None-Match` / `If-Modified-Since` or local mtime + SHA-256).
    /// On ANY error (network, gzip/JSON, or Draft 2020-12 validation), internal cached state is untouched
    /// so the caller continues serving the last known-good snapshot.
    pub async fn refresh(
        &mut self,
        validator: &CacheSchemaValidator,
        force: bool,
    ) -> Result<RefreshOutcome> {
        let loaded_at = utc_now_rfc3339();
        let (targets, new_index_http_cond, new_index_local_state, index_changed) =
            self.resolve_targets_conditional(force).await?;

        if targets.is_empty() {
            bail!("no Format 3 extended cache targets resolved");
        }

        let new_distro_names: BTreeSet<String> =
            targets.iter().map(|t| t.meta.name.clone()).collect();
        let old_distro_names: BTreeSet<String> = self.cached_distros.keys().cloned().collect();
        let mut any_changed = force || index_changed || new_distro_names != old_distro_names;

        let mut next_http_cond = self.distro_http_cond.clone();
        let mut next_local_state = self.distro_local_state.clone();
        let mut next_distros: BTreeMap<String, DistroCatalog> = BTreeMap::new();

        for target in &targets {
            let distro = &target.meta.name;
            let loc_label = target.location.display_label();
            let label = format!("distro '{distro}' ({loc_label})");

            match &target.location {
                CacheLocation::HttpUrl(url) => {
                    let prev = if force {
                        None
                    } else {
                        self.distro_http_cond.get(distro)
                    };
                    match self.fetch_http_conditional(url, prev).await? {
                        HttpFetchResult::NotModified => {
                            if let Some(existing) = self.cached_distros.get(distro) {
                                next_distros.insert(distro.clone(), existing.clone());
                            } else {
                                let bytes =
                                    self.fetch_bytes_unconditional(&target.location).await?;
                                let json_val = parse_format3_cache_bytes(&bytes, &loc_label)?;
                                validator.validate(&json_val, &label)?;
                                let catalog = build_distro_catalog(&json_val, &target.meta)?;
                                next_distros.insert(distro.clone(), catalog);
                                any_changed = true;
                            }
                        }
                        HttpFetchResult::Modified {
                            bytes,
                            etag,
                            last_modified,
                        } => {
                            let json_val = parse_format3_cache_bytes(&bytes, &loc_label)?;
                            validator.validate(&json_val, &label)?;
                            let catalog = build_distro_catalog(&json_val, &target.meta)?;
                            next_distros.insert(distro.clone(), catalog);
                            next_http_cond.insert(
                                distro.clone(),
                                HttpCondState {
                                    etag,
                                    last_modified,
                                },
                            );
                            any_changed = true;
                        }
                    }
                }
                CacheLocation::LocalFile(path) => {
                    let prev = if force {
                        None
                    } else {
                        self.distro_local_state.get(distro)
                    };
                    match read_local_conditional(path, prev)? {
                        LocalFetchResult::Unchanged => {
                            if let Some(existing) = self.cached_distros.get(distro) {
                                next_distros.insert(distro.clone(), existing.clone());
                            } else {
                                let bytes = std::fs::read(path).with_context(|| {
                                    format!("failed to read {}", path.display())
                                })?;
                                let sha = sha256_bytes(&bytes);
                                let meta = std::fs::metadata(path).ok();
                                let mtime = meta.as_ref().and_then(|m| m.modified().ok());
                                let file_size = meta.map_or(bytes.len() as u64, |m| m.len());
                                let json_val = parse_format3_cache_bytes(&bytes, &loc_label)?;
                                validator.validate(&json_val, &label)?;
                                let catalog = build_distro_catalog(&json_val, &target.meta)?;
                                next_distros.insert(distro.clone(), catalog);
                                next_local_state.insert(
                                    distro.clone(),
                                    LocalFileState {
                                        path: path.clone(),
                                        mtime,
                                        file_size,
                                        sha256: sha,
                                    },
                                );
                                any_changed = true;
                            }
                        }
                        LocalFetchResult::Modified {
                            bytes,
                            mtime,
                            file_size,
                            sha256,
                        } => {
                            let json_val = parse_format3_cache_bytes(&bytes, &loc_label)?;
                            validator.validate(&json_val, &label)?;
                            let catalog = build_distro_catalog(&json_val, &target.meta)?;
                            next_distros.insert(distro.clone(), catalog);
                            next_local_state.insert(
                                distro.clone(),
                                LocalFileState {
                                    path: path.clone(),
                                    mtime,
                                    file_size,
                                    sha256,
                                },
                            );
                            any_changed = true;
                        }
                    }
                }
            }
        }

        // All targets validated cleanly -> commit tracker state atomically!
        self.index_http_cond = new_index_http_cond;
        self.index_local_state = new_index_local_state;
        self.last_index_targets = targets;
        self.distro_http_cond = next_http_cond;
        self.distro_local_state = next_local_state;
        self.cached_distros = next_distros.clone();

        if !any_changed {
            return Ok(RefreshOutcome::Unchanged);
        }

        Ok(RefreshOutcome::Updated(CatalogSnapshot {
            loaded_at,
            distros: next_distros,
        }))
    }

    async fn resolve_targets_fresh(&self) -> Result<Vec<ResolvedCacheTarget>> {
        match &self.source {
            CacheSourceSpec::CacheDir {
                cache_dir,
                distros_filter,
            } => discover_cache_dir(cache_dir, distros_filter.as_deref()),
            CacheSourceSpec::IndexUrl {
                index_url,
                cache_dir: _,
                distros_filter,
            } => {
                let loc = parse_index_location(index_url)?;
                let bytes = self.fetch_bytes_unconditional(&loc).await?;
                parse_index_targets(&bytes, index_url, distros_filter.as_deref())
            }
        }
    }

    async fn resolve_targets_conditional(
        &self,
        force: bool,
    ) -> Result<(
        Vec<ResolvedCacheTarget>,
        Option<HttpCondState>,
        Option<LocalFileState>,
        bool,
    )> {
        match &self.source {
            CacheSourceSpec::CacheDir {
                cache_dir,
                distros_filter,
            } => {
                let targets = discover_cache_dir(cache_dir, distros_filter.as_deref())?;
                Ok((targets, None, None, false))
            }
            CacheSourceSpec::IndexUrl {
                index_url,
                cache_dir: _,
                distros_filter,
            } => {
                let loc = parse_index_location(index_url)?;
                match loc {
                    CacheLocation::HttpUrl(url) => {
                        let prev = if force {
                            None
                        } else {
                            self.index_http_cond.as_ref()
                        };
                        match self.fetch_http_conditional(&url, prev).await? {
                            HttpFetchResult::NotModified => Ok((
                                self.last_index_targets.clone(),
                                self.index_http_cond.clone(),
                                None,
                                false,
                            )),
                            HttpFetchResult::Modified {
                                bytes,
                                etag,
                                last_modified,
                            } => {
                                let targets = parse_index_targets(
                                    &bytes,
                                    index_url,
                                    distros_filter.as_deref(),
                                )?;
                                Ok((
                                    targets,
                                    Some(HttpCondState {
                                        etag,
                                        last_modified,
                                    }),
                                    None,
                                    true,
                                ))
                            }
                        }
                    }
                    CacheLocation::LocalFile(path) => {
                        let prev = if force {
                            None
                        } else {
                            self.index_local_state.as_ref()
                        };
                        match read_local_conditional(&path, prev)? {
                            LocalFetchResult::Unchanged => Ok((
                                self.last_index_targets.clone(),
                                None,
                                self.index_local_state.clone(),
                                false,
                            )),
                            LocalFetchResult::Modified {
                                bytes,
                                mtime,
                                file_size,
                                sha256,
                            } => {
                                let targets = parse_index_targets(
                                    &bytes,
                                    index_url,
                                    distros_filter.as_deref(),
                                )?;
                                Ok((
                                    targets,
                                    None,
                                    Some(LocalFileState {
                                        path,
                                        mtime,
                                        file_size,
                                        sha256,
                                    }),
                                    true,
                                ))
                            }
                        }
                    }
                }
            }
        }
    }

    async fn fetch_bytes_unconditional(&self, location: &CacheLocation) -> Result<Vec<u8>> {
        match location {
            CacheLocation::LocalFile(path) => std::fs::read(path)
                .with_context(|| format!("failed to read local file {}", path.display())),
            CacheLocation::HttpUrl(url) => {
                let resp = self
                    .http
                    .get(url)
                    .send()
                    .await
                    .with_context(|| format!("HTTP GET failed for {url}"))?;
                let status = resp.status();
                if !status.is_success() {
                    bail!("HTTP {status} fetching {url}");
                }
                let bytes = resp
                    .bytes()
                    .await
                    .with_context(|| format!("failed to read HTTP body from {url}"))?;
                Ok(bytes.to_vec())
            }
        }
    }

    async fn fetch_http_conditional(
        &self,
        url: &str,
        prev: Option<&HttpCondState>,
    ) -> Result<HttpFetchResult> {
        let mut req = self.http.get(url);
        if let Some(cond) = prev {
            if let Some(etag) = &cond.etag {
                req = req.header(IF_NONE_MATCH, etag);
            }
            if let Some(lm) = &cond.last_modified {
                req = req.header(IF_MODIFIED_SINCE, lm);
            }
        }
        let resp = req
            .send()
            .await
            .with_context(|| format!("HTTP GET failed for {url}"))?;
        let status = resp.status();
        if status == StatusCode::NOT_MODIFIED {
            return Ok(HttpFetchResult::NotModified);
        }
        if !status.is_success() {
            bail!("HTTP {status} fetching {url}");
        }
        let etag = resp
            .headers()
            .get(ETAG)
            .and_then(|v| v.to_str().ok())
            .map(ToString::to_string);
        let last_modified = resp
            .headers()
            .get(LAST_MODIFIED)
            .and_then(|v| v.to_str().ok())
            .map(ToString::to_string);
        let bytes = resp
            .bytes()
            .await
            .with_context(|| format!("failed to read HTTP body from {url}"))?;
        Ok(HttpFetchResult::Modified {
            bytes: bytes.to_vec(),
            etag,
            last_modified,
        })
    }
}

enum HttpFetchResult {
    NotModified,
    Modified {
        bytes: Vec<u8>,
        etag: Option<String>,
        last_modified: Option<String>,
    },
}

enum LocalFetchResult {
    Unchanged,
    Modified {
        bytes: Vec<u8>,
        mtime: Option<SystemTime>,
        file_size: u64,
        sha256: [u8; 32],
    },
}

const LOCAL_MTIME_RACY_WINDOW: Duration = Duration::from_secs(2);

/// Return `true` when `mtime` is recent enough that a same-tick overwrite could share the same
/// timestamp (e.g., Windows ~15.6 ms NTFS timer ticks or rapid test edits), so we verify SHA-256.
fn is_mtime_racy(mtime: Option<SystemTime>) -> bool {
    let Some(mt) = mtime else {
        return true;
    };
    match SystemTime::now().duration_since(mt) {
        Ok(age) => age < LOCAL_MTIME_RACY_WINDOW,
        Err(_) => true,
    }
}

fn sha256_bytes(bytes: &[u8]) -> [u8; 32] {
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    let out = hasher.finalize();
    let mut arr = [0u8; 32];
    arr.copy_from_slice(&out);
    arr
}

fn read_local_conditional(path: &Path, prev: Option<&LocalFileState>) -> Result<LocalFetchResult> {
    let meta = std::fs::metadata(path)
        .with_context(|| format!("failed to stat local file {}", path.display()))?;
    let mtime = meta.modified().ok();
    let file_size = meta.len();
    if let Some(p) = prev
        && p.path == path
        && p.mtime.is_some()
        && p.mtime == mtime
        && p.file_size == file_size
        && !is_mtime_racy(mtime)
    {
        return Ok(LocalFetchResult::Unchanged);
    }
    let bytes = std::fs::read(path)
        .with_context(|| format!("failed to read local file {}", path.display()))?;
    let sha256 = sha256_bytes(&bytes);
    if let Some(p) = prev
        && p.path == path
        && p.sha256 == sha256
    {
        return Ok(LocalFetchResult::Unchanged);
    }
    Ok(LocalFetchResult::Modified {
        bytes,
        mtime,
        file_size,
        sha256,
    })
}

/// Validate standalone positional Format 3 cache files (`--validate-only [CACHE_FILES...]`).
/// Strictly accepts `.json` and `.json.gz` and rejects YAML / zstd files.
pub fn validate_local_files(
    files: &[PathBuf],
    validator: &CacheSchemaValidator,
) -> Result<Vec<String>> {
    let mut validated = Vec::with_capacity(files.len());
    for file in files {
        let label = file.display().to_string();
        check_format3_extension(&label, &label)?;
        let bytes =
            std::fs::read(file).with_context(|| format!("failed to read cache file {label}"))?;
        let val = parse_format3_cache_bytes(&bytes, &label)?;
        validator.validate(&val, &label)?;
        validated.push(label);
    }
    Ok(validated)
}

/// Scan `--cache-dir` ONLY for `<distro>-extended-cache.json` and `.json.gz`,
/// deduplicating per distro (preferring `.json` over `.json.gz`) per contract §1.2.
/// Ignores `index-v4.yaml`, `<distro>-cache.yaml(.gz)`, deprecated `.yaml(.gz)`, and `.json.zst` caches.
pub fn discover_cache_dir(
    cache_dir: &Path,
    distros_filter: Option<&str>,
) -> Result<Vec<ResolvedCacheTarget>> {
    if !cache_dir.is_dir() {
        bail!(
            "cache directory does not exist or is not a directory: {}",
            cache_dir.display()
        );
    }

    // Track (path, is_uncompressed_json) per distro
    let mut discovered: BTreeMap<String, (PathBuf, bool)> = BTreeMap::new();

    for entry in std::fs::read_dir(cache_dir)
        .with_context(|| format!("failed to read directory {}", cache_dir.display()))?
    {
        let entry = entry?;
        let path = entry.path();
        if !path.is_file() {
            continue;
        }
        let Some(fname) = path.file_name().and_then(|n| n.to_str()) else {
            continue;
        };

        if let Some(distro) = fname.strip_suffix("-extended-cache.json") {
            if !distro.is_empty() {
                // Uncompressed .json always wins over .json.gz
                discovered.insert(distro.to_string(), (path, true));
            }
        } else if let Some(distro) = fname.strip_suffix("-extended-cache.json.gz")
            && !distro.is_empty()
        {
            discovered
                .entry(distro.to_string())
                .or_insert((path, false));
        }
    }

    if discovered.is_empty() {
        bail!(
            "no '<distro>-extended-cache.json(.gz)' files found in {} (Format 3 YAML and zstd caches are not supported)",
            cache_dir.display()
        );
    }

    let selected_names: Vec<String> = match distros_filter.map(str::trim) {
        None | Some("") | Some("all") => discovered.keys().cloned().collect(),
        Some(csv) => {
            let mut wanted = Vec::new();
            let mut missing = Vec::new();
            for item in csv.split(',').map(str::trim).filter(|s| !s.is_empty()) {
                if discovered.contains_key(item) {
                    if !wanted.iter().any(|w: &String| w == item) {
                        wanted.push(item.to_string());
                    }
                } else {
                    missing.push(item.to_string());
                }
            }
            if !missing.is_empty() {
                let avail: Vec<&str> = discovered.keys().map(String::as_str).collect();
                bail!(
                    "requested distro(s) [{}] not found in {} (available: [{}])",
                    missing.join(", "),
                    cache_dir.display(),
                    avail.join(", ")
                );
            }
            wanted.sort();
            wanted
        }
    };

    Ok(selected_names
        .into_iter()
        .map(|name| {
            let (path, _) = discovered.remove(&name).expect("verified key");
            ResolvedCacheTarget {
                meta: DistroMeta::from_name_only(&name),
                location: CacheLocation::LocalFile(path),
            }
        })
        .collect())
}

fn parse_index_location(index_url: &str) -> Result<CacheLocation> {
    if index_url.starts_with("http://") || index_url.starts_with("https://") {
        Ok(CacheLocation::HttpUrl(index_url.to_string()))
    } else if let Some(stripped) = index_url.strip_prefix("file://") {
        let parsed =
            Url::parse(index_url).with_context(|| format!("invalid file:// URL: {index_url}"))?;
        let path = parsed
            .to_file_path()
            .unwrap_or_else(|()| PathBuf::from(stripped));
        Ok(CacheLocation::LocalFile(path))
    } else {
        Ok(CacheLocation::LocalFile(PathBuf::from(index_url)))
    }
}

fn resolve_cache_ref(index_url: &str, cache_ref: &str) -> Result<CacheLocation> {
    if cache_ref.starts_with("http://") || cache_ref.starts_with("https://") {
        return Ok(CacheLocation::HttpUrl(cache_ref.to_string()));
    }
    if cache_ref.starts_with("file://") {
        return parse_index_location(cache_ref);
    }

    if index_url.starts_with("http://") || index_url.starts_with("https://") {
        let base_url =
            Url::parse(index_url).with_context(|| format!("invalid index URL: {index_url}"))?;
        let index_query = base_url.query().map(ToString::to_string);
        let mut joined = base_url
            .join(cache_ref)
            .with_context(|| format!("failed to resolve '{cache_ref}' against '{index_url}'"))?;
        if joined.query().is_none()
            && let Some(q) = index_query
        {
            joined.set_query(Some(&q));
        }
        return Ok(CacheLocation::HttpUrl(joined.to_string()));
    }

    let base_path = match parse_index_location(index_url)? {
        CacheLocation::LocalFile(p) => p,
        CacheLocation::HttpUrl(_) => unreachable!(),
    };
    let clean_ref = cache_ref.split('?').next().unwrap_or(cache_ref);
    let ref_path = Path::new(clean_ref);
    if ref_path.is_absolute() {
        Ok(CacheLocation::LocalFile(ref_path.to_path_buf()))
    } else {
        let parent = base_path.parent().unwrap_or_else(|| Path::new("."));
        Ok(CacheLocation::LocalFile(parent.join(ref_path)))
    }
}

/// Parse `index-v4.yaml` (or v2/v3 index) and resolve Format 3 JSON+gzip target URLs per §1.2.
pub fn parse_index_targets(
    raw_bytes: &[u8],
    index_url: &str,
    distros_filter: Option<&str>,
) -> Result<Vec<ResolvedCacheTarget>> {
    let idx_val = parse_index_yaml(raw_bytes, index_url)?;
    let obj = idx_val
        .as_object()
        .ok_or_else(|| anyhow!("index file {index_url} is not a YAML mapping"))?;

    let index_type = obj.get("type").and_then(Value::as_str).unwrap_or("");
    if index_type != "index" {
        bail!("expected 'type: index' in {index_url}, got '{index_type}'");
    }
    let version = obj.get("version").and_then(Value::as_u64).unwrap_or(0);
    if !(2..=4).contains(&version) {
        bail!("unsupported index version {version} in {index_url} (expected 2, 3, or 4)");
    }

    let distros_map = obj
        .get("distributions")
        .and_then(Value::as_object)
        .ok_or_else(|| anyhow!("missing 'distributions' mapping in {index_url}"))?;

    let has_v4_metadata = version >= 4
        && distros_map.values().any(|v| {
            v.get("distribution_type").is_some() || v.get("distribution_status").is_some()
        });

    let selected_names: Vec<String> = match distros_filter.map(str::trim) {
        Some("all") => {
            let mut names: Vec<String> = distros_map.keys().cloned().collect();
            names.sort();
            names
        }
        Some(csv) if !csv.is_empty() => {
            let mut wanted = Vec::new();
            let mut missing = Vec::new();
            for item in csv.split(',').map(str::trim).filter(|s| !s.is_empty()) {
                if distros_map.contains_key(item) {
                    if !wanted.iter().any(|w: &String| w == item) {
                        wanted.push(item.to_string());
                    }
                } else {
                    missing.push(item.to_string());
                }
            }
            if !missing.is_empty() {
                let avail: Vec<&str> = distros_map.keys().map(String::as_str).collect();
                bail!(
                    "requested distro(s) [{}] not found in index {index_url} (available: [{}])",
                    missing.join(", "),
                    avail.join(", ")
                );
            }
            wanted.sort();
            wanted
        }
        _ => {
            let mut names: Vec<String> = distros_map
                .iter()
                .filter(|(_, entry)| {
                    if !has_v4_metadata {
                        return true;
                    }
                    let dist_type = entry
                        .get("distribution_type")
                        .and_then(Value::as_str)
                        .unwrap_or("");
                    let dist_status = entry
                        .get("distribution_status")
                        .and_then(Value::as_str)
                        .unwrap_or("");
                    dist_type == "ros2"
                        && matches!(dist_status, "active" | "rolling" | "prerelease")
                })
                .map(|(k, _)| k.clone())
                .collect();
            names.sort();
            names
        }
    };

    let mut targets = Vec::with_capacity(selected_names.len());
    for name in selected_names {
        let entry = distros_map
            .get(&name)
            .and_then(Value::as_object)
            .ok_or_else(|| {
                anyhow!("distribution '{name}' entry in {index_url} is not an object")
            })?;

        let raw_cache_url = if let Some(ext) = entry
            .get("extended_distribution_cache")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
        {
            let clean = ext.split('?').next().unwrap_or(ext).to_ascii_lowercase();
            if !(clean.ends_with(".json") || clean.ends_with(".json.gz")) {
                bail!(
                    "distribution '{name}' in {index_url} has unsupported extended_distribution_cache '{ext}' (must end in .json or .json.gz)"
                );
            }
            ext.to_string()
        } else if let Some(std_cache) = entry
            .get("distribution_cache")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
        {
            derive_extended_cache_url(std_cache)
        } else {
            bail!(
                "distribution '{name}' in {index_url} has neither 'extended_distribution_cache' nor 'distribution_cache'"
            );
        };

        let location = resolve_cache_ref(index_url, &raw_cache_url)?;
        let index_distribution_type = entry
            .get("distribution_type")
            .and_then(Value::as_str)
            .map(ToString::to_string);
        let index_distribution_status = entry
            .get("distribution_status")
            .and_then(Value::as_str)
            .map(ToString::to_string);
        let index_python_version = entry
            .get("python_version")
            .and_then(Value::as_u64)
            .map(|v| v as u32);

        targets.push(ResolvedCacheTarget {
            meta: DistroMeta {
                name,
                index_distribution_type,
                index_distribution_status,
                index_python_version,
            },
            location,
        });
    }

    Ok(targets)
}

/// Resolve `distribution_type`, `distribution_status`, and `python_version` per §3.1:
/// 1. Top-level cache JSON fields
/// 2. `index-v4.yaml` fields
/// 3. Closed ROS 1 set fallback heuristic
fn resolve_distro_metadata(
    root: &Map<String, Value>,
    distro_name: &str,
    hint: &DistroMeta,
) -> (String, Option<String>, Option<u32>) {
    let distribution_type = json_nonempty_str(root, "distribution_type")
        .or_else(|| hint.index_distribution_type.clone())
        .unwrap_or_else(|| {
            if ROS1_DISTROS.contains(&distro_name) {
                "ros1".to_string()
            } else {
                "ros2".to_string()
            }
        });

    let distribution_status = json_nonempty_str(root, "distribution_status")
        .or_else(|| hint.index_distribution_status.clone())
        .or_else(|| {
            if distro_name == "rolling" {
                Some("rolling".to_string())
            } else {
                None
            }
        });

    let python_version = root
        .get("python_version")
        .and_then(Value::as_u64)
        .map(|v| v as u32)
        .or(hint.index_python_version)
        .or_else(|| {
            if distribution_type == "ros1" && distro_name != "noetic" {
                Some(2)
            } else {
                Some(3)
            }
        });

    (distribution_type, distribution_status, python_version)
}

/// Build a complete, immutable `DistroCatalog` from an already Draft 2020-12-validated Format 3 JSON object.
pub fn build_distro_catalog(cache_json: &Value, meta: &DistroMeta) -> Result<DistroCatalog> {
    let root = cache_json
        .as_object()
        .ok_or_else(|| anyhow!("validated Format 3 cache root must be an object"))?;

    let distro_name = root
        .get("name")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .unwrap_or(&meta.name)
        .to_string();

    let (distribution_type, distribution_status, python_version) =
        resolve_distro_metadata(root, &distro_name, meta);

    let config_obj = root
        .get("config")
        .and_then(Value::as_object)
        .ok_or_else(|| anyhow!("validated Format 3 cache missing 'config' object"))?;
    let config_summary = extract_config_summary(config_obj);

    let release_platforms = extract_release_platforms(root.get("release_platforms"));
    let repositories = root
        .get("repositories")
        .and_then(Value::as_object)
        .ok_or_else(|| anyhow!("validated Format 3 cache missing 'repositories' object"))?;

    let cond_ctx = ConditionContext::new(&distro_name, &distribution_type, python_version);

    let last_updated = root
        .get("generated_at")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(ToString::to_string)
        .ok_or_else(|| anyhow!("validated Format 3 cache missing non-empty 'generated_at'"))?;

    let mut repo_names: Vec<String> = repositories.keys().cloned().collect();
    repo_names.sort();

    // Pre-scan colocated repositories to handle cross-repo moved/split packages deterministically:
    // if repo_a holds `packages[pkg].release` and repo_b holds `packages[pkg].source`,
    // repo_b stays the canonical source owner while still merging release fallback data.
    let mut source_pkg_owners: BTreeMap<String, String> = BTreeMap::new();
    let mut cross_repo_release: BTreeMap<String, (&Map<String, Value>, Option<String>)> =
        BTreeMap::new();
    for r_name in &repo_names {
        let Some(r_entry) = repositories.get(r_name).and_then(Value::as_object) else {
            continue;
        };
        let r_meta_pre = r_entry.get("metadata").and_then(Value::as_object);
        if is_repo_ignored(r_meta_pre) {
            continue;
        }
        let r_rel_ver_pre = r_entry
            .get("distribution")
            .and_then(Value::as_object)
            .and_then(|d| d.get("release"))
            .and_then(Value::as_object)
            .and_then(|r| json_str(r, "version"));
        if let Some(pkgs_pre) = r_entry.get("packages").and_then(Value::as_object) {
            let mut pkeys: Vec<&String> = pkgs_pre.keys().collect();
            pkeys.sort();
            for p_name in pkeys {
                let Some(p_entry) = pkgs_pre.get(p_name).and_then(Value::as_object) else {
                    continue;
                };
                if p_entry.get("source").and_then(Value::as_object).is_some() {
                    source_pkg_owners
                        .entry(p_name.clone())
                        .or_insert_with(|| r_name.clone());
                }
                if let Some(rel_obj) = p_entry.get("release").and_then(Value::as_object) {
                    cross_repo_release
                        .entry(p_name.clone())
                        .or_insert((rel_obj, r_rel_ver_pre.clone()));
                }
            }
        }
    }

    let mut raw_pkg_builders: BTreeMap<String, RawPackageDraft> = BTreeMap::new();
    let mut repo_map: BTreeMap<String, RepoRecord> = BTreeMap::new();
    let mut failed_repo_count: usize = 0;
    let mut release_failure_count: usize = 0;
    let mut all_release_failures_by_pkg: BTreeMap<String, FailedReleaseInfo> = BTreeMap::new();

    for repo_name in repo_names {
        let Some(repo_entry) = repositories.get(&repo_name).and_then(Value::as_object) else {
            continue;
        };

        let r_spec = repo_entry.get("distribution").and_then(Value::as_object);
        let r_meta = repo_entry.get("metadata").and_then(Value::as_object);
        let pkgs_entry = repo_entry.get("packages").and_then(Value::as_object);
        let failed_info = repo_entry
            .get("source_failure")
            .and_then(Value::as_object)
            .map(|fobj| FailedRepoInfo {
                url: json_str(fobj, "url").unwrap_or_default(),
                version: json_str(fobj, "version"),
                failed_at: json_str(fobj, "failed_at").unwrap_or_default(),
                permanent: fobj.get("permanent").and_then(Value::as_bool),
                error: json_str(fobj, "error"),
            });
        if failed_info.is_some() {
            failed_repo_count += 1;
        }

        let mut release_failures: BTreeMap<String, FailedReleaseInfo> = BTreeMap::new();
        if let Some(rf_map) = repo_entry
            .get("release_failures")
            .and_then(Value::as_object)
        {
            for (fp_name, fp_val) in rf_map {
                if let Some(fobj) = fp_val.as_object() {
                    let info = FailedReleaseInfo {
                        url: json_str(fobj, "url").unwrap_or_default(),
                        version: json_str(fobj, "version"),
                        tag: json_str(fobj, "tag"),
                        failed_at: json_str(fobj, "failed_at").unwrap_or_default(),
                        permanent: fobj.get("permanent").and_then(Value::as_bool),
                        error: json_str(fobj, "error"),
                    };
                    all_release_failures_by_pkg
                        .entry(fp_name.clone())
                        .or_insert_with(|| info.clone());
                    release_failures.insert(fp_name.clone(), info);
                }
            }
        }
        release_failure_count += release_failures.len();

        let src_spec = r_spec.and_then(|s| s.get("source").and_then(Value::as_object));
        let doc_spec = r_spec.and_then(|s| s.get("doc").and_then(Value::as_object));
        let rel_spec = r_spec.and_then(|s| s.get("release").and_then(Value::as_object));

        let released = rel_spec.is_some();
        let release_version = rel_spec.and_then(|r| json_str(r, "version"));

        // Priority: source -> doc (when fallback_src_to_doc or no release) -> release -> doc (§3.2)
        let (active_spec, is_src_or_doc) = if let Some(s) = src_spec {
            (Some(s), true)
        } else if let Some(d) =
            doc_spec.filter(|_| config_summary.fallback_src_to_doc || rel_spec.is_none())
        {
            (Some(d), true)
        } else if let Some(r) = rel_spec {
            (Some(r), false)
        } else if let Some(d) = doc_spec {
            (Some(d), true)
        } else {
            (None, false)
        };

        let (uri, vcs_type) = if let Some(spec) = active_spec {
            (
                json_str(spec, "url").unwrap_or_default(),
                json_str(spec, "type").unwrap_or_else(|| "git".to_string()),
            )
        } else if let Some(finfo) = &failed_info {
            (finfo.url.clone(), "git".to_string())
        } else if let Some(first_rf) = release_failures.values().next() {
            (first_rf.url.clone(), "git".to_string())
        } else {
            (String::new(), "git".to_string())
        };

        let repo_status = r_spec.and_then(|s| json_str(s, "status"));
        let repo_status_desc = r_spec.and_then(|s| json_str(s, "status_description"));
        let status_per_package =
            r_spec.and_then(|s| s.get("status_per_package").and_then(Value::as_object));

        let ignored = is_repo_ignored(r_meta);

        let git_ref = r_meta.and_then(|rm| json_str(rm, "ref"));
        let stars = r_meta
            .and_then(|rm| rm.get("stars"))
            .and_then(Value::as_u64);
        let tags = r_meta
            .and_then(|rm| json_string_vec(rm, "tags"))
            .unwrap_or_default();
        let repo_desc = r_meta.and_then(|rm| json_str(rm, "description"));
        let last_commit_time = r_meta.and_then(|rm| json_str(rm, "last_commit_time"));
        let last_update_time = r_meta.and_then(|rm| json_str(rm, "last_update_time"));
        let repo_readme = r_meta.and_then(|rm| json_nonempty_str(rm, "readme"));
        let repo_readme_filename = r_meta.and_then(|rm| json_nonempty_str(rm, "readme_filename"));
        let repo_contributing = r_meta.and_then(|rm| json_nonempty_str(rm, "contributing"));
        let repo_contributing_filename =
            r_meta.and_then(|rm| json_nonempty_str(rm, "contributing_filename"));
        let repo_readme_trunc = extract_truncation(r_meta, "readme");
        let repo_contributing_trunc = if repo_contributing.is_some() {
            extract_truncation(r_meta, "contributing")
        } else {
            None
        };

        let version = if is_src_or_doc {
            let spec_ver = active_spec.and_then(|s| json_str(s, "version"));
            match spec_ver.as_deref() {
                None | Some("HEAD") | Some("REMOTE_HEAD") => git_ref
                    .clone()
                    .or(spec_ver)
                    .unwrap_or_else(|| "HEAD".to_string()),
                Some(v) => v.to_string(),
            }
        } else if let Some(rel) = rel_spec {
            let rel_pkgs = release_package_list(rel, &repo_name);
            let tag_tpl = rel
                .get("tags")
                .and_then(Value::as_object)
                .and_then(|t| json_str(t, "release"));
            match (tag_tpl.as_deref(), release_version.as_deref()) {
                (Some(tpl), Some(rv)) => expand_release_tag(tpl, &rel_pkgs[0], rv),
                _ => release_version
                    .clone()
                    .unwrap_or_else(|| "HEAD".to_string()),
            }
        } else if let Some(finfo) = &failed_info {
            finfo.version.clone().unwrap_or_else(|| "HEAD".to_string())
        } else if let Some(first_rf) = release_failures.values().next() {
            first_rf
                .tag
                .clone()
                .or_else(|| first_rf.version.clone())
                .unwrap_or_else(|| "HEAD".to_string())
        } else {
            git_ref.clone().unwrap_or_else(|| "HEAD".to_string())
        };

        let raw_ref_repo = git_ref.as_deref().unwrap_or(&version);
        let repo_urls = synthesize_urls(
            &uri,
            &version,
            raw_ref_repo,
            "",
            &distro_name,
            "",
            &distribution_type,
        );

        let mut pkg_names_here: Vec<String> = Vec::new();
        let rel_pkgs_spec = rel_spec
            .and_then(|r| json_string_vec(r, "packages"))
            .unwrap_or_default();
        let rel_pkgs_for_count = rel_spec
            .map(|r| release_package_list(r, &repo_name))
            .unwrap_or_default();
        let tag_tpl = rel_spec
            .and_then(|r| r.get("tags"))
            .and_then(Value::as_object)
            .and_then(|t| json_str(t, "release"));

        if !ignored && let Some(pkgs_map) = pkgs_entry {
            let mut pkg_keys: Vec<&String> = pkgs_map.keys().collect();
            pkg_keys.sort();

            for pkg_key in pkg_keys {
                let Some(p_entry) = pkgs_map.get(pkg_key).and_then(Value::as_object) else {
                    continue;
                };
                let p_data = p_entry.get("source").and_then(Value::as_object);
                let local_rel = p_entry.get("release").and_then(Value::as_object);

                if let Some(p_data) = p_data {
                    let (r_p, pkg_released, pkg_release_version) = if let Some(lr) = local_rel {
                        let rv = release_version.clone().or_else(|| json_str(lr, "version"));
                        (Some(lr), true, rv)
                    } else if let Some((other_rel, other_rel_ver)) = cross_repo_release.get(pkg_key)
                    {
                        let rv = other_rel_ver
                            .clone()
                            .or_else(|| json_str(other_rel, "version"));
                        (Some(*other_rel), true, rv)
                    } else {
                        let is_rel = rel_spec.is_some()
                            && (rel_pkgs_spec.is_empty()
                                || rel_pkgs_spec.iter().any(|p| p == pkg_key));
                        let rv = if is_rel {
                            release_version.clone()
                        } else {
                            None
                        };
                        (None, is_rel, rv)
                    };

                    let mut pkg_xml = match json_nonempty_str(p_data, "package.xml")
                        .or_else(|| r_p.and_then(|r| json_nonempty_str(r, "package.xml")))
                    {
                        Some(xml) => xml,
                        None => continue,
                    };

                    if pkg_xml.contains(":{version}") {
                        let repl = pkg_release_version
                            .as_deref()
                            .map(|rv| rv.split('-').next().unwrap_or("0.0.0"))
                            .unwrap_or("0.0.0");
                        pkg_xml = pkg_xml.replace(":{version}", repl);
                    }

                    let parsed = parse_package_xml(&pkg_xml, &cond_ctx).with_context(|| {
                        format!(
                            "failed to parse package.xml for repo '{repo_name}' package '{pkg_key}' in distro '{distro_name}'"
                        )
                    })?;
                    let pkg_name = parsed.name.clone();
                    let package_path = json_str(p_data, "package_path").unwrap_or_default();

                    let (readme, readme_source, readme_filename, readme_trunc) = if let Some(s) =
                        json_nonempty_str(p_data, "README.md")
                    {
                        (
                            Some(s),
                            Some("package".to_string()),
                            None,
                            extract_truncation(Some(p_data), "README.md"),
                        )
                    } else if let Some(s) = r_p.and_then(|r| json_nonempty_str(r, "README.md")) {
                        (
                            Some(s),
                            Some("release".to_string()),
                            None,
                            extract_truncation(r_p, "README.md"),
                        )
                    } else if (package_path.is_empty() || package_path == ".")
                        && repo_readme.is_some()
                    {
                        (
                            repo_readme.clone(),
                            Some("repo_root".to_string()),
                            repo_readme_filename.clone(),
                            repo_readme_trunc,
                        )
                    } else {
                        (None, None, None, None)
                    };

                    let (changelog, changelog_source, changelog_trunc) = if let Some(s) =
                        json_nonempty_str(p_data, "CHANGELOG.rst")
                    {
                        (
                            Some(s),
                            Some("package".to_string()),
                            extract_truncation(Some(p_data), "CHANGELOG.rst"),
                        )
                    } else if let Some(s) = r_p.and_then(|r| json_nonempty_str(r, "CHANGELOG.rst"))
                    {
                        (
                            Some(s),
                            Some("release".to_string()),
                            extract_truncation(r_p, "CHANGELOG.rst"),
                        )
                    } else {
                        (None, None, None)
                    };

                    let launch_files = json_string_vec(p_data, "launch_files").unwrap_or_default();
                    let msg_files = json_string_vec(p_data, "msg_files").unwrap_or_default();
                    let srv_files = json_string_vec(p_data, "srv_files").unwrap_or_default();
                    let action_files = json_string_vec(p_data, "action_files").unwrap_or_default();

                    let msg_definitions = extract_string_map(p_data, "msg_definitions");
                    let srv_definitions = extract_string_map(p_data, "srv_definitions");
                    let action_definitions = extract_string_map(p_data, "action_definitions");
                    let launch_summaries = extract_launch_summary_map(p_data);
                    let plugin_classes = parse_plugin_definitions(
                        p_data.get("plugin_definitions").and_then(Value::as_object),
                        &pkg_name,
                    );

                    let status_override = extract_status_override(status_per_package, &pkg_name);

                    pkg_names_here.push(pkg_name.clone());
                    raw_pkg_builders.insert(
                        pkg_name,
                        RawPackageDraft {
                            parsed,
                            repo_name: repo_name.clone(),
                            package_path,
                            readme,
                            readme_source,
                            readme_filename,
                            readme_trunc,
                            changelog,
                            changelog_source,
                            changelog_trunc,
                            contributing: repo_contributing.clone(),
                            contributing_filename: repo_contributing_filename.clone(),
                            contributing_trunc: repo_contributing_trunc,
                            launch_files,
                            msg_files,
                            srv_files,
                            action_files,
                            msg_definitions,
                            srv_definitions,
                            action_definitions,
                            launch_summaries,
                            plugin_classes,
                            uri: uri.clone(),
                            vcs_type: vcs_type.clone(),
                            browse_ref: version.clone(),
                            raw_ref: raw_ref_repo.to_string(),
                            git_ref: git_ref.clone(),
                            released: pkg_released,
                            release_version: pkg_release_version,
                            repo_status: repo_status.clone(),
                            stars,
                            tags: tags.clone(),
                            repo_desc: repo_desc.clone(),
                            last_commit_time: last_commit_time.clone(),
                            status_override,
                        },
                    );
                } else if let Some(r_p) = local_rel {
                    // Skip release-only entry if another repo owns `source` for this moved package
                    if source_pkg_owners.contains_key(pkg_key) {
                        continue;
                    }
                    let Some(mut pkg_xml) = json_nonempty_str(r_p, "package.xml") else {
                        continue;
                    };
                    let pkg_release_version =
                        release_version.clone().or_else(|| json_str(r_p, "version"));
                    if pkg_xml.contains(":{version}") {
                        let repl = pkg_release_version
                            .as_deref()
                            .map(|rv| rv.split('-').next().unwrap_or("0.0.0"))
                            .unwrap_or("0.0.0");
                        pkg_xml = pkg_xml.replace(":{version}", repl);
                    }

                    let parsed = parse_package_xml(&pkg_xml, &cond_ctx).with_context(|| {
                        format!(
                            "failed to parse release package.xml for '{pkg_key}' in distro '{distro_name}'"
                        )
                    })?;
                    let canonical_name = parsed.name.clone();
                    let package_path = if rel_pkgs_for_count.len() <= 1 {
                        String::new()
                    } else {
                        pkg_key.clone()
                    };
                    let rel_uri = rel_spec
                        .and_then(|r| json_str(r, "url"))
                        .unwrap_or_else(|| uri.clone());
                    let rel_vcs = rel_spec
                        .and_then(|r| json_str(r, "type"))
                        .unwrap_or_else(|| vcs_type.clone());
                    let b_ref = match (tag_tpl.as_deref(), pkg_release_version.as_deref()) {
                        (Some(tpl), Some(rv)) => expand_release_tag(tpl, pkg_key, rv),
                        _ => version.clone(),
                    };

                    let readme = json_nonempty_str(r_p, "README.md");
                    let readme_source = readme.as_ref().map(|_| "release".to_string());
                    let readme_trunc = if readme.is_some() {
                        extract_truncation(Some(r_p), "README.md")
                    } else {
                        None
                    };
                    let changelog = json_nonempty_str(r_p, "CHANGELOG.rst");
                    let changelog_source = changelog.as_ref().map(|_| "release".to_string());
                    let changelog_trunc = if changelog.is_some() {
                        extract_truncation(Some(r_p), "CHANGELOG.rst")
                    } else {
                        None
                    };
                    let status_override =
                        extract_status_override(status_per_package, &canonical_name);

                    pkg_names_here.push(canonical_name.clone());
                    raw_pkg_builders.insert(
                        canonical_name,
                        RawPackageDraft {
                            parsed,
                            repo_name: repo_name.clone(),
                            package_path,
                            readme,
                            readme_source,
                            readme_filename: None,
                            readme_trunc,
                            changelog,
                            changelog_source,
                            changelog_trunc,
                            contributing: None,
                            contributing_filename: None,
                            contributing_trunc: None,
                            launch_files: Vec::new(),
                            msg_files: Vec::new(),
                            srv_files: Vec::new(),
                            action_files: Vec::new(),
                            msg_definitions: BTreeMap::new(),
                            srv_definitions: BTreeMap::new(),
                            action_definitions: BTreeMap::new(),
                            launch_summaries: BTreeMap::new(),
                            plugin_classes: Vec::new(),
                            uri: rel_uri,
                            vcs_type: rel_vcs,
                            browse_ref: b_ref.clone(),
                            raw_ref: b_ref,
                            git_ref: None,
                            released: true,
                            release_version: pkg_release_version,
                            repo_status: repo_status.clone(),
                            stars,
                            tags: tags.clone(),
                            repo_desc: repo_desc.clone(),
                            last_commit_time: last_commit_time.clone(),
                            status_override,
                        },
                    );
                }
            }
        }

        pkg_names_here.sort();
        pkg_names_here.dedup();

        repo_map.insert(
            repo_name.clone(),
            RepoRecord {
                distro: distro_name.clone(),
                name: repo_name.clone(),
                uri,
                vcs_type,
                version,
                git_ref,
                released,
                status: repo_status,
                status_description: repo_status_desc,
                stars,
                tags,
                description: repo_desc,
                last_commit_time,
                last_update_time,
                packages: pkg_names_here,
                has_readme: repo_readme.is_some(),
                has_contributing: repo_contributing.is_some(),
                readme_text: repo_readme,
                failed_info,
                release_failures,
                links: RepoLinks {
                    browse_uri: repo_urls.repo_browse_uri,
                    raw_uri: repo_urls.repo_raw_uri,
                },
            },
        );
    }

    // Build PackageRecords, partitioning dependencies into `ros` vs `system` (§3.3)
    let all_pkg_names: BTreeSet<String> = raw_pkg_builders.keys().cloned().collect();
    let mut packages: Vec<PackageRecord> = Vec::with_capacity(raw_pkg_builders.len());
    let mut package_index: BTreeMap<String, usize> = BTreeMap::new();
    let mut interfaces: Vec<FlatInterfaceRecord> = Vec::new();
    let mut interface_by_pkg_path: BTreeMap<(String, String), usize> = BTreeMap::new();
    let mut plugin_classes_flat: Vec<FlatPluginRecord> = Vec::new();
    let mut interface_definition_count: usize = 0;
    let mut launch_summary_count: usize = 0;

    for (pkg_name, draft) in raw_pkg_builders {
        let all_deps = draft.parsed.dependencies_by_tag.all_unique();
        let mut ros_deps = Vec::new();
        let mut sys_deps = Vec::new();
        for dep in all_deps {
            if all_pkg_names.contains(&dep) {
                ros_deps.push(dep);
            } else {
                sys_deps.push(dep);
            }
        }

        let urls = synthesize_urls(
            &draft.uri,
            &draft.browse_ref,
            &draft.raw_ref,
            &draft.package_path,
            &distro_name,
            &pkg_name,
            &distribution_type,
        );

        let mut build_def_ifaces = |kind: &str,
                                    paths: &[String],
                                    defs: &BTreeMap<String, String>|
         -> Vec<InterfaceEntry> {
            paths
                .iter()
                .map(|p| {
                    let (b_uri, r_uri) = file_urls(
                        &urls.pkg_browse_uri,
                        urls.pkg_raw_uri.as_deref(),
                        urls.supports_subpaths,
                        p,
                    );
                    let definition = defs.get(p).cloned();
                    let has_definition = definition.is_some();
                    if has_definition {
                        interface_definition_count += 1;
                    }
                    let sname = short_interface_name(kind, p);
                    let flat_idx = interfaces.len();
                    interface_by_pkg_path.insert((pkg_name.clone(), p.clone()), flat_idx);
                    interfaces.push(FlatInterfaceRecord {
                        package: pkg_name.clone(),
                        repo: draft.repo_name.clone(),
                        kind: kind.to_string(),
                        name: sname.clone(),
                        path: p.clone(),
                        browse_uri: b_uri.clone(),
                        raw_uri: r_uri.clone(),
                        has_definition,
                        has_summary: false,
                        definition,
                        launch_summary_json: None,
                        pkg_released: draft.released,
                        pkg_deprecated: draft.parsed.is_deprecated,
                    });
                    InterfaceEntry {
                        path: p.clone(),
                        name: sname,
                        browse_uri: b_uri,
                        raw_uri: r_uri,
                        has_definition,
                    }
                })
                .collect()
        };

        let msg_entries = build_def_ifaces("msg", &draft.msg_files, &draft.msg_definitions);
        let srv_entries = build_def_ifaces("srv", &draft.srv_files, &draft.srv_definitions);
        let action_entries =
            build_def_ifaces("action", &draft.action_files, &draft.action_definitions);

        let launch_entries: Vec<LaunchInterfaceEntry> = draft
            .launch_files
            .iter()
            .map(|p| {
                let (b_uri, r_uri) = file_urls(
                    &urls.pkg_browse_uri,
                    urls.pkg_raw_uri.as_deref(),
                    urls.supports_subpaths,
                    p,
                );
                let sname = short_interface_name("launch", p);
                let meta_sum = draft.launch_summaries.get(p);
                let has_summary = meta_sum.is_some();
                if has_summary {
                    launch_summary_count += 1;
                }
                let (format, arg_count, node_count, include_count, summary_json) = match meta_sum {
                    Some(ls) => (
                        ls.format.clone(),
                        ls.arg_count,
                        ls.node_count,
                        ls.include_count,
                        Some(ls.raw_json.clone()),
                    ),
                    None => (None, 0, 0, 0, None),
                };

                let flat_idx = interfaces.len();
                interface_by_pkg_path.insert((pkg_name.clone(), p.clone()), flat_idx);
                interfaces.push(FlatInterfaceRecord {
                    package: pkg_name.clone(),
                    repo: draft.repo_name.clone(),
                    kind: "launch".to_string(),
                    name: sname.clone(),
                    path: p.clone(),
                    browse_uri: b_uri.clone(),
                    raw_uri: r_uri.clone(),
                    has_definition: false,
                    has_summary,
                    definition: None,
                    launch_summary_json: summary_json,
                    pkg_released: draft.released,
                    pkg_deprecated: draft.parsed.is_deprecated,
                });

                LaunchInterfaceEntry {
                    path: p.clone(),
                    name: sname,
                    browse_uri: b_uri,
                    raw_uri: r_uri,
                    has_summary,
                    format,
                    arg_count,
                    node_count,
                    include_count,
                }
            })
            .collect();

        // Flatten pluginlib classes for this package
        for pc in &draft.plugin_classes {
            let (b_uri, r_uri) = file_urls(
                &urls.pkg_browse_uri,
                urls.pkg_raw_uri.as_deref(),
                urls.supports_subpaths,
                &pc.xml_path,
            );
            plugin_classes_flat.push(FlatPluginRecord {
                package: pkg_name.clone(),
                repo: draft.repo_name.clone(),
                xml_path: pc.xml_path.clone(),
                library_path: pc.library_path.clone(),
                name: pc.name.clone(),
                class_type: pc.class_type.clone(),
                base_class_type: pc.base_class_type.clone(),
                description: pc.description.clone(),
                browse_uri: b_uri,
                raw_uri: r_uri,
                pkg_released: draft.released,
                pkg_deprecated: draft.parsed.is_deprecated,
            });
        }

        // Doc URL synthesis per §3.8 (prefer explicit metadata readme_filename / contributing_filename)
        let (readme_browse_uri, readme_raw_uri) =
            match (&draft.readme, draft.readme_source.as_deref()) {
                (Some(content), Some("repo_root")) => {
                    let fname = draft
                        .readme_filename
                        .as_deref()
                        .map(str::trim)
                        .filter(|s| !s.is_empty())
                        .unwrap_or_else(|| {
                            if looks_like_rst(content) {
                                "README.rst"
                            } else {
                                "README.md"
                            }
                        });
                    let (b, r) = file_urls(
                        &urls.repo_browse_uri,
                        urls.repo_raw_uri.as_deref(),
                        urls.supports_subpaths,
                        fname,
                    );
                    (Some(b), r)
                }
                (Some(_), _) => {
                    let (b, r) = file_urls(
                        &urls.pkg_browse_uri,
                        urls.pkg_raw_uri.as_deref(),
                        urls.supports_subpaths,
                        "README.md",
                    );
                    (Some(b), r)
                }
                (None, _) => (None, None),
            };

        let (changelog_browse_uri, changelog_raw_uri) = if draft.changelog.is_some() {
            let (b, r) = file_urls(
                &urls.pkg_browse_uri,
                urls.pkg_raw_uri.as_deref(),
                urls.supports_subpaths,
                "CHANGELOG.rst",
            );
            (Some(b), r)
        } else {
            (None, None)
        };

        let (contributing_browse_uri, contributing_raw_uri) =
            if let Some(content) = &draft.contributing {
                let fname = draft
                    .contributing_filename
                    .as_deref()
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                    .unwrap_or_else(|| {
                        if looks_like_rst(content) {
                            "CONTRIBUTING.rst"
                        } else {
                            "CONTRIBUTING.md"
                        }
                    });
                let (b, r) = file_urls(
                    &urls.repo_browse_uri,
                    urls.repo_raw_uri.as_deref(),
                    urls.supports_subpaths,
                    fname,
                );
                (Some(b), r)
            } else {
                (None, None)
            };

        let docs = PackageDocsSummary {
            has_readme: draft.readme.is_some(),
            readme_truncated: draft.readme_trunc.is_some(),
            readme_kept_lines: draft.readme_trunc.map(|(k, _)| k),
            readme_total_lines: draft.readme_trunc.map(|(_, t)| t),
            readme_source: draft.readme_source,
            has_changelog: draft.changelog.is_some(),
            changelog_truncated: draft.changelog_trunc.is_some(),
            changelog_kept_lines: draft.changelog_trunc.map(|(k, _)| k),
            changelog_total_lines: draft.changelog_trunc.map(|(_, t)| t),
            has_contributing: draft.contributing.is_some(),
            contributing_truncated: draft.contributing_trunc.is_some(),
            contributing_kept_lines: draft.contributing_trunc.map(|(k, _)| k),
            contributing_total_lines: draft.contributing_trunc.map(|(_, t)| t),
        };

        let doc_contents = PackageDocContents {
            readme: draft.readme,
            readme_browse_uri,
            readme_raw_uri,
            changelog: draft.changelog,
            changelog_source: draft.changelog_source,
            changelog_browse_uri,
            changelog_raw_uri,
            contributing: draft.contributing,
            contributing_browse_uri,
            contributing_raw_uri,
        };

        let release_failure = repo_map
            .get(&draft.repo_name)
            .and_then(|r| r.release_failures.get(&pkg_name))
            .or_else(|| all_release_failures_by_pkg.get(&pkg_name))
            .cloned();

        let idx = packages.len();
        package_index.insert(pkg_name.clone(), idx);
        packages.push(PackageRecord {
            distro: distro_name.clone(),
            name: draft.parsed.name,
            version: draft.parsed.version,
            repo: draft.repo_name,
            package_path: draft.package_path,
            description: draft.parsed.description,
            build_type: draft.parsed.build_type,
            licenses: draft.parsed.licenses,
            maintainers: draft.parsed.maintainers,
            authors: draft.parsed.authors,
            urls: draft.parsed.urls,
            deprecated: draft.parsed.deprecated,
            is_deprecated: draft.parsed.is_deprecated,
            released: draft.released,
            release_version: draft.release_version,
            release_failure,
            core_tier: None,
            plugins: draft.parsed.plugins,
            plugin_classes: draft.plugin_classes,
            dependencies: PackageDependencies {
                ros: ros_deps,
                system: sys_deps,
                by_tag: draft.parsed.dependencies_by_tag,
            },
            dependants: Vec::new(),
            dependants_count: 0,
            repo_metadata: RepoMetadataSnapshot {
                uri: draft.uri,
                vcs_type: draft.vcs_type,
                version: draft.browse_ref,
                git_ref: draft.git_ref,
                stars: draft.stars,
                tags: draft.tags,
                description: draft.repo_desc,
                status: draft.repo_status,
                last_commit_time: draft.last_commit_time,
            },
            interfaces: PackageInterfaces {
                msg_files: msg_entries,
                srv_files: srv_entries,
                action_files: action_entries,
                launch_files: launch_entries,
            },
            docs,
            doc_contents,
            links: PackageLinks {
                docs_uri: urls.docs_uri,
                browse_uri: urls.pkg_browse_uri,
                raw_uri: urls.pkg_raw_uri,
            },
            status_override: draft.status_override,
        });
    }

    // Reverse dependencies (§3.7)
    let mut rev_deps: Vec<Vec<String>> = vec![Vec::new(); packages.len()];
    let mut sys_dep_dependants: BTreeMap<String, Vec<String>> = BTreeMap::new();
    for pkg in &packages {
        for dep in &pkg.dependencies.ros {
            if let Some(&dep_idx) = package_index.get(dep) {
                rev_deps[dep_idx].push(pkg.name.clone());
            }
        }
        for sdep in &pkg.dependencies.system {
            sys_dep_dependants
                .entry(sdep.clone())
                .or_default()
                .push(pkg.name.clone());
        }
    }
    for (idx, mut dependants) in rev_deps.into_iter().enumerate() {
        dependants.sort();
        dependants.dedup();
        packages[idx].dependants_count = dependants.len();
        packages[idx].dependants = dependants;
    }

    // `core_tier` BFS in exact priority order (§3.7)
    for &tier in CORE_TIER_PRIORITY {
        let Some(&start_idx) = package_index.get(tier) else {
            continue;
        };
        let mut seen = vec![false; packages.len()];
        let mut queue = VecDeque::new();
        queue.push_back(start_idx);
        seen[start_idx] = true;

        while let Some(cur_idx) = queue.pop_front() {
            if packages[cur_idx].core_tier.is_none() {
                packages[cur_idx].core_tier = Some(tier.to_string());
            }
            let next_names = packages[cur_idx].dependencies.ros.clone();
            for dep in next_names {
                if let Some(&dep_idx) = package_index.get(&dep)
                    && !seen[dep_idx]
                {
                    seen[dep_idx] = true;
                    queue.push_back(dep_idx);
                }
            }
        }
    }

    // Rosdep resources extraction (§3.6)
    let rosdep_obj = root.get("rosdep_resources").and_then(Value::as_object);
    let has_rosdep = rosdep_obj.is_some();
    let mut rosdeps: Vec<RosdepRecord> = Vec::new();
    let mut rosdep_index: BTreeMap<String, usize> = BTreeMap::new();

    if let Some(keys_map) = rosdep_obj
        .and_then(|ro| ro.get("keys"))
        .and_then(Value::as_object)
    {
        let mut sorted_keys: Vec<&String> = keys_map.keys().collect();
        sorted_keys.sort();

        for key in sorted_keys {
            let Some(entry) = keys_map.get(key).and_then(Value::as_object) else {
                continue;
            };
            let resolved_val = entry.get("resolved");
            let (platforms, installers, description, resolved_package_names) =
                extract_rosdep_summary(resolved_val);
            let raw_json = entry
                .get("raw")
                .filter(|v| !v.is_null())
                .and_then(|v| serde_json::to_string(v).ok());
            let resolved_json = resolved_val
                .and_then(|v| serde_json::to_string(v).ok())
                .unwrap_or_else(|| "{}".to_string());

            let mut dependants = sys_dep_dependants.remove(key).unwrap_or_default();
            dependants.sort();
            dependants.dedup();
            let dependants_count = dependants.len();

            let idx = rosdeps.len();
            rosdep_index.insert(key.clone(), idx);
            rosdeps.push(RosdepRecord {
                key: key.clone(),
                description,
                platforms,
                installers,
                dependants,
                dependants_count,
                raw_json,
                resolved_json,
                resolved_package_names,
            });
        }
    }

    let mut repos: Vec<RepoRecord> = Vec::with_capacity(repo_map.len());
    let mut repo_index: BTreeMap<String, usize> = BTreeMap::new();
    for (r_name, rec) in repo_map {
        let idx = repos.len();
        repo_index.insert(r_name, idx);
        repos.push(rec);
    }

    Ok(DistroCatalog {
        name: distro_name,
        distribution_type,
        distribution_status,
        python_version,
        release_platforms,
        config_summary,
        last_updated,
        failed_repo_count,
        release_failure_count,
        has_rosdep,
        interface_definition_count,
        launch_summary_count,
        packages,
        package_index,
        repos,
        repo_index,
        interfaces,
        interface_by_pkg_path,
        plugin_classes: plugin_classes_flat,
        rosdeps,
        rosdep_index,
    })
}

struct LaunchSummaryMeta {
    format: Option<String>,
    arg_count: usize,
    node_count: usize,
    include_count: usize,
    raw_json: String,
}

struct RawPackageDraft {
    parsed: crate::package_xml::ParsedPackageXml,
    repo_name: String,
    package_path: String,
    readme: Option<String>,
    readme_source: Option<String>,
    readme_filename: Option<String>,
    readme_trunc: Option<(u64, u64)>,
    changelog: Option<String>,
    changelog_source: Option<String>,
    changelog_trunc: Option<(u64, u64)>,
    contributing: Option<String>,
    contributing_filename: Option<String>,
    contributing_trunc: Option<(u64, u64)>,
    launch_files: Vec<String>,
    msg_files: Vec<String>,
    srv_files: Vec<String>,
    action_files: Vec<String>,
    msg_definitions: BTreeMap<String, String>,
    srv_definitions: BTreeMap<String, String>,
    action_definitions: BTreeMap<String, String>,
    launch_summaries: BTreeMap<String, LaunchSummaryMeta>,
    plugin_classes: Vec<PluginClassRecord>,
    uri: String,
    vcs_type: String,
    browse_ref: String,
    raw_ref: String,
    git_ref: Option<String>,
    released: bool,
    release_version: Option<String>,
    repo_status: Option<String>,
    stars: Option<u64>,
    tags: Vec<String>,
    repo_desc: Option<String>,
    last_commit_time: Option<String>,
    status_override: Option<PackageStatusOverride>,
}

/// Extract structured `(kept_lines, total_lines)` from `truncation[key]` per contract §3.2.
fn extract_truncation(obj: Option<&Map<String, Value>>, key: &str) -> Option<(u64, u64)> {
    let t_entry = obj?.get("truncation")?.as_object()?.get(key)?.as_object()?;
    let kept = t_entry.get("kept_lines")?.as_u64()?;
    let total = t_entry.get("total_lines")?.as_u64()?;
    Some((kept, total))
}

fn is_repo_ignored(meta: Option<&Map<String, Value>>) -> bool {
    meta.is_some_and(|rm| is_truthy(rm.get("ignored")) || is_truthy(rm.get("rosindex_ignore")))
}

fn extract_string_map(obj: &Map<String, Value>, field: &str) -> BTreeMap<String, String> {
    let mut out = BTreeMap::new();
    if let Some(map) = obj.get(field).and_then(Value::as_object) {
        for (k, v) in map {
            if let Some(s) = v.as_str() {
                out.insert(k.clone(), s.to_string());
            }
        }
    }
    out
}

fn extract_launch_summary_map(obj: &Map<String, Value>) -> BTreeMap<String, LaunchSummaryMeta> {
    let mut out = BTreeMap::new();
    if let Some(map) = obj.get("launch_summaries").and_then(Value::as_object) {
        for (k, v) in map {
            if let Some(sobj) = v.as_object()
                && let Ok(raw_json) = serde_json::to_string(v)
            {
                out.insert(
                    k.clone(),
                    LaunchSummaryMeta {
                        format: json_str(sobj, "format"),
                        arg_count: sobj
                            .get("args")
                            .and_then(Value::as_array)
                            .map_or(0, Vec::len),
                        node_count: sobj
                            .get("nodes")
                            .and_then(Value::as_array)
                            .map_or(0, Vec::len),
                        include_count: sobj
                            .get("includes")
                            .and_then(Value::as_array)
                            .map_or(0, Vec::len),
                        raw_json,
                    },
                );
            }
        }
    }
    out
}

/// Extract `(platforms, installers, description, resolved_package_names)` from a rosdep `resolved` object per §3.6.
fn extract_rosdep_summary(
    resolved_val: Option<&Value>,
) -> (Vec<String>, Vec<String>, Option<String>, Vec<String>) {
    let Some(resolved) = resolved_val.and_then(Value::as_object) else {
        return (Vec::new(), Vec::new(), None, Vec::new());
    };

    let mut platforms: Vec<String> = resolved.keys().cloned().collect();
    platforms.sort();

    let mut installers_set: BTreeSet<String> = BTreeSet::new();
    let mut pkg_names_set: BTreeSet<String> = BTreeSet::new();
    for vers_val in resolved.values() {
        let Some(vers) = vers_val.as_object() else {
            continue;
        };
        for insts_val in vers.values() {
            let Some(insts) = insts_val.as_object() else {
                continue;
            };
            for (inst_k, spec_val) in insts {
                installers_set.insert(inst_k.clone());
                if let Some(pkgs) = spec_val
                    .as_object()
                    .and_then(|s| s.get("packages"))
                    .and_then(Value::as_object)
                {
                    for pkg_k in pkgs.keys() {
                        pkg_names_set.insert(pkg_k.clone());
                    }
                }
            }
        }
    }

    // Priority OS order: debian -> ubuntu -> remaining OSes sorted alphabetically (§3.6)
    let mut ordered_os: Vec<&str> = Vec::with_capacity(platforms.len());
    for preferred in ["debian", "ubuntu"] {
        if resolved.contains_key(preferred) {
            ordered_os.push(preferred);
        }
    }
    for os in &platforms {
        if os != "debian" && os != "ubuntu" {
            ordered_os.push(os.as_str());
        }
    }

    let mut description: Option<String> = None;
    'outer: for os_name in ordered_os {
        let Some(vers) = resolved.get(os_name).and_then(Value::as_object) else {
            continue;
        };
        let mut ver_keys: Vec<&String> = vers.keys().collect();
        ver_keys.sort();
        for ver_k in ver_keys {
            let Some(insts) = vers.get(ver_k).and_then(Value::as_object) else {
                continue;
            };
            let mut inst_keys: Vec<&String> = insts.keys().collect();
            inst_keys.sort();
            for inst_k in inst_keys {
                let Some(pkgs) = insts
                    .get(inst_k)
                    .and_then(Value::as_object)
                    .and_then(|s| s.get("packages"))
                    .and_then(Value::as_object)
                else {
                    continue;
                };
                let mut pkg_keys: Vec<&String> = pkgs.keys().collect();
                pkg_keys.sort();
                for pkg_k in pkg_keys {
                    if let Some(desc) = pkgs
                        .get(pkg_k)
                        .and_then(Value::as_object)
                        .and_then(|m| m.get("description"))
                        .and_then(Value::as_str)
                        .map(str::trim)
                        .filter(|s| !s.is_empty())
                    {
                        description = Some(desc.to_string());
                        break 'outer;
                    }
                }
            }
        }
    }

    (
        platforms,
        installers_set.into_iter().collect(),
        description,
        pkg_names_set.into_iter().collect(),
    )
}

fn extract_config_summary(config_obj: &Map<String, Value>) -> ConfigSummary {
    let fallback_src_to_doc = config_obj
        .get("fallback_src_to_doc")
        .and_then(Value::as_bool)
        .unwrap_or(false);

    let rosdep_enabled = match config_obj.get("rosdep") {
        Some(Value::Bool(b)) => *b,
        Some(Value::Object(o)) => o.get("enabled").and_then(Value::as_bool).unwrap_or(false),
        _ => false,
    };

    let enabled_keys = |section: &str| -> Vec<String> {
        let mut keys: Vec<String> = config_obj
            .get(section)
            .and_then(Value::as_object)
            .map(|m| {
                m.iter()
                    .filter(|(_, opt)| {
                        opt.as_object()
                            .and_then(|o| o.get("enabled"))
                            .and_then(Value::as_bool)
                            .unwrap_or(false)
                    })
                    .map(|(k, _)| k.clone())
                    .collect()
            })
            .unwrap_or_default();
        keys.sort();
        keys
    };

    ConfigSummary {
        fallback_src_to_doc,
        rosdep_enabled,
        enabled_release_resources: enabled_keys("release_package_resources"),
        enabled_source_resources: enabled_keys("source_package_resources"),
        enabled_source_metadata: enabled_keys("source_repo_metadata"),
    }
}

fn extract_release_platforms(raw_plats: Option<&Value>) -> BTreeMap<String, Vec<String>> {
    let mut release_platforms: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    if let Some(rp) = raw_plats.and_then(Value::as_object) {
        for (os, versions) in rp {
            let set = release_platforms.entry(os.clone()).or_default();
            if let Some(arr) = versions.as_array() {
                for v in arr {
                    if let Some(s) = v.as_str() {
                        set.insert(s.to_string());
                    }
                }
            }
        }
    }
    release_platforms
        .into_iter()
        .map(|(k, set)| (k, set.into_iter().collect()))
        .collect()
}

fn release_package_list(rel_spec: &Map<String, Value>, repo_name: &str) -> Vec<String> {
    let list = json_string_vec(rel_spec, "packages").unwrap_or_default();
    if list.is_empty() {
        vec![repo_name.to_string()]
    } else {
        list
    }
}

fn extract_status_override(
    status_per_package: Option<&Map<String, Value>>,
    pkg_name: &str,
) -> Option<PackageStatusOverride> {
    let obj = status_per_package?.get(pkg_name)?.as_object()?;
    let status = json_str(obj, "status");
    let status_description = json_str(obj, "status_description");
    if status.is_none() && status_description.is_none() {
        None
    } else {
        Some(PackageStatusOverride {
            status,
            status_description,
        })
    }
}

fn json_str(obj: &Map<String, Value>, key: &str) -> Option<String> {
    obj.get(key)
        .and_then(Value::as_str)
        .map(ToString::to_string)
}

fn json_nonempty_str(obj: &Map<String, Value>, key: &str) -> Option<String> {
    obj.get(key)
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .map(ToString::to_string)
}

fn json_string_vec(obj: &Map<String, Value>, key: &str) -> Option<Vec<String>> {
    let arr = obj.get(key)?.as_array()?;
    Some(
        arr.iter()
            .filter_map(|v| v.as_str().map(ToString::to_string))
            .collect(),
    )
}

fn is_truthy(val: Option<&Value>) -> bool {
    match val {
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_i64().is_some_and(|i| i != 0),
        Some(Value::String(s)) => !s.is_empty() && !s.eq_ignore_ascii_case("false"),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
        _ => false,
    }
}

pub fn utc_now_rfc3339() -> String {
    Utc::now().format("%Y-%m-%dT%H:%M:%SZ").to_string()
}
