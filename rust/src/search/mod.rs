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

pub mod tantivy_backend;
pub mod tokenizer;

use chrono::{DateTime, Utc};
use serde_json::{Map, Value};

use crate::model::{
    DistroCatalog, FlatInterfaceRecord, FlatPluginRecord, PackageRecord, RepoRecord, RosdepRecord,
};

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
    pub has_plugins: Option<bool>,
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

#[derive(Debug, Clone, Default)]
pub struct PluginSearchFilter {
    pub query: String,
    pub base_class_type: Option<String>,
    pub package: Option<String>,
    pub limit: usize,
    pub offset: usize,
}

#[derive(Debug, Clone)]
pub struct ScoredPluginHit {
    pub plugin_idx: usize,
    pub score: f64,
}

#[derive(Debug, Clone)]
pub struct PluginSearchResult {
    pub total_matches: usize,
    pub hits: Vec<ScoredPluginHit>,
}

#[derive(Debug, Clone, Default)]
pub struct RosdepSearchFilter {
    pub query: String,
    pub os_name: Option<String>,
    pub os_version: Option<String>,
    pub installer: Option<String>,
    pub used_only: bool,
    pub limit: usize,
    pub offset: usize,
}

#[derive(Debug, Clone)]
pub struct ScoredRosdepHit {
    pub rosdep_idx: usize,
    pub score: f64,
}

#[derive(Debug, Clone)]
pub struct RosdepSearchResult {
    pub total_matches: usize,
    pub hits: Vec<ScoredRosdepHit>,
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

    fn search_repos(&self, distro: &DistroCatalog, filter: &RepoSearchFilter) -> RepoSearchResult;

    fn search_plugins(
        &self,
        distro: &DistroCatalog,
        filter: &PluginSearchFilter,
    ) -> PluginSearchResult;

    fn search_system_dependencies(
        &self,
        distro: &DistroCatalog,
        filter: &RosdepSearchFilter,
    ) -> RosdepSearchResult;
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
    if let Some(want_plugins) = f.has_plugins
        && (pkg.plugin_classes.is_empty() == want_plugins)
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

/// Check structured plugin filters per contract §4.11.
pub fn plugin_matches_filter(plugin: &FlatPluginRecord, f: &PluginSearchFilter) -> bool {
    if let Some(pkg) = f.package.as_deref().filter(|s| !s.is_empty())
        && plugin.package != pkg
    {
        return false;
    }
    if let Some(base) = f.base_class_type.as_deref().filter(|s| !s.is_empty()) {
        let needle = base.to_ascii_lowercase();
        if !plugin
            .base_class_type
            .to_ascii_lowercase()
            .contains(&needle)
        {
            return false;
        }
    }
    true
}

/// Filter a rosdep `resolved` JSON object by `(os_name, os_version)` using exact `*` wildcard
/// fallback per contract §3.6 (`rosdistro.Distribution.get_rosdep_resolved` semantics).
pub fn filter_rosdep_resolved(
    resolved: &Value,
    os_name: Option<&str>,
    os_version: Option<&str>,
) -> Value {
    let os_opt = os_name.map(str::trim).filter(|s| !s.is_empty());
    let ver_opt = os_version.map(str::trim).filter(|s| !s.is_empty());

    if os_opt.is_none() && ver_opt.is_none() {
        return resolved.clone();
    }

    let Some(res_map) = resolved.as_object() else {
        return Value::Object(Map::new());
    };

    match (os_opt, ver_opt) {
        (Some(os), None) => {
            let entry = res_map.get(os).or_else(|| res_map.get("*"));
            let mut out = Map::new();
            if let Some(val) = entry {
                out.insert(os.to_string(), val.clone());
            }
            Value::Object(out)
        }
        (Some(os), Some(ver)) => {
            let os_entry = res_map.get(os).or_else(|| res_map.get("*"));
            if let Some(ver_map) = os_entry.and_then(Value::as_object)
                && let Some(ver_val) = ver_map.get(ver).or_else(|| ver_map.get("*"))
            {
                let mut inner = Map::new();
                inner.insert(ver.to_string(), ver_val.clone());
                let mut out = Map::new();
                out.insert(os.to_string(), Value::Object(inner));
                return Value::Object(out);
            }
            if os != "*"
                && let Some(wild_map) = res_map.get("*").and_then(Value::as_object)
                && let Some(ver_val) = wild_map.get(ver).or_else(|| wild_map.get("*"))
            {
                let mut inner = Map::new();
                inner.insert(ver.to_string(), ver_val.clone());
                let mut out = Map::new();
                out.insert(os.to_string(), Value::Object(inner));
                return Value::Object(out);
            }
            Value::Object(Map::new())
        }
        (None, Some(ver)) => {
            let mut out = Map::new();
            for (os_k, vers_val) in res_map {
                if let Some(ver_map) = vers_val.as_object()
                    && let Some(ver_val) = ver_map.get(ver).or_else(|| ver_map.get("*"))
                {
                    let mut inner = Map::new();
                    inner.insert(ver.to_string(), ver_val.clone());
                    out.insert(os_k.clone(), Value::Object(inner));
                }
            }
            Value::Object(out)
        }
        (None, None) => unreachable!(),
    }
}

/// Check whether a rosdep `resolved` object has a **non-null** rule matching `(os_name, os_version)` per §4.12.
pub fn rosdep_has_non_null_rule(
    resolved: &Value,
    os_name: Option<&str>,
    os_version: Option<&str>,
) -> bool {
    let os_opt = os_name.map(str::trim).filter(|s| !s.is_empty());
    let ver_opt = os_version.map(str::trim).filter(|s| !s.is_empty());

    if os_opt.is_none() && ver_opt.is_none() {
        return true;
    }

    let filtered = filter_rosdep_resolved(resolved, os_opt, ver_opt);
    let Some(out_map) = filtered.as_object() else {
        return false;
    };
    for vers_val in out_map.values() {
        if let Some(ver_map) = vers_val.as_object()
            && ver_map.values().any(|v| !v.is_null())
        {
            return true;
        }
    }
    false
}

/// Check structured system dependency filters per contract §4.12.
pub fn rosdep_matches_filter(rec: &RosdepRecord, f: &RosdepSearchFilter) -> bool {
    if f.used_only && rec.dependants_count == 0 {
        return false;
    }
    if let Some(inst) = f.installer.as_deref().filter(|s| !s.is_empty())
        && !rec.installers.iter().any(|i| i.eq_ignore_ascii_case(inst))
    {
        return false;
    }
    let has_os = f.os_name.as_deref().is_some_and(|s| !s.trim().is_empty());
    let has_ver = f
        .os_version
        .as_deref()
        .is_some_and(|s| !s.trim().is_empty());
    if has_os || has_ver {
        let Ok(resolved_val) = serde_json::from_str::<Value>(&rec.resolved_json) else {
            return false;
        };
        if !rosdep_has_non_null_rule(&resolved_val, f.os_name.as_deref(), f.os_version.as_deref()) {
            return false;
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
    let recency_bonus = recency_decay(
        pkg.repo_metadata.last_commit_time.as_deref(),
        reference_time,
    );
    let core_tier_bonus = if pkg.core_tier.is_some() { 0.08 } else { 0.0 };

    let base =
        1.0 + released_bonus + dependants_bonus + stars_bonus + recency_bonus + core_tier_bonus;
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

pub fn plugin_quality_multiplier(plugin: &FlatPluginRecord) -> f64 {
    let rel = if plugin.pkg_released { 1.1 } else { 1.0 };
    let dep = if plugin.pkg_deprecated { 0.5 } else { 1.0 };
    rel * dep
}

pub fn rosdep_quality_score(rec: &RosdepRecord) -> f64 {
    1.0 + 0.15 * (1.0 + rec.dependants_count as f64).ln()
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
    let age_secs = (ref_dt - commit_dt.with_timezone(&Utc))
        .num_seconds()
        .max(0) as f64;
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
