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

use serde::{Deserialize, Serialize};

use crate::package_xml::{DependenciesByTag, PackageUrl, Person, PluginExport};
use crate::plugin_xml::PluginClassRecord;

/// Priority order for default distro selection (§1.3).
pub const DEFAULT_DISTRO_PRIORITY: &[&str] = &["rolling", "lyrical", "kilted", "jazzy", "humble"];

/// Priority order for `core_tier` BFS classification (§3.7).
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
    pub rosdep_enabled: bool,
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
    pub release_failure_count: usize,
    pub has_rosdep: bool,
    pub interface_definition_count: usize,
    pub launch_summary_count: usize,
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
    /// Lookup map from `(package, path)` -> index in `interfaces`.
    pub interface_by_pkg_path: BTreeMap<(String, String), usize>,
    /// Flattened pluginlib classes across all packages in this distro.
    pub plugin_classes: Vec<FlatPluginRecord>,
    /// Rosdep system dependencies stored in sorted order by `key`.
    pub rosdeps: Vec<RosdepRecord>,
    /// Lookup map from rosdep `key` -> index in `rosdeps`.
    pub rosdep_index: BTreeMap<String, usize>,
}

impl DistroCatalog {
    pub fn get_package(&self, name: &str) -> Option<&PackageRecord> {
        self.package_index.get(name).map(|&idx| &self.packages[idx])
    }

    pub fn get_repo(&self, name: &str) -> Option<&RepoRecord> {
        self.repo_index.get(name).map(|&idx| &self.repos[idx])
    }

    pub fn get_interface(&self, package: &str, path: &str) -> Option<&FlatInterfaceRecord> {
        self.interface_by_pkg_path
            .get(&(package.to_string(), path.to_string()))
            .map(|&idx| &self.interfaces[idx])
    }

    pub fn get_interface_by_kind_and_name(
        &self,
        package: &str,
        kind: &str,
        name: &str,
    ) -> Option<&FlatInterfaceRecord> {
        self.interfaces
            .iter()
            .find(|i| i.package == package && i.kind == kind && i.name == name)
    }

    pub fn get_rosdep(&self, key: &str) -> Option<&RosdepRecord> {
        self.rosdep_index.get(key).map(|&idx| &self.rosdeps[idx])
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
    pub has_definition: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct LaunchInterfaceEntry {
    pub path: String,
    pub name: String,
    pub browse_uri: String,
    pub raw_uri: Option<String>,
    pub has_summary: bool,
    pub format: Option<String>,
    pub arg_count: usize,
    pub node_count: usize,
    pub include_count: usize,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct PackageInterfaces {
    pub msg_files: Vec<InterfaceEntry>,
    pub srv_files: Vec<InterfaceEntry>,
    pub action_files: Vec<InterfaceEntry>,
    pub launch_files: Vec<LaunchInterfaceEntry>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PackageDocsSummary {
    pub has_readme: bool,
    pub readme_truncated: bool,
    pub readme_kept_lines: Option<u64>,
    pub readme_total_lines: Option<u64>,
    pub readme_source: Option<String>,
    pub has_changelog: bool,
    pub changelog_truncated: bool,
    pub changelog_kept_lines: Option<u64>,
    pub changelog_total_lines: Option<u64>,
    pub has_contributing: bool,
    pub contributing_truncated: bool,
    pub contributing_kept_lines: Option<u64>,
    pub contributing_total_lines: Option<u64>,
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
    pub release_failure: Option<FailedReleaseInfo>,
    pub core_tier: Option<String>,
    pub plugins: Vec<PluginExport>,
    pub plugin_classes: Vec<PluginClassRecord>,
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
    pub has_definition: bool,
    pub has_summary: bool,
    pub definition: Option<String>,
    /// Compact JSON string of cached `launch_summary` object (preserves exact key presence & is postcard-safe).
    pub launch_summary_json: Option<String>,
    pub pkg_released: bool,
    pub pkg_deprecated: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct FlatPluginRecord {
    pub package: String,
    pub repo: String,
    pub xml_path: String,
    pub library_path: Option<String>,
    pub name: String,
    pub class_type: String,
    pub base_class_type: String,
    pub description: String,
    pub browse_uri: String,
    pub raw_uri: Option<String>,
    pub pkg_released: bool,
    pub pkg_deprecated: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RosdepRecord {
    pub key: String,
    pub description: Option<String>,
    pub platforms: Vec<String>,
    pub installers: Vec<String>,
    pub dependants: Vec<String>,
    pub dependants_count: usize,
    /// Compact JSON string of `raw` rule object (`None` when JSON `null`).
    pub raw_json: Option<String>,
    /// Compact JSON string of `resolved` mapping (postcard-safe).
    pub resolved_json: String,
    /// Sorted unique OS package names extracted from `resolved` for BM25 indexing.
    pub resolved_package_names: Vec<String>,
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
pub struct FailedReleaseInfo {
    pub url: String,
    pub version: Option<String>,
    pub tag: Option<String>,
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
    pub release_failures: BTreeMap<String, FailedReleaseInfo>,
    pub links: RepoLinks,
}
