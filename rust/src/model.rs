use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::package_xml::{DependenciesByTag, PackageUrl, Person, PluginExport};

/// Priority order for default distro selection (§1.3).
pub const DEFAULT_DISTRO_PRIORITY: &[&str] =
    &["rolling", "lyrical", "kilted", "jazzy", "humble"];

/// Priority order for `core_tier` BFS classification (§3.3).
pub const CORE_TIER_PRIORITY: &[&str] = &["ros_core", "ros_base", "desktop", "desktop_full"];

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CatalogSnapshot {
    pub loaded_at: String,
    pub distros: BTreeMap<String, DistroCatalog>,
}

impl CatalogSnapshot {
    /// Resolve the default distro per contract §1.3.
    pub fn default_distro(&self) -> Option<String> {
        for &candidate in DEFAULT_DISTRO_PRIORITY {
            if self.distros.contains_key(candidate) {
                return Some(candidate.to_string());
            }
        }
        self.distros.keys().next().cloned()
    }

    /// Resolve an explicit or omitted distro argument against loaded distros.
    pub fn resolve_distro(&self, distro: Option<&str>) -> Result<&DistroCatalog, String> {
        let name = match distro {
            Some(d) if !d.is_empty() => d.to_string(),
            _ => self
                .default_distro()
                .ok_or_else(|| "no distributions are loaded".to_string())?,
        };
        self.distros.get(&name).ok_or_else(|| {
            let available: Vec<&str> = self.distros.keys().map(String::as_str).collect();
            format!(
                "unknown distribution '{name}'; loaded distributions: [{}]",
                available.join(", ")
            )
        })
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ConfigSummary {
    pub fallback_src_to_doc: bool,
    pub enabled_release_resources: Vec<String>,
    pub enabled_source_resources: Vec<String>,
    pub enabled_source_metadata: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DistroCatalog {
    pub name: String,
    pub distribution_type: String,
    pub distribution_status: Option<String>,
    pub python_version: Option<u32>,
    pub release_platforms: BTreeMap<String, Vec<String>>,
    pub config_summary: ConfigSummary,
    pub last_updated: String,
    pub failed_repo_count: usize,
    /// Packages stored in sorted order by `name`.
    pub packages: Vec<PackageRecord>,
    /// Lookup map from package `name` -> index in `packages`.
    pub package_index: BTreeMap<String, usize>,
    /// Repositories stored in sorted order by `name`.
    pub repos: Vec<RepoRecord>,
    /// Lookup map from repo `name` -> index in `repos`.
    pub repo_index: BTreeMap<String, usize>,
    /// Flattened interfaces across all packages in this distro for O(1) lookup by Tantivy `iface_idx`.
    pub interfaces: Vec<FlatInterfaceRecord>,
}

impl DistroCatalog {
    pub fn get_package(&self, name: &str) -> Option<&PackageRecord> {
        self.package_index.get(name).map(|&idx| &self.packages[idx])
    }

    pub fn get_repo(&self, name: &str) -> Option<&RepoRecord> {
        self.repo_index.get(name).map(|&idx| &self.repos[idx])
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PackageDependencies {
    pub ros: Vec<String>,
    pub system: Vec<String>,
    pub by_tag: DependenciesByTag,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct InterfaceEntry {
    pub path: String,
    pub name: String,
    pub browse_uri: String,
    pub raw_uri: Option<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct PackageInterfaces {
    pub msg_files: Vec<InterfaceEntry>,
    pub srv_files: Vec<InterfaceEntry>,
    pub action_files: Vec<InterfaceEntry>,
    pub launch_files: Vec<InterfaceEntry>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PackageDocsSummary {
    pub has_readme: bool,
    pub readme_truncated: bool,
    pub readme_source: Option<String>,
    pub has_changelog: bool,
    pub changelog_truncated: bool,
    pub has_contributing: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PackageDocContents {
    pub readme: Option<String>,
    pub readme_browse_uri: Option<String>,
    pub readme_raw_uri: Option<String>,
    pub changelog: Option<String>,
    pub changelog_source: Option<String>,
    pub changelog_browse_uri: Option<String>,
    pub changelog_raw_uri: Option<String>,
    pub contributing: Option<String>,
    pub contributing_browse_uri: Option<String>,
    pub contributing_raw_uri: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PackageLinks {
    pub docs_uri: String,
    pub browse_uri: String,
    pub raw_uri: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RepoMetadataSnapshot {
    pub uri: String,
    pub vcs_type: String,
    pub version: String,
    #[serde(rename = "ref")]
    pub git_ref: Option<String>,
    pub stars: Option<u64>,
    pub tags: Vec<String>,
    pub description: Option<String>,
    pub status: Option<String>,
    pub last_commit_time: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PackageStatusOverride {
    pub status: Option<String>,
    pub status_description: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PackageRecord {
    pub distro: String,
    pub name: String,
    pub version: String,
    pub repo: String,
    pub package_path: String,
    pub description: String,
    pub build_type: String,
    pub licenses: Vec<String>,
    pub maintainers: Vec<Person>,
    pub authors: Vec<Person>,
    pub urls: Vec<PackageUrl>,
    pub deprecated: Option<String>,
    pub is_deprecated: bool,
    pub released: bool,
    pub release_version: Option<String>,
    pub core_tier: Option<String>,
    pub plugins: Vec<PluginExport>,
    pub dependencies: PackageDependencies,
    pub dependants: Vec<String>,
    pub dependants_count: usize,
    pub repo_metadata: RepoMetadataSnapshot,
    pub interfaces: PackageInterfaces,
    pub docs: PackageDocsSummary,
    pub doc_contents: PackageDocContents,
    pub links: PackageLinks,
    pub status_override: Option<PackageStatusOverride>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct FlatInterfaceRecord {
    pub package: String,
    pub repo: String,
    pub kind: String,
    pub name: String,
    pub path: String,
    pub browse_uri: String,
    pub raw_uri: Option<String>,
    pub pkg_released: bool,
    pub pkg_deprecated: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct FailedRepoInfo {
    pub url: String,
    pub version: Option<String>,
    pub failed_at: String,
    pub permanent: Option<bool>,
    pub error: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RepoLinks {
    pub browse_uri: String,
    pub raw_uri: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RepoRecord {
    pub distro: String,
    pub name: String,
    pub uri: String,
    pub vcs_type: String,
    pub version: String,
    #[serde(rename = "ref")]
    pub git_ref: Option<String>,
    pub released: bool,
    pub status: Option<String>,
    pub status_description: Option<String>,
    pub stars: Option<u64>,
    pub tags: Vec<String>,
    pub description: Option<String>,
    pub last_commit_time: Option<String>,
    pub last_update_time: Option<String>,
    /// Sorted list of package names belonging to this repo.
    pub packages: Vec<String>,
    pub has_readme: bool,
    pub has_contributing: bool,
    pub readme_text: Option<String>,
    pub failed_info: Option<FailedRepoInfo>,
    pub links: RepoLinks,
}
