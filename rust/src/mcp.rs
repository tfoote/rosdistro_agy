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
use std::sync::Arc;

use rmcp::ErrorData as McpError;
use rmcp::handler::server::ServerHandler;
use rmcp::model::{
    CallToolRequestParams, CallToolResponse, CallToolResult, ContentBlock, GetPromptRequestParams,
    GetPromptResponse, GetPromptResult, Implementation, JsonObject, ListPromptsResult,
    ListResourceTemplatesResult, ListResourcesResult, ListToolsResult, PaginatedRequestParams,
    Prompt, PromptArgument, PromptMessage, ReadResourceRequestParams, ReadResourceResponse,
    ReadResourceResult, Resource, ResourceContents, ResourceTemplate, Role, ServerCapabilities,
    ServerConfig, Tool,
};
use rmcp::service::{RequestContext, RoleServer};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::model::{CatalogSnapshot, DistroCatalog, PackageRecord, RepoRecord, RosdepRecord};
use crate::search::{
    InterfaceSearchQuery, PackageSearchFilter, PluginSearchFilter, RepoSearchFilter,
    RosdepSearchFilter, SearchBackend, filter_rosdep_resolved,
};
use crate::state::{CatalogState, LiveCatalog};

const VALID_INTERFACE_KINDS: &[&str] = &["msg", "srv", "action", "launch"];

#[derive(Clone)]
pub struct RosDistroMcpServer {
    state: Arc<CatalogState>,
    tools: Arc<Vec<Tool>>,
    resources: Arc<Vec<Resource>>,
    resource_templates: Arc<Vec<ResourceTemplate>>,
    prompts: Arc<Vec<Prompt>>,
}

impl RosDistroMcpServer {
    pub fn new(state: Arc<CatalogState>) -> Self {
        Self {
            state,
            tools: Arc::new(build_tool_definitions()),
            resources: Arc::new(build_static_resources()),
            resource_templates: Arc::new(build_resource_templates()),
            prompts: Arc::new(build_prompt_definitions()),
        }
    }

    fn require_live(&self) -> Result<Arc<LiveCatalog>, McpError> {
        self.state
            .current()
            .ok_or_else(|| McpError::internal_error("catalog snapshot is not ready yet", None))
    }
}

// ---------------------------------------------------------------------------
// Tool Argument Schemas (schemars)
// ---------------------------------------------------------------------------

#[derive(Debug, Default, Deserialize, JsonSchema)]
struct EmptyArgs {}

#[derive(Debug, Default, Deserialize, JsonSchema)]
struct SearchPackagesArgs {
    /// Free-text search query (supports CamelCase, snake_case, kebab-case, and keywords). Empty string returns filtered packages ranked by ROS quality.
    #[serde(default)]
    query: String,
    /// Target ROS distribution name (defaults to `rolling` if loaded).
    #[serde(default)]
    distro: Option<String>,
    /// Restrict results to packages present in the distro's release block.
    #[serde(default)]
    released_only: bool,
    /// Filter by exact build type (case-insensitive, e.g. `ament_cmake`, `ament_python`, `catkin`).
    #[serde(default)]
    build_type: Option<String>,
    /// Case-insensitive substring filter against package licenses (e.g. `Apache-2.0`, `MIT`, `BSD`).
    #[serde(default)]
    license: Option<String>,
    /// Case-insensitive substring filter against maintainer name or email.
    #[serde(default)]
    maintainer: Option<String>,
    /// Exact case-insensitive filter against repository tags.
    #[serde(default)]
    tag: Option<String>,
    /// Filter by ROS core tier (`ros_core`, `ros_base`, `desktop`, `desktop_full`).
    #[serde(default)]
    core_tier: Option<String>,
    /// Filter packages that define (`true`) or do not define (`false`) `.msg` files.
    #[serde(default)]
    has_msgs: Option<bool>,
    /// Filter packages that define (`true`) or do not define (`false`) `.srv` files.
    #[serde(default)]
    has_srvs: Option<bool>,
    /// Filter packages that define (`true`) or do not define (`false`) `.action` files.
    #[serde(default)]
    has_actions: Option<bool>,
    /// Filter packages that define (`true`) or do not define (`false`) launch files.
    #[serde(default)]
    has_launch: Option<bool>,
    /// Filter packages that expose (`true`) or do not expose (`false`) parsed pluginlib classes.
    #[serde(default)]
    has_plugins: Option<bool>,
    /// Exclude deprecated packages (`<export><deprecated>`).
    #[serde(default)]
    exclude_deprecated: bool,
    /// Maximum number of results to return (`1..=100`, default `10`).
    #[serde(default)]
    limit: Option<i64>,
    /// Zero-based pagination offset (`>= 0`, default `0`).
    #[serde(default)]
    offset: Option<i64>,
}

#[derive(Debug, Deserialize, JsonSchema)]
struct GetPackageArgs {
    /// Exact ROS package name.
    package: String,
    /// Target ROS distribution name (defaults to `rolling` if loaded).
    #[serde(default)]
    distro: Option<String>,
}

#[derive(Debug, Deserialize, JsonSchema)]
struct GetPackageDocsArgs {
    /// Exact ROS package name.
    package: String,
    /// Target ROS distribution name (defaults to `rolling` if loaded).
    #[serde(default)]
    distro: Option<String>,
    /// Include cached README content (default `true`).
    #[serde(default = "default_true")]
    include_readme: bool,
    /// Include cached CHANGELOG content (default `false`).
    #[serde(default)]
    include_changelog: bool,
    /// Include cached repository CONTRIBUTING content (default `false`).
    #[serde(default)]
    include_contributing: bool,
}

fn default_true() -> bool {
    true
}

#[derive(Debug, Deserialize, JsonSchema)]
struct GetPackageDependenciesArgs {
    /// Exact ROS package name.
    package: String,
    /// Target ROS distribution name (defaults to `rolling` if loaded).
    #[serde(default)]
    distro: Option<String>,
    /// Traversal direction: `forward`, `reverse`, or `both` (default `both`).
    #[serde(default)]
    direction: Option<String>,
    /// Traversal depth (`1..=3`, default `1`).
    #[serde(default)]
    depth: Option<i64>,
    /// Maximum number of items per direction (`1..=500`, default `100`).
    #[serde(default)]
    limit: Option<i64>,
    /// Zero-based pagination offset applied independently per direction (`>= 0`, default `0`).
    #[serde(default)]
    offset: Option<i64>,
}

#[derive(Debug, Default, Deserialize, JsonSchema)]
struct SearchInterfacesArgs {
    /// Search query for ROS `.msg`, `.srv`, `.action`, or launch filenames, definition text, or launch summaries (empty string enumerates all interfaces matching `kind`).
    #[serde(default)]
    query: String,
    /// Target ROS distribution name (defaults to `rolling` if loaded).
    #[serde(default)]
    distro: Option<String>,
    /// Optional interface kind filter: `msg`, `srv`, `action`, or `launch`.
    #[serde(default)]
    kind: Option<String>,
    /// Include cached `definition` text or `launch_summary` JSON in each result item (default `false`).
    #[serde(default)]
    include_content: bool,
    /// Maximum number of results to return (`1..=100`, default `20`).
    #[serde(default)]
    limit: Option<i64>,
    /// Zero-based pagination offset (`>= 0`, default `0`).
    #[serde(default)]
    offset: Option<i64>,
}

#[derive(Debug, Deserialize, JsonSchema)]
struct GetInterfaceDetailsArgs {
    /// Exact ROS package name.
    package: String,
    /// Relative POSIX path of the interface within the package (e.g. `msg/LaserScan.msg`, `launch/navigation_launch.py`).
    path: String,
    /// Target ROS distribution name (defaults to `rolling` if loaded).
    #[serde(default)]
    distro: Option<String>,
}

#[derive(Debug, Default, Deserialize, JsonSchema)]
struct SearchPluginsArgs {
    /// Free-text search query over plugin class names, types, base classes, descriptions, packages, XML paths, and library paths.
    #[serde(default)]
    query: String,
    /// Case-insensitive substring filter against `base_class_type` (e.g. `nav2_core::GlobalPlanner` or `nav2_core`).
    #[serde(default)]
    base_class_type: Option<String>,
    /// Exact ROS package name filter.
    #[serde(default)]
    package: Option<String>,
    /// Target ROS distribution name (defaults to `rolling` if loaded).
    #[serde(default)]
    distro: Option<String>,
    /// Maximum number of results to return (`1..=100`, default `20`).
    #[serde(default)]
    limit: Option<i64>,
    /// Zero-based pagination offset (`>= 0`, default `0`).
    #[serde(default)]
    offset: Option<i64>,
}

#[derive(Debug, Default, Deserialize, JsonSchema)]
struct SearchSystemDependenciesArgs {
    /// Free-text search query over rosdep keys, descriptions, resolved OS package names, and dependant ROS packages.
    #[serde(default)]
    query: String,
    /// Filter to keys with a non-null rule resolving for `os_name` (e.g. `ubuntu`, `debian`, `fedora`, using `*` fallback).
    #[serde(default)]
    os_name: Option<String>,
    /// Filter to keys with a non-null rule resolving for `os_version` (e.g. `noble`, `jammy`).
    #[serde(default)]
    os_version: Option<String>,
    /// Case-insensitive exact filter on extracted installer name (e.g. `apt`, `pip`, `dnf`).
    #[serde(default)]
    installer: Option<String>,
    /// When `true`, restrict to rosdep keys used by at least one ROS package in this distribution.
    #[serde(default)]
    used_only: bool,
    /// Target ROS distribution name (defaults to `rolling` if loaded).
    #[serde(default)]
    distro: Option<String>,
    /// Maximum number of results to return (`1..=100`, default `20`).
    #[serde(default)]
    limit: Option<i64>,
    /// Zero-based pagination offset (`>= 0`, default `0`).
    #[serde(default)]
    offset: Option<i64>,
}

#[derive(Debug, Deserialize, JsonSchema)]
struct GetSystemDependencyArgs {
    /// Exact rosdep key (e.g. `eigen`, `libopencv-dev`, `python3-numpy`).
    key: String,
    /// Optional OS name to filter `resolved` rules using `*` wildcard fallback (e.g. `ubuntu`).
    #[serde(default)]
    os_name: Option<String>,
    /// Optional OS version to filter `resolved` rules using `*` wildcard fallback (e.g. `noble`).
    #[serde(default)]
    os_version: Option<String>,
    /// Target ROS distribution name (defaults to `rolling` if loaded).
    #[serde(default)]
    distro: Option<String>,
    /// Maximum number of dependant ROS packages to return (`1..=500`, default `100`).
    #[serde(default)]
    dependants_limit: Option<i64>,
    /// Zero-based pagination offset for dependant ROS packages (`>= 0`, default `0`).
    #[serde(default)]
    dependants_offset: Option<i64>,
}

#[derive(Debug, Default, Deserialize, JsonSchema)]
struct SearchReposArgs {
    /// Free-text search query over repository names, descriptions, tags, packages, and READMEs.
    #[serde(default)]
    query: String,
    /// Target ROS distribution name (defaults to `rolling` if loaded).
    #[serde(default)]
    distro: Option<String>,
    /// Exact case-insensitive filter against repository tags.
    #[serde(default)]
    tag: Option<String>,
    /// Exact case-insensitive filter against repository maintenance status (e.g. `maintained`, `developed`, `end-of-life`).
    #[serde(default)]
    status: Option<String>,
    /// Restrict results to released repositories.
    #[serde(default)]
    released_only: bool,
    /// Maximum number of results to return (`1..=100`, default `10`).
    #[serde(default)]
    limit: Option<i64>,
    /// Zero-based pagination offset (`>= 0`, default `0`).
    #[serde(default)]
    offset: Option<i64>,
}

#[derive(Debug, Deserialize, JsonSchema)]
struct GetRepoArgs {
    /// Exact repository name from the distribution catalog (including `source_failure`-only or `release_failures`-only repos).
    repo: String,
    /// Target ROS distribution name (defaults to `rolling` if loaded).
    #[serde(default)]
    distro: Option<String>,
}

#[derive(Debug, Deserialize, JsonSchema)]
struct ComparePackageDistrosArgs {
    /// Exact ROS package name to compare across all loaded distributions.
    package: String,
}

fn schema_obj<T: JsonSchema>() -> Arc<JsonObject> {
    let schema = schemars::schema_for!(T);
    let val = serde_json::to_value(schema).unwrap_or_else(|_| json!({"type": "object"}));
    let obj = match val {
        Value::Object(m) => m,
        _ => JsonObject::new(),
    };
    Arc::new(obj)
}

fn build_tool_definitions() -> Vec<Tool> {
    vec![
        Tool::new(
            "list_distros",
            "List all loaded ROS distributions, their status, package/repo/rosdep/plugin/interface counts, platforms, and Format 3 cache configuration.",
            schema_obj::<EmptyArgs>(),
        ),
        Tool::new(
            "search_packages",
            "Full-text BM25 + ROS-quality-ranked search across ROS packages (including interface definitions, launch summaries, and pluginlib classes) with rich structured filters (build_type, license, maintainer, tag, core_tier, interface/plugin presence, release/deprecation flags).",
            schema_obj::<SearchPackagesArgs>(),
        ),
        Tool::new(
            "get_package",
            "Retrieve complete metadata, dependencies, parsed pluginlib classes, repository info, interfaces (with definition/launch summary metadata), doc availability & truncation counts, and deterministic source/docs links for a ROS package.",
            schema_obj::<GetPackageArgs>(),
        ),
        Tool::new(
            "get_package_docs",
            "Retrieve cached README, CHANGELOG, and/or CONTRIBUTING documentation for a ROS package along with structured truncation metadata (kept_lines/total_lines) and deterministic URLs.",
            schema_obj::<GetPackageDocsArgs>(),
        ),
        Tool::new(
            "get_package_dependencies",
            "Inspect forward dependencies and/or reverse dependants for a ROS package up to depth 1..=3 with stateless pagination.",
            schema_obj::<GetPackageDependenciesArgs>(),
        ),
        Tool::new(
            "search_interfaces",
            "Search ROS message (.msg), service (.srv), action (.action), and launch files across a distribution, indexing filenames, definition contents, and launch summaries.",
            schema_obj::<SearchInterfacesArgs>(),
        ),
        Tool::new(
            "search_repos",
            "Full-text and filtered search across ROS repositories in a distribution.",
            schema_obj::<SearchReposArgs>(),
        ),
        Tool::new(
            "get_repo",
            "Retrieve full metadata, packages, links, and crawl failure details (if any) for a repository in a distribution.",
            schema_obj::<GetRepoArgs>(),
        ),
        Tool::new(
            "compare_package_distros",
            "Compare a package's presence, version, release status, deprecation status, branch/ref, and build type across all loaded ROS distributions.",
            schema_obj::<ComparePackageDistrosArgs>(),
        ),
        Tool::new(
            "get_interface_details",
            "Retrieve the full cached definition text (.msg/.srv/.action) or structured launch_summary JSON (launch files) for a specific package interface.",
            schema_obj::<GetInterfaceDetailsArgs>(),
        ),
        Tool::new(
            "search_plugins",
            "Search parsed pluginlib extension classes across a ROS distribution by free text, base_class_type substring, or package.",
            schema_obj::<SearchPluginsArgs>(),
        ),
        Tool::new(
            "search_system_dependencies",
            "Search cached rosdep system dependencies by key, description, OS package name, platform/OS version, installer, or ROS usage.",
            schema_obj::<SearchSystemDependenciesArgs>(),
        ),
        Tool::new(
            "get_system_dependency",
            "Retrieve raw and OS-resolved rosdep mappings (with exact '*' wildcard fallback filtering) and paginated ROS package dependants for a rosdep key.",
            schema_obj::<GetSystemDependencyArgs>(),
        ),
    ]
}

fn build_static_resources() -> Vec<Resource> {
    vec![
        Resource::new("ros://distros", "ros_distros")
            .with_description(
                "Summary of all loaded ROS distributions in the Format 3 cache catalog",
            )
            .with_mime_type("application/json"),
    ]
}

fn build_resource_templates() -> Vec<ResourceTemplate> {
    vec![
        ResourceTemplate::new("ros://distro/{distro}/package/{pkg}", "ros_package")
            .with_description("Full package metadata JSON for a package in a ROS distribution")
            .with_mime_type("application/json"),
        ResourceTemplate::new(
            "ros://distro/{distro}/package/{pkg}/readme",
            "ros_package_readme",
        )
        .with_description("Cached README documentation for a ROS package")
        .with_mime_type("text/markdown"),
        ResourceTemplate::new(
            "ros://distro/{distro}/package/{pkg}/changelog",
            "ros_package_changelog",
        )
        .with_description("Cached CHANGELOG documentation for a ROS package")
        .with_mime_type("text/plain"),
        ResourceTemplate::new("ros://distro/{distro}/repo/{repo}", "ros_repo")
            .with_description("Full repository metadata JSON in a ROS distribution")
            .with_mime_type("application/json"),
        ResourceTemplate::new(
            "ros://distro/{distro}/package/{pkg}/interface/{kind}/{name}",
            "ros_package_interface",
        )
        .with_description(
            "Cached interface definition text (msg/srv/action) or launch_summary JSON for a ROS package interface",
        ),
        ResourceTemplate::new("ros://distro/{distro}/system_dep/{key}", "ros_system_dep")
            .with_description("Full rosdep system dependency resolution and dependants JSON")
            .with_mime_type("application/json"),
    ]
}

fn build_prompt_definitions() -> Vec<Prompt> {
    vec![
        Prompt::new(
            "find_existing_ros_packages",
            Some(
                "Guide an agent to discover and vet existing ROS packages, interfaces, plugins, and system dependencies before writing custom code.",
            ),
            Some(vec![
                PromptArgument::new("task_description")
                    .with_description("Robotics task or capability you need to implement")
                    .with_required(true),
                PromptArgument::new("distro")
                    .with_description("Target ROS distribution (default: rolling)")
                    .with_required(false),
            ]),
        ),
        Prompt::new(
            "assess_package_suitability",
            Some(
                "Guide an agent through a structured maintenance, release, license, and dependency audit of a ROS package.",
            ),
            Some(vec![
                PromptArgument::new("package")
                    .with_description("ROS package name to evaluate")
                    .with_required(true),
                PromptArgument::new("distro")
                    .with_description("Target ROS distribution (default: rolling)")
                    .with_required(false),
            ]),
        ),
        Prompt::new(
            "compose_ros_application",
            Some(
                "Guide an agent to compose a ROS application from existing packages, verified interface contracts, launch summaries, pluginlib plugins, and system dependencies.",
            ),
            Some(vec![
                PromptArgument::new("goal")
                    .with_description("Target robotics application or system goal to compose")
                    .with_required(true),
                PromptArgument::new("distro")
                    .with_description("Target ROS distribution (default: rolling)")
                    .with_required(false),
            ]),
        ),
    ]
}

// ---------------------------------------------------------------------------
// JSON Payload Helpers (shared by Tools & Resources)
// ---------------------------------------------------------------------------

fn ok_json(value: &impl Serialize) -> CallToolResult {
    match serde_json::to_string(value) {
        Ok(text) => CallToolResult::success(vec![ContentBlock::text(text)]),
        Err(err) => tool_error(
            "INTERNAL_ERROR",
            format!("failed to serialize JSON response: {err}"),
        ),
    }
}

fn tool_error(code: &str, message: impl Into<String>) -> CallToolResult {
    let payload = json!({
        "error": message.into(),
        "code": code,
    });
    CallToolResult::error(vec![ContentBlock::text(payload.to_string())])
}

fn parse_tool_args<T: for<'de> Deserialize<'de>>(
    raw_args: Option<JsonObject>,
) -> Result<T, CallToolResult> {
    let val = Value::Object(raw_args.unwrap_or_default());
    serde_json::from_value(val)
        .map_err(|err| tool_error("INVALID_ARGUMENT", format!("invalid tool arguments: {err}")))
}

fn parse_optional_json(raw: Option<&str>) -> Value {
    match raw {
        Some(s) => serde_json::from_str::<Value>(s).unwrap_or(Value::Null),
        None => Value::Null,
    }
}

pub fn build_list_distros_json(snapshot: &CatalogSnapshot) -> Value {
    let distros: Vec<Value> = snapshot
        .distros
        .values()
        .map(|d| {
            json!({
                "name": d.name,
                "distribution_type": d.distribution_type,
                "distribution_status": d.distribution_status,
                "python_version": d.python_version,
                "package_count": d.packages.len(),
                "repo_count": d.repos.len(),
                "failed_repo_count": d.failed_repo_count,
                "release_failure_count": d.release_failure_count,
                "has_rosdep": d.has_rosdep,
                "rosdep_key_count": d.rosdeps.len(),
                "plugin_count": d.plugin_classes.len(),
                "interface_definition_count": d.interface_definition_count,
                "launch_summary_count": d.launch_summary_count,
                "release_platforms": d.release_platforms,
                "config_summary": d.config_summary,
                "last_updated": d.last_updated,
            })
        })
        .collect();

    json!({
        "default_distro": snapshot.default_distro(),
        "distros": distros,
    })
}

pub fn build_get_package_json(pkg: &PackageRecord) -> Value {
    let mut obj = json!({
        "distro": pkg.distro,
        "name": pkg.name,
        "version": pkg.version,
        "repo": pkg.repo,
        "package_path": pkg.package_path,
        "description": pkg.description,
        "build_type": pkg.build_type,
        "licenses": pkg.licenses,
        "maintainers": pkg.maintainers,
        "authors": pkg.authors,
        "urls": pkg.urls,
        "deprecated": pkg.deprecated,
        "is_deprecated": pkg.is_deprecated,
        "released": pkg.released,
        "release_version": pkg.release_version,
        "release_failure": pkg.release_failure,
        "core_tier": pkg.core_tier,
        "plugins": pkg.plugins,
        "plugin_classes": pkg.plugin_classes,
        "dependencies": pkg.dependencies,
        "dependants_count": pkg.dependants_count,
        "repo_metadata": pkg.repo_metadata,
        "interfaces": pkg.interfaces,
        "docs": pkg.docs,
        "links": pkg.links,
    });
    if let Some(status_override) = &pkg.status_override
        && let Some(map) = obj.as_object_mut()
    {
        map.insert("status_override".to_string(), json!(status_override));
    }
    obj
}

pub fn build_get_repo_json(distro: &DistroCatalog, repo: &RepoRecord) -> Value {
    let pkgs: Vec<Value> = repo
        .packages
        .iter()
        .filter_map(|p_name| distro.get_package(p_name))
        .map(|p| {
            json!({
                "name": p.name,
                "version": p.version,
                "package_path": p.package_path,
                "build_type": p.build_type,
                "is_deprecated": p.is_deprecated,
            })
        })
        .collect();

    json!({
        "distro": repo.distro,
        "name": repo.name,
        "uri": repo.uri,
        "vcs_type": repo.vcs_type,
        "version": repo.version,
        "ref": repo.git_ref,
        "released": repo.released,
        "status": repo.status,
        "status_description": repo.status_description,
        "stars": repo.stars,
        "tags": repo.tags,
        "description": repo.description,
        "last_commit_time": repo.last_commit_time,
        "last_update_time": repo.last_update_time,
        "packages": pkgs,
        "has_readme": repo.has_readme,
        "has_contributing": repo.has_contributing,
        "failed_info": repo.failed_info,
        "release_failures": repo.release_failures,
        "links": repo.links,
    })
}

fn pagination_flags(offset: usize, returned_len: usize, total: usize) -> (bool, Option<usize>) {
    let end = offset.saturating_add(returned_len);
    let has_more = end < total;
    let next_offset = if has_more { Some(end) } else { None };
    (has_more, next_offset)
}

fn handle_search_packages(
    snapshot: &CatalogSnapshot,
    search: &dyn SearchBackend,
    args: SearchPackagesArgs,
) -> CallToolResult {
    let limit = args.limit.unwrap_or(10);
    if !(1..=100).contains(&limit) {
        return tool_error(
            "INVALID_ARGUMENT",
            format!("limit must be between 1 and 100, got {limit}"),
        );
    }
    let offset = args.offset.unwrap_or(0);
    if offset < 0 {
        return tool_error(
            "INVALID_ARGUMENT",
            format!("offset must be >= 0, got {offset}"),
        );
    }
    let limit_u = limit as usize;
    let offset_u = offset as usize;

    let distro = match snapshot.resolve_distro(args.distro.as_deref()) {
        Ok(d) => d,
        Err(msg) => return tool_error("NOT_FOUND", msg),
    };

    let filter = PackageSearchFilter {
        query: args.query.clone(),
        released_only: args.released_only,
        build_type: args.build_type,
        license: args.license,
        maintainer: args.maintainer,
        tag: args.tag,
        core_tier: args.core_tier,
        has_msgs: args.has_msgs,
        has_srvs: args.has_srvs,
        has_actions: args.has_actions,
        has_launch: args.has_launch,
        has_plugins: args.has_plugins,
        exclude_deprecated: args.exclude_deprecated,
        limit: limit_u,
        offset: offset_u,
    };

    let res = search.search_packages(distro, &filter);
    let results: Vec<Value> = res
        .hits
        .into_iter()
        .map(|hit| {
            let p = &distro.packages[hit.package_idx];
            json!({
                "name": p.name,
                "version": p.version,
                "repo": p.repo,
                "description": p.description,
                "build_type": p.build_type,
                "licenses": p.licenses,
                "released": p.released,
                "deprecated": p.is_deprecated,
                "core_tier": p.core_tier,
                "stars": p.repo_metadata.stars,
                "tags": p.repo_metadata.tags,
                "dependants_count": p.dependants_count,
                "last_commit_time": p.repo_metadata.last_commit_time,
                "msg_count": p.interfaces.msg_files.len(),
                "srv_count": p.interfaces.srv_files.len(),
                "action_count": p.interfaces.action_files.len(),
                "launch_count": p.interfaces.launch_files.len(),
                "plugin_count": p.plugin_classes.len(),
                "score": hit.score,
            })
        })
        .collect();

    let (has_more, next_offset) = pagination_flags(offset_u, results.len(), res.total_matches);

    ok_json(&json!({
        "distro": distro.name,
        "query": args.query,
        "total_matches": res.total_matches,
        "offset": offset_u,
        "limit": limit_u,
        "has_more": has_more,
        "next_offset": next_offset,
        "results": results,
    }))
}

fn handle_get_package(snapshot: &CatalogSnapshot, args: GetPackageArgs) -> CallToolResult {
    let distro = match snapshot.resolve_distro(args.distro.as_deref()) {
        Ok(d) => d,
        Err(msg) => return tool_error("NOT_FOUND", msg),
    };
    let Some(pkg) = distro.get_package(&args.package) else {
        return tool_error(
            "NOT_FOUND",
            format!(
                "package '{}' not found in distribution '{}'",
                args.package, distro.name
            ),
        );
    };
    ok_json(&build_get_package_json(pkg))
}

fn handle_get_package_docs(snapshot: &CatalogSnapshot, args: GetPackageDocsArgs) -> CallToolResult {
    let distro = match snapshot.resolve_distro(args.distro.as_deref()) {
        Ok(d) => d,
        Err(msg) => return tool_error("NOT_FOUND", msg),
    };
    let Some(pkg) = distro.get_package(&args.package) else {
        return tool_error(
            "NOT_FOUND",
            format!(
                "package '{}' not found in distribution '{}'",
                args.package, distro.name
            ),
        );
    };

    let readme_val = if args.include_readme {
        if let Some(content) = &pkg.doc_contents.readme {
            json!({
                "present": true,
                "source": pkg.docs.readme_source,
                "truncated": pkg.docs.readme_truncated,
                "kept_lines": pkg.docs.readme_kept_lines,
                "total_lines": pkg.docs.readme_total_lines,
                "content": content,
                "browse_uri": pkg.doc_contents.readme_browse_uri,
                "raw_uri": pkg.doc_contents.readme_raw_uri,
            })
        } else {
            absent_doc_json()
        }
    } else {
        Value::Null
    };

    let changelog_val = if args.include_changelog {
        if let Some(content) = &pkg.doc_contents.changelog {
            json!({
                "present": true,
                "source": pkg.doc_contents.changelog_source,
                "truncated": pkg.docs.changelog_truncated,
                "kept_lines": pkg.docs.changelog_kept_lines,
                "total_lines": pkg.docs.changelog_total_lines,
                "content": content,
                "browse_uri": pkg.doc_contents.changelog_browse_uri,
                "raw_uri": pkg.doc_contents.changelog_raw_uri,
            })
        } else {
            absent_doc_json()
        }
    } else {
        Value::Null
    };

    let contributing_val = if args.include_contributing {
        if let Some(content) = &pkg.doc_contents.contributing {
            json!({
                "present": true,
                "source": "repo_root",
                "truncated": pkg.docs.contributing_truncated,
                "kept_lines": pkg.docs.contributing_kept_lines,
                "total_lines": pkg.docs.contributing_total_lines,
                "content": content,
                "browse_uri": pkg.doc_contents.contributing_browse_uri,
                "raw_uri": pkg.doc_contents.contributing_raw_uri,
            })
        } else {
            absent_doc_json()
        }
    } else {
        Value::Null
    };

    ok_json(&json!({
        "distro": distro.name,
        "package": pkg.name,
        "repo": pkg.repo,
        "readme": readme_val,
        "changelog": changelog_val,
        "contributing": contributing_val,
    }))
}

fn absent_doc_json() -> Value {
    json!({
        "present": false,
        "source": null,
        "truncated": false,
        "kept_lines": null,
        "total_lines": null,
        "content": null,
        "browse_uri": null,
        "raw_uri": null,
    })
}

fn handle_get_package_dependencies(
    snapshot: &CatalogSnapshot,
    args: GetPackageDependenciesArgs,
) -> CallToolResult {
    let direction = args.direction.as_deref().unwrap_or("both");
    if !matches!(direction, "forward" | "reverse" | "both") {
        return tool_error(
            "INVALID_ARGUMENT",
            format!("direction must be 'forward', 'reverse', or 'both', got '{direction}'"),
        );
    }
    let depth = args.depth.unwrap_or(1);
    if !(1..=3).contains(&depth) {
        return tool_error(
            "INVALID_ARGUMENT",
            format!("depth must be between 1 and 3, got {depth}"),
        );
    }
    let limit = args.limit.unwrap_or(100);
    if !(1..=500).contains(&limit) {
        return tool_error(
            "INVALID_ARGUMENT",
            format!("limit must be between 1 and 500, got {limit}"),
        );
    }
    let offset = args.offset.unwrap_or(0);
    if offset < 0 {
        return tool_error(
            "INVALID_ARGUMENT",
            format!("offset must be >= 0, got {offset}"),
        );
    }
    let max_depth = depth as usize;
    let limit_u = limit as usize;
    let offset_u = offset as usize;

    let distro = match snapshot.resolve_distro(args.distro.as_deref()) {
        Ok(d) => d,
        Err(msg) => return tool_error("NOT_FOUND", msg),
    };
    let Some(start_pkg) = distro.get_package(&args.package) else {
        return tool_error(
            "NOT_FOUND",
            format!(
                "package '{}' not found in distribution '{}'",
                args.package, distro.name
            ),
        );
    };

    let forward_val = if matches!(direction, "forward" | "both") {
        // BFS over `dependencies.ros` matching contract §4.5
        let mut visited_depth: BTreeMap<String, usize> = BTreeMap::new();
        let mut visited_tags: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
        let mut system_deps: BTreeSet<String> =
            start_pkg.dependencies.system.iter().cloned().collect();

        let mut seen: BTreeSet<String> = BTreeSet::new();
        seen.insert(start_pkg.name.clone());
        let mut queue: VecDeque<(String, usize)> = VecDeque::new();
        queue.push_back((start_pkg.name.clone(), 0));

        while let Some((cur_name, d)) = queue.pop_front() {
            if d >= max_depth {
                continue;
            }
            let Some(cur_pkg) = distro.get_package(&cur_name) else {
                continue;
            };
            for nxt in &cur_pkg.dependencies.ros {
                if let Some(nxt_pkg) = distro.get_package(nxt) {
                    let roles = cur_pkg.dependencies.by_tag.roles_for(nxt);
                    if seen.insert(nxt.clone()) {
                        visited_depth.insert(nxt.clone(), d + 1);
                        visited_tags.entry(nxt.clone()).or_default().extend(roles);
                        if d + 1 < max_depth {
                            system_deps.extend(nxt_pkg.dependencies.system.iter().cloned());
                        }
                        queue.push_back((nxt.clone(), d + 1));
                    } else if visited_depth.get(nxt) == Some(&(d + 1)) {
                        visited_tags.entry(nxt.clone()).or_default().extend(roles);
                    }
                }
            }
        }

        let mut ros_items: Vec<(usize, String, Vec<String>)> = visited_depth
            .into_iter()
            .map(|(name, d)| {
                let tags: Vec<String> = visited_tags
                    .remove(&name)
                    .map(|s| s.into_iter().collect())
                    .unwrap_or_default();
                (d, name, tags)
            })
            .collect();
        ros_items.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));

        let total_ros = ros_items.len();
        let ros_json: Vec<Value> = ros_items
            .into_iter()
            .skip(offset_u)
            .take(limit_u)
            .map(|(d, name, tags)| {
                json!({
                    "name": name,
                    "depth": d,
                    "tags": tags,
                })
            })
            .collect();
        let (fwd_has_more, fwd_next_offset) = pagination_flags(offset_u, ros_json.len(), total_ros);
        let sys_json: Vec<String> = system_deps.into_iter().collect();

        json!({
            "total_ros": total_ros,
            "has_more": fwd_has_more,
            "next_offset": fwd_next_offset,
            "ros": ros_json,
            "system": sys_json,
            "by_tag": start_pkg.dependencies.by_tag,
        })
    } else {
        Value::Null
    };

    let reverse_val = if matches!(direction, "reverse" | "both") {
        let mut visited_depth: BTreeMap<String, usize> = BTreeMap::new();
        let mut seen: BTreeSet<String> = BTreeSet::new();
        seen.insert(start_pkg.name.clone());
        let mut queue: VecDeque<(String, usize)> = VecDeque::new();
        queue.push_back((start_pkg.name.clone(), 0));

        while let Some((cur_name, d)) = queue.pop_front() {
            if d >= max_depth {
                continue;
            }
            let Some(cur_pkg) = distro.get_package(&cur_name) else {
                continue;
            };
            for nxt in &cur_pkg.dependants {
                if distro.get_package(nxt).is_some() && seen.insert(nxt.clone()) {
                    visited_depth.insert(nxt.clone(), d + 1);
                    queue.push_back((nxt.clone(), d + 1));
                }
            }
        }

        let mut rev_items: Vec<(usize, String)> =
            visited_depth.into_iter().map(|(n, d)| (d, n)).collect();
        rev_items.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));

        let total_dependants = rev_items.len();
        let dependants_json: Vec<Value> = rev_items
            .into_iter()
            .skip(offset_u)
            .take(limit_u)
            .map(|(d, name)| {
                json!({
                    "name": name,
                    "depth": d,
                })
            })
            .collect();
        let (rev_has_more, rev_next_offset) =
            pagination_flags(offset_u, dependants_json.len(), total_dependants);

        json!({
            "total_dependants": total_dependants,
            "has_more": rev_has_more,
            "next_offset": rev_next_offset,
            "dependants": dependants_json,
        })
    } else {
        Value::Null
    };

    ok_json(&json!({
        "distro": distro.name,
        "package": start_pkg.name,
        "direction": direction,
        "depth": depth,
        "offset": offset_u,
        "limit": limit_u,
        "forward": forward_val,
        "reverse": reverse_val,
    }))
}

fn handle_search_interfaces(
    snapshot: &CatalogSnapshot,
    search: &dyn SearchBackend,
    args: SearchInterfacesArgs,
) -> CallToolResult {
    let limit = args.limit.unwrap_or(20);
    if !(1..=100).contains(&limit) {
        return tool_error(
            "INVALID_ARGUMENT",
            format!("limit must be between 1 and 100, got {limit}"),
        );
    }
    let offset = args.offset.unwrap_or(0);
    if offset < 0 {
        return tool_error(
            "INVALID_ARGUMENT",
            format!("offset must be >= 0, got {offset}"),
        );
    }
    let limit_u = limit as usize;
    let offset_u = offset as usize;

    let normalized_kind = match args.kind.as_deref() {
        None => None,
        Some(k) => {
            let lower = k.to_ascii_lowercase();
            if !VALID_INTERFACE_KINDS.contains(&lower.as_str()) {
                return tool_error(
                    "INVALID_ARGUMENT",
                    format!("kind must be one of [msg, srv, action, launch], got '{k}'"),
                );
            }
            Some(lower)
        }
    };

    let distro = match snapshot.resolve_distro(args.distro.as_deref()) {
        Ok(d) => d,
        Err(msg) => return tool_error("NOT_FOUND", msg),
    };

    let res = search.search_interfaces(
        distro,
        &InterfaceSearchQuery {
            query: args.query.clone(),
            kind: normalized_kind.clone(),
            limit: limit_u,
            offset: offset_u,
        },
    );

    let results: Vec<Value> = res
        .hits
        .into_iter()
        .map(|hit| {
            let iface = &distro.interfaces[hit.interface_idx];
            let definition_val = if args.include_content {
                iface.definition.clone()
            } else {
                None
            };
            let launch_summary_val = if args.include_content {
                parse_optional_json(iface.launch_summary_json.as_deref())
            } else {
                Value::Null
            };
            json!({
                "package": iface.package,
                "repo": iface.repo,
                "kind": iface.kind,
                "name": iface.name,
                "path": iface.path,
                "browse_uri": iface.browse_uri,
                "raw_uri": iface.raw_uri,
                "has_definition": iface.has_definition,
                "has_summary": iface.has_summary,
                "definition": definition_val,
                "launch_summary": launch_summary_val,
                "score": hit.score,
            })
        })
        .collect();

    let (has_more, next_offset) = pagination_flags(offset_u, results.len(), res.total_matches);

    ok_json(&json!({
        "distro": distro.name,
        "query": args.query,
        "kind": normalized_kind,
        "total_matches": res.total_matches,
        "offset": offset_u,
        "limit": limit_u,
        "has_more": has_more,
        "next_offset": next_offset,
        "results": results,
    }))
}

fn handle_search_repos(
    snapshot: &CatalogSnapshot,
    search: &dyn SearchBackend,
    args: SearchReposArgs,
) -> CallToolResult {
    let limit = args.limit.unwrap_or(10);
    if !(1..=100).contains(&limit) {
        return tool_error(
            "INVALID_ARGUMENT",
            format!("limit must be between 1 and 100, got {limit}"),
        );
    }
    let offset = args.offset.unwrap_or(0);
    if offset < 0 {
        return tool_error(
            "INVALID_ARGUMENT",
            format!("offset must be >= 0, got {offset}"),
        );
    }
    let limit_u = limit as usize;
    let offset_u = offset as usize;

    let distro = match snapshot.resolve_distro(args.distro.as_deref()) {
        Ok(d) => d,
        Err(msg) => return tool_error("NOT_FOUND", msg),
    };

    let res = search.search_repos(
        distro,
        &RepoSearchFilter {
            query: args.query.clone(),
            tag: args.tag,
            status: args.status,
            released_only: args.released_only,
            limit: limit_u,
            offset: offset_u,
        },
    );

    let results: Vec<Value> = res
        .hits
        .into_iter()
        .map(|hit| {
            let r = &distro.repos[hit.repo_idx];
            json!({
                "name": r.name,
                "uri": r.uri,
                "vcs_type": r.vcs_type,
                "version": r.version,
                "ref": r.git_ref,
                "released": r.released,
                "status": r.status,
                "stars": r.stars,
                "tags": r.tags,
                "description": r.description,
                "last_commit_time": r.last_commit_time,
                "packages_count": r.packages.len(),
                "packages": r.packages,
                "failed": r.failed_info.is_some(),
                "release_failure_count": r.release_failures.len(),
                "score": hit.score,
            })
        })
        .collect();

    let (has_more, next_offset) = pagination_flags(offset_u, results.len(), res.total_matches);

    ok_json(&json!({
        "distro": distro.name,
        "query": args.query,
        "total_matches": res.total_matches,
        "offset": offset_u,
        "limit": limit_u,
        "has_more": has_more,
        "next_offset": next_offset,
        "results": results,
    }))
}

fn handle_get_repo(snapshot: &CatalogSnapshot, args: GetRepoArgs) -> CallToolResult {
    let distro = match snapshot.resolve_distro(args.distro.as_deref()) {
        Ok(d) => d,
        Err(msg) => return tool_error("NOT_FOUND", msg),
    };
    let Some(repo) = distro.get_repo(&args.repo) else {
        return tool_error(
            "NOT_FOUND",
            format!(
                "repository '{}' not found in distribution '{}'",
                args.repo, distro.name
            ),
        );
    };
    ok_json(&build_get_repo_json(distro, repo))
}

fn handle_compare_package_distros(
    snapshot: &CatalogSnapshot,
    args: ComparePackageDistrosArgs,
) -> CallToolResult {
    let mut present_in: Vec<String> = Vec::new();
    let mut distros_map = serde_json::Map::new();

    for (d_name, d_cat) in &snapshot.distros {
        if let Some(pkg) = d_cat.get_package(&args.package) {
            present_in.push(d_name.clone());
            distros_map.insert(
                d_name.clone(),
                json!({
                    "present": true,
                    "version": pkg.version,
                    "released": pkg.released,
                    "release_version": pkg.release_version,
                    "deprecated": pkg.deprecated,
                    "is_deprecated": pkg.is_deprecated,
                    "repo": pkg.repo,
                    "vcs_version": pkg.repo_metadata.version,
                    "ref": pkg.repo_metadata.git_ref,
                    "build_type": pkg.build_type,
                    "last_commit_time": pkg.repo_metadata.last_commit_time,
                }),
            );
        } else {
            distros_map.insert(
                d_name.clone(),
                json!({
                    "present": false,
                    "version": null,
                    "released": false,
                    "release_version": null,
                    "deprecated": null,
                    "is_deprecated": false,
                    "repo": null,
                    "vcs_version": null,
                    "ref": null,
                    "build_type": null,
                    "last_commit_time": null,
                }),
            );
        }
    }

    if present_in.is_empty() {
        return tool_error(
            "NOT_FOUND",
            format!(
                "package '{}' was not found in any loaded distribution",
                args.package
            ),
        );
    }

    ok_json(&json!({
        "package": args.package,
        "present_in": present_in,
        "distros": distros_map,
    }))
}

fn handle_get_interface_details(
    snapshot: &CatalogSnapshot,
    args: GetInterfaceDetailsArgs,
) -> CallToolResult {
    let distro = match snapshot.resolve_distro(args.distro.as_deref()) {
        Ok(d) => d,
        Err(msg) => return tool_error("NOT_FOUND", msg),
    };
    if distro.get_package(&args.package).is_none() {
        return tool_error(
            "NOT_FOUND",
            format!(
                "package '{}' not found in distribution '{}'",
                args.package, distro.name
            ),
        );
    }
    let Some(iface) = distro.get_interface(&args.package, &args.path) else {
        return tool_error(
            "NOT_FOUND",
            format!(
                "interface '{}' not found in package '{}' (distribution '{}')",
                args.path, args.package, distro.name
            ),
        );
    };

    ok_json(&json!({
        "distro": distro.name,
        "package": iface.package,
        "repo": iface.repo,
        "kind": iface.kind,
        "name": iface.name,
        "path": iface.path,
        "browse_uri": iface.browse_uri,
        "raw_uri": iface.raw_uri,
        "definition": iface.definition,
        "launch_summary": parse_optional_json(iface.launch_summary_json.as_deref()),
    }))
}

fn handle_search_plugins(
    snapshot: &CatalogSnapshot,
    search: &dyn SearchBackend,
    args: SearchPluginsArgs,
) -> CallToolResult {
    let limit = args.limit.unwrap_or(20);
    if !(1..=100).contains(&limit) {
        return tool_error(
            "INVALID_ARGUMENT",
            format!("limit must be between 1 and 100, got {limit}"),
        );
    }
    let offset = args.offset.unwrap_or(0);
    if offset < 0 {
        return tool_error(
            "INVALID_ARGUMENT",
            format!("offset must be >= 0, got {offset}"),
        );
    }
    let limit_u = limit as usize;
    let offset_u = offset as usize;

    let distro = match snapshot.resolve_distro(args.distro.as_deref()) {
        Ok(d) => d,
        Err(msg) => return tool_error("NOT_FOUND", msg),
    };

    let res = search.search_plugins(
        distro,
        &PluginSearchFilter {
            query: args.query.clone(),
            base_class_type: args.base_class_type.clone(),
            package: args.package.clone(),
            limit: limit_u,
            offset: offset_u,
        },
    );

    let results: Vec<Value> = res
        .hits
        .into_iter()
        .map(|hit| {
            let p = &distro.plugin_classes[hit.plugin_idx];
            json!({
                "package": p.package,
                "repo": p.repo,
                "xml_path": p.xml_path,
                "library_path": p.library_path,
                "name": p.name,
                "type": p.class_type,
                "base_class_type": p.base_class_type,
                "description": p.description,
                "browse_uri": p.browse_uri,
                "raw_uri": p.raw_uri,
                "score": hit.score,
            })
        })
        .collect();

    let (has_more, next_offset) = pagination_flags(offset_u, results.len(), res.total_matches);

    ok_json(&json!({
        "distro": distro.name,
        "query": args.query,
        "base_class_type": args.base_class_type,
        "package": args.package,
        "total_matches": res.total_matches,
        "offset": offset_u,
        "limit": limit_u,
        "has_more": has_more,
        "next_offset": next_offset,
        "results": results,
    }))
}

fn handle_search_system_dependencies(
    snapshot: &CatalogSnapshot,
    search: &dyn SearchBackend,
    args: SearchSystemDependenciesArgs,
) -> CallToolResult {
    let limit = args.limit.unwrap_or(20);
    if !(1..=100).contains(&limit) {
        return tool_error(
            "INVALID_ARGUMENT",
            format!("limit must be between 1 and 100, got {limit}"),
        );
    }
    let offset = args.offset.unwrap_or(0);
    if offset < 0 {
        return tool_error(
            "INVALID_ARGUMENT",
            format!("offset must be >= 0, got {offset}"),
        );
    }
    let limit_u = limit as usize;
    let offset_u = offset as usize;

    let distro = match snapshot.resolve_distro(args.distro.as_deref()) {
        Ok(d) => d,
        Err(msg) => return tool_error("NOT_FOUND", msg),
    };

    if !distro.has_rosdep {
        return ok_json(&json!({
            "distro": distro.name,
            "query": args.query,
            "has_rosdep": false,
            "total_matches": 0,
            "offset": offset_u,
            "limit": limit_u,
            "has_more": false,
            "next_offset": null,
            "results": [],
        }));
    }

    let res = search.search_system_dependencies(
        distro,
        &RosdepSearchFilter {
            query: args.query.clone(),
            os_name: args.os_name,
            os_version: args.os_version,
            installer: args.installer,
            used_only: args.used_only,
            limit: limit_u,
            offset: offset_u,
        },
    );

    let results: Vec<Value> = res
        .hits
        .into_iter()
        .map(|hit| {
            let rec = &distro.rosdeps[hit.rosdep_idx];
            let sample_packages: Vec<&str> =
                rec.dependants.iter().take(5).map(String::as_str).collect();
            json!({
                "key": rec.key,
                "description": rec.description,
                "platforms": rec.platforms,
                "installers": rec.installers,
                "dependants_count": rec.dependants_count,
                "sample_packages": sample_packages,
                "score": hit.score,
            })
        })
        .collect();

    let (has_more, next_offset) = pagination_flags(offset_u, results.len(), res.total_matches);

    ok_json(&json!({
        "distro": distro.name,
        "query": args.query,
        "has_rosdep": true,
        "total_matches": res.total_matches,
        "offset": offset_u,
        "limit": limit_u,
        "has_more": has_more,
        "next_offset": next_offset,
        "results": results,
    }))
}

pub fn build_get_system_dependency_json(
    distro: &DistroCatalog,
    rec: &RosdepRecord,
    os_name: Option<&str>,
    os_version: Option<&str>,
    dependants_limit: usize,
    dependants_offset: usize,
) -> Value {
    let resolved_full =
        serde_json::from_str::<Value>(&rec.resolved_json).unwrap_or_else(|_| json!({}));
    let resolved = filter_rosdep_resolved(&resolved_full, os_name, os_version);
    let raw = parse_optional_json(rec.raw_json.as_deref());

    let total_dependants = rec.dependants.len();
    let packages: Vec<&str> = rec
        .dependants
        .iter()
        .skip(dependants_offset)
        .take(dependants_limit)
        .map(String::as_str)
        .collect();
    let (has_more, next_offset) =
        pagination_flags(dependants_offset, packages.len(), total_dependants);

    json!({
        "distro": distro.name,
        "key": rec.key,
        "description": rec.description,
        "platforms": rec.platforms,
        "installers": rec.installers,
        "resolved": resolved,
        "raw": raw,
        "dependants": {
            "total_dependants": total_dependants,
            "offset": dependants_offset,
            "limit": dependants_limit,
            "has_more": has_more,
            "next_offset": next_offset,
            "packages": packages,
        },
    })
}

fn handle_get_system_dependency(
    snapshot: &CatalogSnapshot,
    args: GetSystemDependencyArgs,
) -> CallToolResult {
    let dependants_limit = args.dependants_limit.unwrap_or(100);
    if !(1..=500).contains(&dependants_limit) {
        return tool_error(
            "INVALID_ARGUMENT",
            format!("dependants_limit must be between 1 and 500, got {dependants_limit}"),
        );
    }
    let dependants_offset = args.dependants_offset.unwrap_or(0);
    if dependants_offset < 0 {
        return tool_error(
            "INVALID_ARGUMENT",
            format!("dependants_offset must be >= 0, got {dependants_offset}"),
        );
    }
    let limit_u = dependants_limit as usize;
    let offset_u = dependants_offset as usize;

    let distro = match snapshot.resolve_distro(args.distro.as_deref()) {
        Ok(d) => d,
        Err(msg) => return tool_error("NOT_FOUND", msg),
    };
    if !distro.has_rosdep {
        return tool_error(
            "NOT_FOUND",
            format!(
                "distribution '{}' does not contain rosdep_resources",
                distro.name
            ),
        );
    }
    let Some(rec) = distro.get_rosdep(&args.key) else {
        return tool_error(
            "NOT_FOUND",
            format!(
                "rosdep key '{}' not found in distribution '{}'",
                args.key, distro.name
            ),
        );
    };

    ok_json(&build_get_system_dependency_json(
        distro,
        rec,
        args.os_name.as_deref(),
        args.os_version.as_deref(),
        limit_u,
        offset_u,
    ))
}

// ---------------------------------------------------------------------------
// rmcp ServerHandler Implementation
// ---------------------------------------------------------------------------

impl ServerHandler for RosDistroMcpServer {
    fn get_info(&self) -> ServerConfig {
        let caps = ServerCapabilities::builder()
            .enable_tools()
            .enable_resources()
            .enable_prompts()
            .build();
        ServerConfig::new(caps)
            .with_server_info(Implementation::new(
                "rosdistro-mcp",
                env!("CARGO_PKG_VERSION"),
            ))
            .with_instructions(
                "Self-contained ROS Distro Format 3 Extended Cache MCP Server. Use search_packages, search_interfaces, search_plugins, and search_system_dependencies to discover existing ROS packages, interfaces, plugins, and OS/Python system dependencies; then inspect candidates with get_package, get_package_docs, get_interface_details, get_package_dependencies, get_system_dependency, get_repo, and compare_package_distros.",
            )
    }

    async fn list_tools(
        &self,
        _request: Option<PaginatedRequestParams>,
        _context: RequestContext<RoleServer>,
    ) -> Result<ListToolsResult, McpError> {
        Ok(ListToolsResult::with_all_items((*self.tools).clone()))
    }

    fn get_tool(&self, name: &str) -> Option<Tool> {
        self.tools.iter().find(|t| t.name == name).cloned()
    }

    async fn call_tool(
        &self,
        request: CallToolRequestParams,
        _context: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, McpError> {
        let live = self.require_live()?;
        let snapshot = &live.snapshot;
        let search = live.search.as_ref();

        let result = match request.name.as_ref() {
            "list_distros" => ok_json(&build_list_distros_json(snapshot)),
            "search_packages" => match parse_tool_args::<SearchPackagesArgs>(request.arguments) {
                Ok(args) => handle_search_packages(snapshot, search, args),
                Err(err_res) => err_res,
            },
            "get_package" => match parse_tool_args::<GetPackageArgs>(request.arguments) {
                Ok(args) => handle_get_package(snapshot, args),
                Err(err_res) => err_res,
            },
            "get_package_docs" => match parse_tool_args::<GetPackageDocsArgs>(request.arguments) {
                Ok(args) => handle_get_package_docs(snapshot, args),
                Err(err_res) => err_res,
            },
            "get_package_dependencies" => {
                match parse_tool_args::<GetPackageDependenciesArgs>(request.arguments) {
                    Ok(args) => handle_get_package_dependencies(snapshot, args),
                    Err(err_res) => err_res,
                }
            }
            "search_interfaces" => {
                match parse_tool_args::<SearchInterfacesArgs>(request.arguments) {
                    Ok(args) => handle_search_interfaces(snapshot, search, args),
                    Err(err_res) => err_res,
                }
            }
            "search_repos" => match parse_tool_args::<SearchReposArgs>(request.arguments) {
                Ok(args) => handle_search_repos(snapshot, search, args),
                Err(err_res) => err_res,
            },
            "get_repo" => match parse_tool_args::<GetRepoArgs>(request.arguments) {
                Ok(args) => handle_get_repo(snapshot, args),
                Err(err_res) => err_res,
            },
            "compare_package_distros" => {
                match parse_tool_args::<ComparePackageDistrosArgs>(request.arguments) {
                    Ok(args) => handle_compare_package_distros(snapshot, args),
                    Err(err_res) => err_res,
                }
            }
            "get_interface_details" => {
                match parse_tool_args::<GetInterfaceDetailsArgs>(request.arguments) {
                    Ok(args) => handle_get_interface_details(snapshot, args),
                    Err(err_res) => err_res,
                }
            }
            "search_plugins" => match parse_tool_args::<SearchPluginsArgs>(request.arguments) {
                Ok(args) => handle_search_plugins(snapshot, search, args),
                Err(err_res) => err_res,
            },
            "search_system_dependencies" => {
                match parse_tool_args::<SearchSystemDependenciesArgs>(request.arguments) {
                    Ok(args) => handle_search_system_dependencies(snapshot, search, args),
                    Err(err_res) => err_res,
                }
            }
            "get_system_dependency" => {
                match parse_tool_args::<GetSystemDependencyArgs>(request.arguments) {
                    Ok(args) => handle_get_system_dependency(snapshot, args),
                    Err(err_res) => err_res,
                }
            }
            unknown => {
                return Err(McpError::invalid_params(
                    format!("unknown tool '{unknown}'"),
                    None,
                ));
            }
        };

        Ok(CallToolResponse::Complete(result))
    }

    async fn list_resources(
        &self,
        _request: Option<PaginatedRequestParams>,
        _context: RequestContext<RoleServer>,
    ) -> Result<ListResourcesResult, McpError> {
        Ok(ListResourcesResult::with_all_items(
            (*self.resources).clone(),
        ))
    }

    async fn list_resource_templates(
        &self,
        _request: Option<PaginatedRequestParams>,
        _context: RequestContext<RoleServer>,
    ) -> Result<ListResourceTemplatesResult, McpError> {
        Ok(ListResourceTemplatesResult::with_all_items(
            (*self.resource_templates).clone(),
        ))
    }

    async fn read_resource(
        &self,
        request: ReadResourceRequestParams,
        _context: RequestContext<RoleServer>,
    ) -> Result<ReadResourceResponse, McpError> {
        let live = self.require_live()?;
        let snapshot = &live.snapshot;
        let uri = request.uri.as_str();

        if uri == "ros://distros" {
            let text = serde_json::to_string(&build_list_distros_json(snapshot))
                .map_err(|e| McpError::internal_error(e.to_string(), None))?;
            return Ok(ReadResourceResponse::Complete(ReadResourceResult::new(
                vec![ResourceContents::TextResourceContents {
                    uri: request.uri,
                    mime_type: Some("application/json".to_string()),
                    text,
                    meta: None,
                }],
            )));
        }

        let Some(rest) = uri.strip_prefix("ros://distro/") else {
            return Err(McpError::resource_not_found(
                format!("unsupported resource URI: {uri}"),
                None,
            ));
        };

        let parts: Vec<&str> = rest.split('/').collect();
        match parts.as_slice() {
            [distro_name, "package", pkg_name] => {
                let distro = snapshot.distros.get(*distro_name).ok_or_else(|| {
                    McpError::resource_not_found(
                        format!("distribution '{distro_name}' not found"),
                        None,
                    )
                })?;
                let pkg = distro.get_package(pkg_name).ok_or_else(|| {
                    McpError::resource_not_found(
                        format!("package '{pkg_name}' not found in '{distro_name}'"),
                        None,
                    )
                })?;
                let text = serde_json::to_string(&build_get_package_json(pkg))
                    .map_err(|e| McpError::internal_error(e.to_string(), None))?;
                Ok(ReadResourceResponse::Complete(ReadResourceResult::new(
                    vec![ResourceContents::TextResourceContents {
                        uri: request.uri,
                        mime_type: Some("application/json".to_string()),
                        text,
                        meta: None,
                    }],
                )))
            }
            [distro_name, "package", pkg_name, "readme"] => {
                let distro = snapshot.distros.get(*distro_name).ok_or_else(|| {
                    McpError::resource_not_found(
                        format!("distribution '{distro_name}' not found"),
                        None,
                    )
                })?;
                let pkg = distro.get_package(pkg_name).ok_or_else(|| {
                    McpError::resource_not_found(
                        format!("package '{pkg_name}' not found in '{distro_name}'"),
                        None,
                    )
                })?;
                let readme = pkg.doc_contents.readme.as_ref().ok_or_else(|| {
                    McpError::resource_not_found(
                        format!("no cached README for '{pkg_name}' in '{distro_name}'"),
                        None,
                    )
                })?;
                Ok(ReadResourceResponse::Complete(ReadResourceResult::new(
                    vec![ResourceContents::TextResourceContents {
                        uri: request.uri,
                        mime_type: Some("text/markdown".to_string()),
                        text: readme.clone(),
                        meta: None,
                    }],
                )))
            }
            [distro_name, "package", pkg_name, "changelog"] => {
                let distro = snapshot.distros.get(*distro_name).ok_or_else(|| {
                    McpError::resource_not_found(
                        format!("distribution '{distro_name}' not found"),
                        None,
                    )
                })?;
                let pkg = distro.get_package(pkg_name).ok_or_else(|| {
                    McpError::resource_not_found(
                        format!("package '{pkg_name}' not found in '{distro_name}'"),
                        None,
                    )
                })?;
                let changelog = pkg.doc_contents.changelog.as_ref().ok_or_else(|| {
                    McpError::resource_not_found(
                        format!("no cached CHANGELOG for '{pkg_name}' in '{distro_name}'"),
                        None,
                    )
                })?;
                Ok(ReadResourceResponse::Complete(ReadResourceResult::new(
                    vec![ResourceContents::TextResourceContents {
                        uri: request.uri,
                        mime_type: Some("text/plain".to_string()),
                        text: changelog.clone(),
                        meta: None,
                    }],
                )))
            }
            [distro_name, "repo", repo_name] => {
                let distro = snapshot.distros.get(*distro_name).ok_or_else(|| {
                    McpError::resource_not_found(
                        format!("distribution '{distro_name}' not found"),
                        None,
                    )
                })?;
                let repo = distro.get_repo(repo_name).ok_or_else(|| {
                    McpError::resource_not_found(
                        format!("repository '{repo_name}' not found in '{distro_name}'"),
                        None,
                    )
                })?;
                let text = serde_json::to_string(&build_get_repo_json(distro, repo))
                    .map_err(|e| McpError::internal_error(e.to_string(), None))?;
                Ok(ReadResourceResponse::Complete(ReadResourceResult::new(
                    vec![ResourceContents::TextResourceContents {
                        uri: request.uri,
                        mime_type: Some("application/json".to_string()),
                        text,
                        meta: None,
                    }],
                )))
            }
            [distro_name, "package", pkg_name, "interface", kind, name] => {
                let distro = snapshot.distros.get(*distro_name).ok_or_else(|| {
                    McpError::resource_not_found(
                        format!("distribution '{distro_name}' not found"),
                        None,
                    )
                })?;
                if distro.get_package(pkg_name).is_none() {
                    return Err(McpError::resource_not_found(
                        format!("package '{pkg_name}' not found in '{distro_name}'"),
                        None,
                    ));
                }
                let kind_lower = kind.to_ascii_lowercase();
                if !VALID_INTERFACE_KINDS.contains(&kind_lower.as_str()) {
                    return Err(McpError::resource_not_found(
                        format!("unsupported interface kind '{kind}'"),
                        None,
                    ));
                }
                let iface = distro
                    .get_interface_by_kind_and_name(pkg_name, &kind_lower, name)
                    .ok_or_else(|| {
                        McpError::resource_not_found(
                            format!(
                                "interface '{kind}/{name}' not found in package '{pkg_name}' ('{distro_name}')"
                            ),
                            None,
                        )
                    })?;
                if kind_lower == "launch" {
                    let summary = iface.launch_summary_json.as_ref().ok_or_else(|| {
                        McpError::resource_not_found(
                            format!(
                                "no cached launch_summary for '{pkg_name}' interface '{name}' in '{distro_name}'"
                            ),
                            None,
                        )
                    })?;
                    Ok(ReadResourceResponse::Complete(ReadResourceResult::new(
                        vec![ResourceContents::TextResourceContents {
                            uri: request.uri,
                            mime_type: Some("application/json".to_string()),
                            text: summary.clone(),
                            meta: None,
                        }],
                    )))
                } else {
                    let def = iface.definition.as_ref().ok_or_else(|| {
                        McpError::resource_not_found(
                            format!(
                                "no cached definition for '{pkg_name}' interface '{kind}/{name}' in '{distro_name}'"
                            ),
                            None,
                        )
                    })?;
                    Ok(ReadResourceResponse::Complete(ReadResourceResult::new(
                        vec![ResourceContents::TextResourceContents {
                            uri: request.uri,
                            mime_type: Some("text/plain".to_string()),
                            text: def.clone(),
                            meta: None,
                        }],
                    )))
                }
            }
            [distro_name, "system_dep", key] => {
                let distro = snapshot.distros.get(*distro_name).ok_or_else(|| {
                    McpError::resource_not_found(
                        format!("distribution '{distro_name}' not found"),
                        None,
                    )
                })?;
                if !distro.has_rosdep {
                    return Err(McpError::resource_not_found(
                        format!("distribution '{distro_name}' does not contain rosdep_resources"),
                        None,
                    ));
                }
                let rec = distro.get_rosdep(key).ok_or_else(|| {
                    McpError::resource_not_found(
                        format!("rosdep key '{key}' not found in '{distro_name}'"),
                        None,
                    )
                })?;
                let text = serde_json::to_string(&build_get_system_dependency_json(
                    distro, rec, None, None, 100, 0,
                ))
                .map_err(|e| McpError::internal_error(e.to_string(), None))?;
                Ok(ReadResourceResponse::Complete(ReadResourceResult::new(
                    vec![ResourceContents::TextResourceContents {
                        uri: request.uri,
                        mime_type: Some("application/json".to_string()),
                        text,
                        meta: None,
                    }],
                )))
            }
            _ => Err(McpError::resource_not_found(
                format!("unknown resource URI pattern: {uri}"),
                None,
            )),
        }
    }

    async fn list_prompts(
        &self,
        _request: Option<PaginatedRequestParams>,
        _context: RequestContext<RoleServer>,
    ) -> Result<ListPromptsResult, McpError> {
        Ok(ListPromptsResult::with_all_items((*self.prompts).clone()))
    }

    async fn get_prompt(
        &self,
        request: GetPromptRequestParams,
        _context: RequestContext<RoleServer>,
    ) -> Result<GetPromptResponse, McpError> {
        let args = request.arguments.unwrap_or_default();
        let get_str = |key: &str| -> Option<String> {
            args.get(key)
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(ToString::to_string)
        };

        match request.name.as_str() {
            "find_existing_ros_packages" => {
                let task_description = get_str("task_description").ok_or_else(|| {
                    McpError::invalid_params("missing required argument 'task_description'", None)
                })?;
                let distro = get_str("distro").unwrap_or_else(|| "rolling".to_string());

                let prompt_text = format!(
                    "Find existing ROS packages in distribution `{distro}` that solve the following task before writing custom code:\n\n\
                     Task: {task_description}\n\n\
                     Follow this discovery workflow:\n\
                     1. Call `search_packages(query=\"{task_description}\", distro=\"{distro}\", exclude_deprecated=true)` to identify candidate packages.\n\
                     2. Call `search_interfaces(query=\"{task_description}\", distro=\"{distro}\")` and `get_interface_details` to inspect standard `.msg`, `.srv`, `.action`, and launch files.\n\
                     3. Call `search_plugins(query=\"{task_description}\", distro=\"{distro}\")` if pluginlib extension points (e.g., controllers, planners, perception nodelets) may already exist.\n\
                     4. Call `search_system_dependencies(query=\"{task_description}\", distro=\"{distro}\")` and `get_system_dependency` to see underlying OS/Python dependencies and ROS packages already wrapping them.\n\
                     5. For the top 2–4 candidates, inspect full details with `get_package(package=..., distro=\"{distro}\")` and documentation via `get_package_docs(package=..., distro=\"{distro}\", include_readme=true)`.\n\
                     6. Verify dependency footprint and ecosystem adoption using `get_package_dependencies(package=..., distro=\"{distro}\", direction=\"both\", depth=1)`.\n\
                     7. Check release status (`released`), deprecation status (`is_deprecated`), maintenance status, license, stars, and commit recency before recommending reuse or proposing custom code."
                );

                Ok(GetPromptResponse::Complete(
                    GetPromptResult::new(vec![PromptMessage::new_text(Role::User, prompt_text)])
                        .with_description(format!(
                            "Discover existing ROS packages in '{distro}' for: {task_description}"
                        )),
                ))
            }
            "assess_package_suitability" => {
                let package = get_str("package").ok_or_else(|| {
                    McpError::invalid_params("missing required argument 'package'", None)
                })?;
                let distro = get_str("distro").unwrap_or_else(|| "rolling".to_string());

                let prompt_text = format!(
                    "Perform a thorough suitability assessment of the ROS package `{package}` in distribution `{distro}`.\n\n\
                     Gather evidence using these tools:\n\
                     1. `get_package(package=\"{package}\", distro=\"{distro}\")` — check version, build_type, licenses, maintainers, released status, deprecation status (`is_deprecated` / `deprecated`), core_tier, dependants_count, plugins, plugin_classes, and interfaces.\n\
                     2. `compare_package_distros(package=\"{package}\")` — verify cross-distro availability and version/maintenance trajectory.\n\
                     3. `get_repo(repo=<pkg.repo>, distro=\"{distro}\")` — evaluate repository maintenance status, stars, commit recency (`last_commit_time`), and whether crawl failures (`failed_info`) occurred.\n\
                     4. `get_package_dependencies(package=\"{package}\", distro=\"{distro}\", direction=\"both\", depth=2)` — review ROS and system dependencies as well as downstream ecosystem adoption (`dependants`).\n\
                     5. `get_package_docs(package=\"{package}\", distro=\"{distro}\", include_readme=true, include_changelog=true)` — inspect usage clarity and recent changelog activity.\n\n\
                     Conclude with a clear recommendation (Adopt / Adopt with Caution / Avoid) summarizing release health, deprecation risk, license compatibility, maintenance activity, and dependency risk."
                );

                Ok(GetPromptResponse::Complete(
                    GetPromptResult::new(vec![PromptMessage::new_text(Role::User, prompt_text)])
                        .with_description(format!(
                            "Assess suitability of ROS package '{package}' in '{distro}'"
                        )),
                ))
            }
            "compose_ros_application" => {
                let goal = get_str("goal").ok_or_else(|| {
                    McpError::invalid_params("missing required argument 'goal'", None)
                })?;
                let distro = get_str("distro").unwrap_or_else(|| "rolling".to_string());

                let prompt_text = format!(
                    "Plan and compose a ROS application in distribution `{distro}` to achieve the following goal:\n\n\
                     Goal: {goal}\n\n\
                     Follow this composition workflow:\n\
                     1. Discover existing reusable packages with `search_packages(query=\"{goal}\", distro=\"{distro}\", exclude_deprecated=true)` and inspect shortlisted packages via `get_package` and `get_package_docs`.\n\
                     2. Verify exact topic/service/action interface contracts using `search_interfaces(query=..., distro=\"{distro}\")` and `get_interface_details(package=..., path=..., distro=\"{distro}\")` so message fields, service request/response types, and action feedback match exactly.\n\
                     3. Inspect existing launch file structures (`launch_summaries` returned by `get_package` and `get_interface_details`) to reuse launch arguments, lifecycle nodes, and composable includes.\n\
                     4. Find pluginlib extension implementations via `search_plugins(query=..., base_class_type=..., distro=\"{distro}\")` to wire compatible plugins (e.g. planners, controllers, perception components).\n\
                     5. Check OS and Python system dependencies with `search_system_dependencies` and `get_system_dependency(key=..., os_name=..., os_version=..., distro=\"{distro}\")` so the composed application resolves cleanly on the target platform."
                );

                Ok(GetPromptResponse::Complete(
                    GetPromptResult::new(vec![PromptMessage::new_text(Role::User, prompt_text)])
                        .with_description(format!(
                            "Compose a ROS application in '{distro}' for: {goal}"
                        )),
                ))
            }
            unknown => Err(McpError::invalid_params(
                format!("unknown prompt '{unknown}'"),
                None,
            )),
        }
    }
}
