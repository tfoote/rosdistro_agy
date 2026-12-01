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

use crate::model::{
    CORE_TIER_PRIORITY, CatalogSnapshot, ConfigSummary, DistroCatalog, FailedRepoInfo,
    FlatInterfaceRecord, InterfaceEntry, PackageDependencies, PackageDocContents,
    PackageDocsSummary, PackageInterfaces, PackageLinks, PackageRecord, PackageStatusOverride,
    RepoLinks, RepoMetadataSnapshot, RepoRecord,
};
use crate::package_xml::{ConditionContext, parse_package_xml};
use crate::schema::CacheSchemaValidator;
use crate::urls::{
    derive_extended_cache_url, expand_release_tag, file_urls, is_doc_truncated, looks_like_rst,
    short_interface_name, synthesize_urls,
};
use crate::yaml_parse::parse_yaml_bytes_to_json;

const ROS1_DISTROS: &[&str] = &[
    "noetic",
    "melodic",
    "kinetic",
    "lunar",
    "indigo",
    "jade",
    "hydro",
    "groovy",
    "fuerte",
    "electric",
    "diamondback",
    "cturtle",
    "boxturtle",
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

#[derive(Debug, Clone)]
pub struct DistroMeta {
    pub name: String,
    pub distribution_type: String,
    pub distribution_status: Option<String>,
    pub python_version: Option<u32>,
}

impl DistroMeta {
    pub fn inferred_from_name(distro: &str) -> Self {
        let dist_type = if ROS1_DISTROS.contains(&distro) {
            "ros1"
        } else {
            "ros2"
        };
        Self {
            name: distro.to_string(),
            distribution_type: dist_type.to_string(),
            distribution_status: None,
            python_version: Some(3),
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

    /// Validate all discovered targets without building full search indexes (`--validate-only`).
    pub async fn validate_all(&mut self, validator: &CacheSchemaValidator) -> Result<Vec<String>> {
        let targets = self.resolve_targets_fresh().await?;
        if targets.is_empty() {
            bail!("no V3 extended cache files discovered");
        }
        let mut validated = Vec::with_capacity(targets.len());
        for target in &targets {
            let bytes = self.fetch_bytes_unconditional(&target.location).await?;
            let label = format!("distro '{}' ({})", target.meta.name, target.location.display_label());
            let json_val = parse_yaml_bytes_to_json(&bytes, &label)?;
            validator.validate(&json_val, &label)?;
            validated.push(label);
        }
        Ok(validated)
    }

    /// Perform conditional refresh (HTTP `If-None-Match` / `If-Modified-Since` or local mtime + SHA-256).
    /// On ANY error (network, YAML, or Draft 2020-12 validation), internal cached state is untouched
    /// so the caller can continue serving the last known-good snapshot.
    pub async fn refresh(
        &mut self,
        validator: &CacheSchemaValidator,
        force: bool,
    ) -> Result<RefreshOutcome> {
        let loaded_at = utc_now_rfc3339();
        let (targets, new_index_http_cond, new_index_local_state, index_changed) =
            self.resolve_targets_conditional(force).await?;

        if targets.is_empty() {
            bail!("no V3 extended cache targets resolved");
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
            let label = format!("distro '{distro}' ({})", target.location.display_label());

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
                                // Should not happen, fallback to unconditional fetch
                                let bytes = self.fetch_bytes_unconditional(&target.location).await?;
                                let json_val = parse_yaml_bytes_to_json(&bytes, &label)?;
                                validator.validate(&json_val, &label)?;
                                let catalog = build_distro_catalog(
                                    &json_val,
                                    &target.meta,
                                    &loaded_at,
                                )?;
                                next_distros.insert(distro.clone(), catalog);
                                any_changed = true;
                            }
                        }
                        HttpFetchResult::Modified {
                            bytes,
                            etag,
                            last_modified,
                        } => {
                            let json_val = parse_yaml_bytes_to_json(&bytes, &label)?;
                            validator.validate(&json_val, &label)?;
                            let catalog =
                                build_distro_catalog(&json_val, &target.meta, &loaded_at)?;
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
                                let mtime = std::fs::metadata(path).ok().and_then(|m| m.modified().ok());
                                let json_val = parse_yaml_bytes_to_json(&bytes, &label)?;
                                validator.validate(&json_val, &label)?;
                                let catalog =
                                    build_distro_catalog(&json_val, &target.meta, &loaded_at)?;
                                next_distros.insert(distro.clone(), catalog);
                                next_local_state.insert(
                                    distro.clone(),
                                    LocalFileState {
                                        path: path.clone(),
                                        mtime,
                                        sha256: sha,
                                    },
                                );
                                any_changed = true;
                            }
                        }
                        LocalFetchResult::Modified { bytes, mtime, sha256 } => {
                            let json_val = parse_yaml_bytes_to_json(&bytes, &label)?;
                            validator.validate(&json_val, &label)?;
                            let catalog =
                                build_distro_catalog(&json_val, &target.meta, &loaded_at)?;
                            next_distros.insert(distro.clone(), catalog);
                            next_local_state.insert(
                                distro.clone(),
                                LocalFileState {
                                    path: path.clone(),
                                    mtime,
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
                            LocalFetchResult::Modified { bytes, mtime, sha256 } => {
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
        sha256: [u8; 32],
    },
}

fn sha256_bytes(bytes: &[u8]) -> [u8; 32] {
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    let out = hasher.finalize();
    let mut arr = [0u8; 32];
    arr.copy_from_slice(&out);
    arr
}

fn read_local_conditional(
    path: &Path,
    prev: Option<&LocalFileState>,
) -> Result<LocalFetchResult> {
    let meta = std::fs::metadata(path)
        .with_context(|| format!("failed to stat local file {}", path.display()))?;
    let mtime = meta.modified().ok();
    if let Some(p) = prev
        && p.path == path
        && p.mtime.is_some()
        && p.mtime == mtime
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
        sha256,
    })
}

/// Validate standalone positional cache files (`--validate-only [CACHE_FILES...]`).
pub fn validate_local_files(
    files: &[PathBuf],
    validator: &CacheSchemaValidator,
) -> Result<Vec<String>> {
    let mut validated = Vec::with_capacity(files.len());
    for file in files {
        let bytes = std::fs::read(file)
            .with_context(|| format!("failed to read cache file {}", file.display()))?;
        let label = file.display().to_string();
        let val = parse_yaml_bytes_to_json(&bytes, &label)?;
        validator.validate(&val, &label)?;
        validated.push(label);
    }
    Ok(validated)
}

/// Scan `--cache-dir` for `<distro>-extended-cache.yaml` and `.yaml.gz`,
/// deduplicating per distro (preferring `.yaml` over `.yaml.gz`) per contract §1.2.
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

    // Track (path, is_uncompressed_yaml) per distro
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

        if let Some(distro) = fname.strip_suffix("-extended-cache.yaml") {
            if !distro.is_empty() {
                // Uncompressed .yaml always wins over .yaml.gz
                discovered.insert(distro.to_string(), (path, true));
            }
        } else if let Some(distro) = fname.strip_suffix("-extended-cache.yaml.gz")
            && !distro.is_empty()
        {
            discovered
                .entry(distro.to_string())
                .or_insert((path, false));
        }
    }

    if discovered.is_empty() {
        bail!(
            "no '<distro>-extended-cache.yaml(.gz)' files found in {}",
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
                meta: DistroMeta::inferred_from_name(&name),
                location: CacheLocation::LocalFile(path),
            }
        })
        .collect())
}

fn parse_index_location(index_url: &str) -> Result<CacheLocation> {
    if index_url.starts_with("http://") || index_url.starts_with("https://") {
        Ok(CacheLocation::HttpUrl(index_url.to_string()))
    } else if let Some(stripped) = index_url.strip_prefix("file://") {
        let parsed = Url::parse(index_url)
            .with_context(|| format!("invalid file:// URL: {index_url}"))?;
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

/// Parse `index-v4.yaml` (or v2/v3 index) and resolve target extended cache URLs per §1.2.
pub fn parse_index_targets(
    raw_bytes: &[u8],
    index_url: &str,
    distros_filter: Option<&str>,
) -> Result<Vec<ResolvedCacheTarget>> {
    let idx_val = parse_yaml_bytes_to_json(raw_bytes, index_url)?;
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
            .ok_or_else(|| anyhow!("distribution '{name}' entry in {index_url} is not an object"))?;

        let raw_cache_url = if let Some(ext) = entry
            .get("extended_distribution_cache")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
        {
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
        let distribution_type = entry
            .get("distribution_type")
            .and_then(Value::as_str)
            .map(ToString::to_string)
            .unwrap_or_else(|| DistroMeta::inferred_from_name(&name).distribution_type);
        let distribution_status = entry
            .get("distribution_status")
            .and_then(Value::as_str)
            .map(ToString::to_string);
        let python_version = entry
            .get("python_version")
            .and_then(Value::as_u64)
            .map(|v| v as u32)
            .or(Some(3));

        targets.push(ResolvedCacheTarget {
            meta: DistroMeta {
                name,
                distribution_type,
                distribution_status,
                python_version,
            },
            location,
        });
    }

    Ok(targets)
}

/// Build a complete, immutable `DistroCatalog` from an already Draft 2020-12-validated V3 cache JSON object.
pub fn build_distro_catalog(
    cache_json: &Value,
    meta: &DistroMeta,
    loaded_at: &str,
) -> Result<DistroCatalog> {
    let root = cache_json
        .as_object()
        .ok_or_else(|| anyhow!("validated V3 cache root must be an object"))?;

    let distro_name = root
        .get("name")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .unwrap_or(&meta.name)
        .to_string();

    let config_obj = root
        .get("config")
        .and_then(Value::as_object)
        .ok_or_else(|| anyhow!("validated V3 cache missing 'config' object"))?;
    let config_summary = extract_config_summary(config_obj);

    let (release_platforms, repositories) = extract_distribution_file(
        root.get("distribution_file")
            .ok_or_else(|| anyhow!("validated V3 cache missing 'distribution_file'"))?,
    );

    let release_resources = root
        .get("release_resources")
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();

    let source_repo_resources = root
        .get("source_repo_resources")
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();

    let failed_source_repos = root
        .get("failed_source_repos")
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();

    let mut failed_map: BTreeMap<String, FailedRepoInfo> = BTreeMap::new();
    for (repo_name, fval) in &failed_source_repos {
        if let Some(fobj) = fval.as_object() {
            failed_map.insert(
                repo_name.clone(),
                FailedRepoInfo {
                    url: json_str(fobj, "url").unwrap_or_default(),
                    version: json_str(fobj, "version"),
                    failed_at: json_str(fobj, "failed_at").unwrap_or_default(),
                    permanent: fobj.get("permanent").and_then(Value::as_bool),
                    error: json_str(fobj, "error"),
                },
            );
        }
    }

    let cond_ctx = ConditionContext::new(
        &distro_name,
        &meta.distribution_type,
        meta.python_version,
    );

    let mut max_last_update_time: Option<String> = None;
    for r_val in source_repo_resources.values() {
        if let Some(lut) = r_val
            .as_object()
            .and_then(|o| json_str(o, "_last_update_time"))
            && max_last_update_time
                .as_ref()
                .is_none_or(|cur| lut.as_str() > cur.as_str())
        {
            max_last_update_time = Some(lut);
        }
    }
    let last_updated = max_last_update_time.unwrap_or_else(|| loaded_at.to_string());

    let mut raw_pkg_builders: BTreeMap<String, RawPackageDraft> = BTreeMap::new();
    let mut repo_map: BTreeMap<String, RepoRecord> = BTreeMap::new();

    // Sort repository keys deterministically
    let mut repo_names: Vec<String> = repositories.keys().cloned().collect();
    repo_names.sort();

    for repo_name in repo_names {
        let Some(r_spec) = repositories.get(&repo_name).and_then(Value::as_object) else {
            continue;
        };

        let src_spec = r_spec.get("source").and_then(Value::as_object);
        let doc_spec = r_spec.get("doc").and_then(Value::as_object);
        let rel_spec = r_spec.get("release").and_then(Value::as_object);

        let released = rel_spec.is_some();
        let release_version = rel_spec.and_then(|r| json_str(r, "version"));

        // Priority: source -> doc (when fallback_src_to_doc or doc present) -> release (§3.1)
        let (active_spec, is_src_or_doc) = if let Some(s) = src_spec {
            (Some(s), true)
        } else if let Some(d) = doc_spec.filter(|_| config_summary.fallback_src_to_doc || rel_spec.is_none()) {
            (Some(d), true)
        } else if let Some(r) = rel_spec {
            (Some(r), false)
        } else if let Some(d) = doc_spec {
            (Some(d), true)
        } else {
            (None, false)
        };

        let uri = active_spec
            .and_then(|s| json_str(s, "url"))
            .unwrap_or_default();
        let vcs_type = active_spec
            .and_then(|s| json_str(s, "type"))
            .unwrap_or_else(|| "git".to_string());
        let repo_status = json_str(r_spec, "status");
        let repo_status_desc = json_str(r_spec, "status_description");
        let status_per_package = r_spec.get("status_per_package").and_then(Value::as_object);

        let r_cache = source_repo_resources
            .get(&repo_name)
            .and_then(Value::as_object);

        let ignored = r_cache.is_some_and(|rc| {
            is_truthy(rc.get("_ignored")) || is_truthy(rc.get("_rosindex_ignore"))
        });

        let git_ref = r_cache.and_then(|rc| json_str(rc, "_ref"));
        let stars = r_cache
            .and_then(|rc| rc.get("_stars"))
            .and_then(Value::as_u64);
        let tags = r_cache
            .and_then(|rc| json_string_vec(rc, "_tags"))
            .unwrap_or_default();
        let repo_desc = r_cache.and_then(|rc| json_str(rc, "_description"));
        let last_commit_time = r_cache.and_then(|rc| json_str(rc, "_last_commit_time"));
        let last_update_time = r_cache.and_then(|rc| json_str(rc, "_last_update_time"));
        let repo_readme = r_cache.and_then(|rc| json_nonempty_str(rc, "_readme"));
        let repo_contributing = r_cache.and_then(|rc| json_nonempty_str(rc, "_contributing"));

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
                _ => release_version.clone().unwrap_or_else(|| "HEAD".to_string()),
            }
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
            &meta.distribution_type,
        );

        let mut pkg_names_here: Vec<String> = Vec::new();

        if !ignored {
            // Collect non-underscore entries from source_repo_resources[repo_name]
            let mut src_pkg_entries: Vec<(&str, &Map<String, Value>)> = Vec::new();
            if let Some(rc) = r_cache {
                for (k, v) in rc {
                    if !k.starts_with('_')
                        && let Some(pobj) = v.as_object()
                    {
                        src_pkg_entries.push((k.as_str(), pobj));
                    }
                }
                src_pkg_entries.sort_by_key(|(k, _)| *k);
            }

            if !src_pkg_entries.is_empty() {
                for (entry_key, p_data) in src_pkg_entries {
                    let r_p_by_key = release_resources.get(entry_key).and_then(Value::as_object);
                    let mut pkg_xml = match json_nonempty_str(p_data, "package.xml")
                        .or_else(|| r_p_by_key.and_then(|r| json_nonempty_str(r, "package.xml")))
                    {
                        Some(xml) => xml,
                        None => continue,
                    };

                    if pkg_xml.contains(":{version}") {
                        let repl = release_version
                            .as_deref()
                            .map(|rv| rv.split('-').next().unwrap_or("0.0.0"))
                            .unwrap_or("0.0.0");
                        pkg_xml = pkg_xml.replace(":{version}", repl);
                    }

                    let parsed = parse_package_xml(&pkg_xml, &cond_ctx).with_context(|| {
                        format!(
                            "failed to parse package.xml for repo '{repo_name}' entry '{entry_key}' in distro '{distro_name}'"
                        )
                    })?;
                    let pkg_name = parsed.name.clone();

                    let r_p = release_resources
                        .get(&pkg_name)
                        .and_then(Value::as_object)
                        .or(r_p_by_key);

                    let package_path = match json_str(p_data, "package_path") {
                        Some(pp) => pp,
                        None if entry_key.is_empty() || entry_key == pkg_name => String::new(),
                        None => entry_key.to_string(),
                    };

                    let (readme, readme_source) =
                        if let Some(s) = json_nonempty_str(p_data, "README.md") {
                            (Some(s), Some("package".to_string()))
                        } else if let Some(s) =
                            r_p.and_then(|r| json_nonempty_str(r, "README.md"))
                        {
                            (Some(s), Some("release".to_string()))
                        } else if (package_path.is_empty() || package_path == ".")
                            && repo_readme.is_some()
                        {
                            (repo_readme.clone(), Some("repo_root".to_string()))
                        } else {
                            (None, None)
                        };

                    let (changelog, changelog_source) =
                        if let Some(s) = json_nonempty_str(p_data, "CHANGELOG.rst") {
                            (Some(s), Some("package".to_string()))
                        } else if let Some(s) =
                            r_p.and_then(|r| json_nonempty_str(r, "CHANGELOG.rst"))
                        {
                            (Some(s), Some("release".to_string()))
                        } else {
                            (None, None)
                        };

                    let launch_files =
                        pick_nonempty_vec(p_data, r_p, "launch_files");
                    let msg_files = pick_nonempty_vec(p_data, r_p, "msg_files");
                    let srv_files = pick_nonempty_vec(p_data, r_p, "srv_files");
                    let action_files = pick_nonempty_vec(p_data, r_p, "action_files");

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
                            changelog,
                            changelog_source,
                            contributing: repo_contributing.clone(),
                            launch_files,
                            msg_files,
                            srv_files,
                            action_files,
                            uri: uri.clone(),
                            vcs_type: vcs_type.clone(),
                            browse_ref: version.clone(),
                            raw_ref: raw_ref_repo.to_string(),
                            git_ref: git_ref.clone(),
                            released,
                            release_version: release_version.clone(),
                            repo_status: repo_status.clone(),
                            stars,
                            tags: tags.clone(),
                            repo_desc: repo_desc.clone(),
                            last_commit_time: last_commit_time.clone(),
                            status_override,
                        },
                    );
                }
            } else if let Some(rel) = rel_spec {
                // Release-only fallback (§3.1)
                let mut rel_pkgs = release_package_list(rel, &repo_name);
                let single_pkg = rel_pkgs.len() == 1;
                rel_pkgs.sort();
                let tag_tpl = rel
                    .get("tags")
                    .and_then(Value::as_object)
                    .and_then(|t| json_str(t, "release"));

                for p_name in rel_pkgs {
                    let Some(r_p) = release_resources.get(&p_name).and_then(Value::as_object)
                    else {
                        continue;
                    };
                    let Some(mut pkg_xml) = json_nonempty_str(r_p, "package.xml") else {
                        continue;
                    };
                    if pkg_xml.contains(":{version}") {
                        let repl = release_version
                            .as_deref()
                            .map(|rv| rv.split('-').next().unwrap_or("0.0.0"))
                            .unwrap_or("0.0.0");
                        pkg_xml = pkg_xml.replace(":{version}", repl);
                    }

                    let parsed = parse_package_xml(&pkg_xml, &cond_ctx).with_context(|| {
                        format!(
                            "failed to parse release package.xml for '{p_name}' in distro '{distro_name}'"
                        )
                    })?;
                    let canonical_name = parsed.name.clone();
                    let package_path = if single_pkg {
                        String::new()
                    } else {
                        p_name.clone()
                    };
                    let b_ref = match (tag_tpl.as_deref(), release_version.as_deref()) {
                        (Some(tpl), Some(rv)) => expand_release_tag(tpl, &p_name, rv),
                        _ => version.clone(),
                    };

                    let readme = json_nonempty_str(r_p, "README.md");
                    let readme_source = readme.as_ref().map(|_| "release".to_string());
                    let changelog = json_nonempty_str(r_p, "CHANGELOG.rst");
                    let changelog_source = changelog.as_ref().map(|_| "release".to_string());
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
                            changelog,
                            changelog_source,
                            contributing: None,
                            launch_files: json_string_vec(r_p, "launch_files").unwrap_or_default(),
                            msg_files: json_string_vec(r_p, "msg_files").unwrap_or_default(),
                            srv_files: json_string_vec(r_p, "srv_files").unwrap_or_default(),
                            action_files: json_string_vec(r_p, "action_files").unwrap_or_default(),
                            uri: uri.clone(),
                            vcs_type: vcs_type.clone(),
                            browse_ref: b_ref.clone(),
                            raw_ref: b_ref,
                            git_ref: None,
                            released: true,
                            release_version: release_version.clone(),
                            repo_status: repo_status.clone(),
                            stars: None,
                            tags: Vec::new(),
                            repo_desc: None,
                            last_commit_time: None,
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
                failed_info: failed_map.get(&repo_name).cloned(),
                links: RepoLinks {
                    browse_uri: repo_urls.repo_browse_uri,
                    raw_uri: repo_urls.repo_raw_uri,
                },
            },
        );
    }

    // Also include any repos present ONLY in `failed_source_repos` (§4.8)
    for (repo_name, finfo) in &failed_map {
        if !repo_map.contains_key(repo_name) {
            let ver = finfo
                .version
                .clone()
                .unwrap_or_else(|| "HEAD".to_string());
            let urls = synthesize_urls(
                &finfo.url,
                &ver,
                &ver,
                "",
                &distro_name,
                "",
                &meta.distribution_type,
            );
            repo_map.insert(
                repo_name.clone(),
                RepoRecord {
                    distro: distro_name.clone(),
                    name: repo_name.clone(),
                    uri: finfo.url.clone(),
                    vcs_type: "git".to_string(),
                    version: ver,
                    git_ref: None,
                    released: false,
                    status: None,
                    status_description: None,
                    stars: None,
                    tags: Vec::new(),
                    description: None,
                    last_commit_time: None,
                    last_update_time: None,
                    packages: Vec::new(),
                    has_readme: false,
                    has_contributing: false,
                    readme_text: None,
                    failed_info: Some(finfo.clone()),
                    links: RepoLinks {
                        browse_uri: urls.repo_browse_uri,
                        raw_uri: urls.repo_raw_uri,
                    },
                },
            );
        }
    }

    // Build PackageRecords, partitioning dependencies into `ros` vs `system` (§3.2)
    let all_pkg_names: BTreeSet<String> = raw_pkg_builders.keys().cloned().collect();
    let mut packages: Vec<PackageRecord> = Vec::with_capacity(raw_pkg_builders.len());
    let mut package_index: BTreeMap<String, usize> = BTreeMap::new();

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
            &meta.distribution_type,
        );

        let build_ifaces = |kind: &str, paths: &[String]| -> Vec<InterfaceEntry> {
            paths
                .iter()
                .map(|p| {
                    let (b_uri, r_uri) = file_urls(
                        &urls.pkg_browse_uri,
                        urls.pkg_raw_uri.as_deref(),
                        urls.supports_subpaths,
                        p,
                    );
                    InterfaceEntry {
                        path: p.clone(),
                        name: short_interface_name(kind, p),
                        browse_uri: b_uri,
                        raw_uri: r_uri,
                    }
                })
                .collect()
        };

        let msg_entries = build_ifaces("msg", &draft.msg_files);
        let srv_entries = build_ifaces("srv", &draft.srv_files);
        let action_entries = build_ifaces("action", &draft.action_files);
        let launch_entries = build_ifaces("launch", &draft.launch_files);

        // Doc URL synthesis per §3.4
        let (readme_browse_uri, readme_raw_uri) = match (&draft.readme, draft.readme_source.as_deref())
        {
            (Some(content), Some("repo_root")) => {
                let fname = if looks_like_rst(content) {
                    "README.rst"
                } else {
                    "README.md"
                };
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
                let fname = if looks_like_rst(content) {
                    "CONTRIBUTING.rst"
                } else {
                    "CONTRIBUTING.md"
                };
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
            readme_truncated: is_doc_truncated(draft.readme.as_deref()),
            readme_source: draft.readme_source,
            has_changelog: draft.changelog.is_some(),
            changelog_truncated: is_doc_truncated(draft.changelog.as_deref()),
            has_contributing: draft.contributing.is_some(),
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
            core_tier: None,
            plugins: draft.parsed.plugins,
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

    // Reverse dependencies (§3.3)
    let mut rev_deps: Vec<Vec<String>> = vec![Vec::new(); packages.len()];
    for pkg in &packages {
        for dep in &pkg.dependencies.ros {
            if let Some(&dep_idx) = package_index.get(dep) {
                rev_deps[dep_idx].push(pkg.name.clone());
            }
        }
    }
    for (idx, mut dependants) in rev_deps.into_iter().enumerate() {
        dependants.sort();
        dependants.dedup();
        packages[idx].dependants_count = dependants.len();
        packages[idx].dependants = dependants;
    }

    // `core_tier` BFS in exact priority order (§3.3)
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

    // Flatten interfaces for O(1) lookup by index
    let mut interfaces = Vec::new();
    for pkg in &packages {
        for (kind, entries) in [
            ("msg", &pkg.interfaces.msg_files),
            ("srv", &pkg.interfaces.srv_files),
            ("action", &pkg.interfaces.action_files),
            ("launch", &pkg.interfaces.launch_files),
        ] {
            for e in entries {
                interfaces.push(FlatInterfaceRecord {
                    package: pkg.name.clone(),
                    repo: pkg.repo.clone(),
                    kind: kind.to_string(),
                    name: e.name.clone(),
                    path: e.path.clone(),
                    browse_uri: e.browse_uri.clone(),
                    raw_uri: e.raw_uri.clone(),
                    pkg_released: pkg.released,
                    pkg_deprecated: pkg.is_deprecated,
                });
            }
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
        distribution_type: meta.distribution_type.clone(),
        distribution_status: meta.distribution_status.clone(),
        python_version: meta.python_version,
        release_platforms,
        config_summary,
        last_updated,
        failed_repo_count: failed_map.len(),
        packages,
        package_index,
        repos,
        repo_index,
        interfaces,
    })
}

struct RawPackageDraft {
    parsed: crate::package_xml::ParsedPackageXml,
    repo_name: String,
    package_path: String,
    readme: Option<String>,
    readme_source: Option<String>,
    changelog: Option<String>,
    changelog_source: Option<String>,
    contributing: Option<String>,
    launch_files: Vec<String>,
    msg_files: Vec<String>,
    srv_files: Vec<String>,
    action_files: Vec<String>,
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

fn extract_config_summary(config_obj: &Map<String, Value>) -> ConfigSummary {
    let fallback_src_to_doc = config_obj
        .get("fallback_src_to_doc")
        .and_then(Value::as_bool)
        .unwrap_or(false);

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
        enabled_release_resources: enabled_keys("release_package_resources"),
        enabled_source_resources: enabled_keys("source_package_resources"),
        enabled_source_metadata: enabled_keys("source_repo_metadata"),
    }
}

fn extract_distribution_file(
    dist_file: &Value,
) -> (BTreeMap<String, Vec<String>>, BTreeMap<String, Value>) {
    let mut release_platforms: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    let mut repositories: BTreeMap<String, Value> = BTreeMap::new();

    let items: Vec<&Value> = match dist_file {
        Value::Object(_) => vec![dist_file],
        Value::Array(arr) => arr.iter().collect(),
        _ => Vec::new(),
    };

    for item in items {
        let Some(obj) = item.as_object() else {
            continue;
        };
        if let Some(rp) = obj.get("release_platforms").and_then(Value::as_object) {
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
        if let Some(repos) = obj.get("repositories").and_then(Value::as_object) {
            for (name, spec) in repos {
                repositories.insert(name.clone(), spec.clone());
            }
        }
    }

    let platforms = release_platforms
        .into_iter()
        .map(|(k, set)| (k, set.into_iter().collect()))
        .collect();
    (platforms, repositories)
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
    let obj = status_per_package?
        .get(pkg_name)?
        .as_object()?;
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
    obj.get(key).and_then(Value::as_str).map(ToString::to_string)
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

fn pick_nonempty_vec(
    primary: &Map<String, Value>,
    fallback: Option<&Map<String, Value>>,
    key: &str,
) -> Vec<String> {
    if let Some(v) = json_string_vec(primary, key)
        && !v.is_empty()
    {
        return v;
    }
    if let Some(fb) = fallback
        && let Some(v) = json_string_vec(fb, key)
        && !v.is_empty()
    {
        return v;
    }
    Vec::new()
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
