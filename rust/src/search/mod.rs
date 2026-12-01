pub mod tantivy_backend;
pub mod tokenizer;

use chrono::{DateTime, Utc};

use crate::model::{DistroCatalog, FlatInterfaceRecord, PackageRecord, RepoRecord};

#[derive(Debug, Clone, Default)]
pub struct PackageSearchFilter {
    pub query: String,
    pub released_only: bool,
    pub build_type: Option<String>,
    pub license: Option<String>,
    pub maintainer: Option<String>,
    pub tag: Option<String>,
    pub core_tier: Option<String>,
    pub has_msgs: Option<bool>,
    pub has_srvs: Option<bool>,
    pub has_actions: Option<bool>,
    pub has_launch: Option<bool>,
    pub exclude_deprecated: bool,
    pub limit: usize,
    pub offset: usize,
}

#[derive(Debug, Clone)]
pub struct ScoredPackageHit {
    pub package_idx: usize,
    pub score: f64,
}

#[derive(Debug, Clone)]
pub struct PackageSearchResult {
    pub total_matches: usize,
    pub hits: Vec<ScoredPackageHit>,
}

#[derive(Debug, Clone, Default)]
pub struct InterfaceSearchQuery {
    pub query: String,
    pub kind: Option<String>,
    pub limit: usize,
    pub offset: usize,
}

#[derive(Debug, Clone)]
pub struct ScoredInterfaceHit {
    pub interface_idx: usize,
    pub score: f64,
}

#[derive(Debug, Clone)]
pub struct InterfaceSearchResult {
    pub total_matches: usize,
    pub hits: Vec<ScoredInterfaceHit>,
}

#[derive(Debug, Clone, Default)]
pub struct RepoSearchFilter {
    pub query: String,
    pub tag: Option<String>,
    pub status: Option<String>,
    pub released_only: bool,
    pub limit: usize,
    pub offset: usize,
}

#[derive(Debug, Clone)]
pub struct ScoredRepoHit {
    pub repo_idx: usize,
    pub score: f64,
}

#[derive(Debug, Clone)]
pub struct RepoSearchResult {
    pub total_matches: usize,
    pub hits: Vec<ScoredRepoHit>,
}

/// Clean search abstraction enabling future hybrid BM25 + local embedding (RRF) backends
/// without changing MCP tool handlers or catalog snapshot types.
pub trait SearchBackend: Send + Sync {
    fn search_packages(
        &self,
        distro: &DistroCatalog,
        filter: &PackageSearchFilter,
    ) -> PackageSearchResult;

    fn search_interfaces(
        &self,
        distro: &DistroCatalog,
        query: &InterfaceSearchQuery,
    ) -> InterfaceSearchResult;

    fn search_repos(
        &self,
        distro: &DistroCatalog,
        filter: &RepoSearchFilter,
    ) -> RepoSearchResult;
}

/// Check structured package filters per contract §4.2.
pub fn package_matches_filter(pkg: &PackageRecord, f: &PackageSearchFilter) -> bool {
    if f.released_only && !pkg.released {
        return false;
    }
    if f.exclude_deprecated && pkg.is_deprecated {
        return false;
    }
    if let Some(bt) = f.build_type.as_deref().filter(|s| !s.is_empty())
        && !pkg.build_type.eq_ignore_ascii_case(bt)
    {
        return false;
    }
    if let Some(lic) = f.license.as_deref().filter(|s| !s.is_empty()) {
        let needle = lic.to_ascii_lowercase();
        if !pkg
            .licenses
            .iter()
            .any(|l| l.to_ascii_lowercase().contains(&needle))
        {
            return false;
        }
    }
    if let Some(maint) = f.maintainer.as_deref().filter(|s| !s.is_empty()) {
        let needle = maint.to_ascii_lowercase();
        let matched = pkg.maintainers.iter().any(|m| {
            m.name.to_ascii_lowercase().contains(&needle)
                || m.email
                    .as_deref()
                    .is_some_and(|e| e.to_ascii_lowercase().contains(&needle))
        });
        if !matched {
            return false;
        }
    }
    if let Some(tag) = f.tag.as_deref().filter(|s| !s.is_empty())
        && !pkg
            .repo_metadata
            .tags
            .iter()
            .any(|t| t.eq_ignore_ascii_case(tag))
    {
        return false;
    }
    if let Some(tier) = f.core_tier.as_deref().filter(|s| !s.is_empty()) {
        match pkg.core_tier.as_deref() {
            Some(actual) if actual.eq_ignore_ascii_case(tier) => {}
            _ => return false,
        }
    }
    if let Some(want_msgs) = f.has_msgs
        && (pkg.interfaces.msg_files.is_empty() == want_msgs)
    {
        return false;
    }
    if let Some(want_srvs) = f.has_srvs
        && (pkg.interfaces.srv_files.is_empty() == want_srvs)
    {
        return false;
    }
    if let Some(want_actions) = f.has_actions
        && (pkg.interfaces.action_files.is_empty() == want_actions)
    {
        return false;
    }
    if let Some(want_launch) = f.has_launch
        && (pkg.interfaces.launch_files.is_empty() == want_launch)
    {
        return false;
    }
    true
}

/// Check structured repository filters per contract §4.7.
pub fn repo_matches_filter(repo: &RepoRecord, f: &RepoSearchFilter) -> bool {
    if f.released_only && !repo.released {
        return false;
    }
    if let Some(tag) = f.tag.as_deref().filter(|s| !s.is_empty())
        && !repo.tags.iter().any(|t| t.eq_ignore_ascii_case(tag))
    {
        return false;
    }
    if let Some(status) = f.status.as_deref().filter(|s| !s.is_empty()) {
        match repo.status.as_deref() {
            Some(actual) if actual.eq_ignore_ascii_case(status) => {}
            _ => return false,
        }
    }
    true
}

/// Compute ROS-aware package quality multiplier per contract §7:
/// - boost `released == true`
/// - boost `log1p(dependants_count)` and `log1p(stars)`
/// - boost recent `last_commit_time` (exponential recency decay)
/// - small boost for `core_tier` membership
/// - `0.35x` penalty for `is_deprecated == true`.
pub fn package_quality_score(pkg: &PackageRecord, reference_time: Option<DateTime<Utc>>) -> f64 {
    let released_bonus = if pkg.released { 0.25 } else { 0.0 };
    let dependants_bonus = 0.12 * (1.0 + pkg.dependants_count as f64).ln();
    let stars_bonus = 0.06 * (1.0 + pkg.repo_metadata.stars.unwrap_or(0) as f64).ln();
    let recency_bonus = recency_decay(pkg.repo_metadata.last_commit_time.as_deref(), reference_time);
    let core_tier_bonus = if pkg.core_tier.is_some() { 0.08 } else { 0.0 };

    let base = 1.0 + released_bonus + dependants_bonus + stars_bonus + recency_bonus + core_tier_bonus;
    let dep_mult = if pkg.is_deprecated { 0.35 } else { 1.0 };
    base * dep_mult
}

/// Compute ROS-aware repository quality multiplier.
pub fn repo_quality_score(repo: &RepoRecord, reference_time: Option<DateTime<Utc>>) -> f64 {
    let released_bonus = if repo.released { 0.25 } else { 0.0 };
    let stars_bonus = 0.08 * (1.0 + repo.stars.unwrap_or(0) as f64).ln();
    let pkgs_bonus = 0.06 * (1.0 + repo.packages.len() as f64).ln();
    let recency_bonus = recency_decay(repo.last_commit_time.as_deref(), reference_time);

    let base = 1.0 + released_bonus + stars_bonus + pkgs_bonus + recency_bonus;
    let failed_mult = if repo.failed_info.is_some() { 0.5 } else { 1.0 };
    base * failed_mult
}

pub fn interface_quality_multiplier(iface: &FlatInterfaceRecord) -> f64 {
    let rel = if iface.pkg_released { 1.1 } else { 1.0 };
    let dep = if iface.pkg_deprecated { 0.5 } else { 1.0 };
    rel * dep
}

pub fn parse_reference_time(ts: &str) -> Option<DateTime<Utc>> {
    DateTime::parse_from_rfc3339(ts)
        .ok()
        .map(|dt| dt.with_timezone(&Utc))
}

fn recency_decay(commit_time: Option<&str>, reference_time: Option<DateTime<Utc>>) -> f64 {
    let Some(commit_str) = commit_time else {
        return 0.0;
    };
    let Ok(commit_dt) = DateTime::parse_from_rfc3339(commit_str) else {
        return 0.0;
    };
    let ref_dt = reference_time.unwrap_or_else(Utc::now);
    let age_secs = (ref_dt - commit_dt.with_timezone(&Utc)).num_seconds().max(0) as f64;
    let age_days = age_secs / 86_400.0;
    0.15 * (-age_days / 365.0).exp()
}

pub fn round_score(score: f64) -> f64 {
    (score * 10_000.0).round() / 10_000.0
}

/// Slice a deterministically sorted hit vector using `(offset, limit)`, returning `(total, page)`.
pub fn paginate_hits<T>(items: Vec<T>, offset: usize, limit: usize) -> (usize, Vec<T>) {
    let total = items.len();
    if offset >= total || limit == 0 {
        return (total, Vec::new());
    }
    let page = items.into_iter().skip(offset).take(limit).collect();
    (total, page)
}
