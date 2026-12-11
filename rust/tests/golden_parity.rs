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

use std::path::PathBuf;

use rosdistro_mcp::ingest::{CacheSourceSpec, IngestionClient};
use rosdistro_mcp::mcp::{
    build_get_package_json, build_get_repo_json, build_get_system_dependency_json,
};
use rosdistro_mcp::schema::CacheSchemaValidator;
use serde_json::{Value, json};

fn shared_fixtures_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .expect("workspace root")
        .join("shared")
        .join("fixtures")
}

#[tokio::test]
async fn full_golden_parity_via_index_v4_all_distros() {
    let fixtures = shared_fixtures_dir();
    let golden_raw = std::fs::read_to_string(fixtures.join("golden_expected.json"))
        .expect("read golden_expected.json");
    let golden: Value = serde_json::from_str(&golden_raw).expect("parse golden_expected.json");

    let validator = CacheSchemaValidator::load(None).expect("load embedded Draft 2020-12 schema");
    let source = CacheSourceSpec::IndexUrl {
        index_url: fixtures.join("index-v4.yaml").display().to_string(),
        cache_dir: None,
        distros_filter: Some("all".to_string()),
    };
    let mut client = IngestionClient::new(source).expect("client");
    let snapshot = client
        .load_initial(&validator)
        .await
        .expect("load all 5 distros");

    let expected_all: Vec<String> = golden["all_distros"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap().to_string())
        .collect();
    let actual_all: Vec<String> = snapshot.distros.keys().cloned().collect();
    assert_eq!(actual_all, expected_all);
    assert_eq!(
        snapshot.default_distro().as_deref(),
        golden["default_distro"].as_str()
    );

    let golden_distros = golden["distros"].as_object().unwrap();
    for (distro_name, gd) in golden_distros {
        let actual_d = snapshot
            .distros
            .get(distro_name)
            .unwrap_or_else(|| panic!("missing distro {distro_name}"));

        assert_eq!(
            actual_d.distribution_type,
            gd["distribution_type"].as_str().unwrap(),
            "{distro_name} distribution_type mismatch"
        );
        assert_eq!(
            actual_d.distribution_status.as_deref(),
            gd["distribution_status"].as_str(),
            "{distro_name} distribution_status mismatch"
        );
        assert_eq!(
            actual_d.python_version.map(u64::from),
            gd["python_version"].as_u64(),
            "{distro_name} python_version mismatch"
        );
        assert_eq!(
            actual_d.last_updated,
            gd["last_updated"].as_str().unwrap(),
            "{distro_name} last_updated (generated_at) mismatch"
        );
        assert_eq!(
            actual_d.packages.len() as u64,
            gd["package_count"].as_u64().unwrap(),
            "{distro_name} package_count mismatch"
        );
        assert_eq!(
            actual_d.repos.len() as u64,
            gd["repo_count"].as_u64().unwrap(),
            "{distro_name} repo_count mismatch"
        );
        assert_eq!(
            actual_d.failed_repo_count as u64,
            gd["failed_repo_count"].as_u64().unwrap(),
            "{distro_name} failed_repo_count mismatch"
        );
        assert_eq!(
            actual_d.release_failure_count as u64,
            gd["release_failure_count"].as_u64().unwrap(),
            "{distro_name} release_failure_count mismatch"
        );
        assert_eq!(
            actual_d.has_rosdep,
            gd["has_rosdep"].as_bool().unwrap(),
            "{distro_name} has_rosdep mismatch"
        );
        assert_eq!(
            actual_d.rosdeps.len() as u64,
            gd["rosdep_key_count"].as_u64().unwrap(),
            "{distro_name} rosdep_key_count mismatch"
        );
        assert_eq!(
            actual_d.plugin_classes.len() as u64,
            gd["plugin_count"].as_u64().unwrap(),
            "{distro_name} plugin_count mismatch"
        );
        assert_eq!(
            actual_d.interface_definition_count as u64,
            gd["interface_definition_count"].as_u64().unwrap(),
            "{distro_name} interface_definition_count mismatch"
        );
        assert_eq!(
            actual_d.launch_summary_count as u64,
            gd["launch_summary_count"].as_u64().unwrap(),
            "{distro_name} launch_summary_count mismatch"
        );

        // Verify EVERY SINGLE PACKAGE in golden_expected.json field-by-field!
        let g_pkgs = gd["packages"].as_object().unwrap();
        for (pkg_name, g_pkg) in g_pkgs {
            let pkg = actual_d
                .get_package(pkg_name)
                .unwrap_or_else(|| panic!("{distro_name}: missing package {pkg_name}"));
            let actual_json = build_get_package_json(pkg);

            for field in [
                "distro",
                "name",
                "version",
                "repo",
                "package_path",
                "description",
                "build_type",
                "licenses",
                "maintainers",
                "authors",
                "urls",
                "deprecated",
                "is_deprecated",
                "released",
                "release_version",
                "release_failure",
                "core_tier",
                "plugins",
                "plugin_classes",
                "dependants_count",
                "dependencies",
                "interfaces",
                "docs",
                "links",
            ] {
                assert_eq!(
                    actual_json[field], g_pkg[field],
                    "{distro_name}/{pkg_name}.{field} mismatch"
                );
            }
            assert_eq!(
                json!(pkg.dependants),
                g_pkg["dependants"],
                "{distro_name}/{pkg_name}.dependants mismatch"
            );
        }

        // Verify EVERY SINGLE INTERFACE DETAIL in golden_expected.json
        let g_ifaces = gd["interface_details"].as_object().unwrap();
        for (compound_key, g_iface) in g_ifaces {
            let (pkg_name, path) = compound_key
                .split_once("::")
                .expect("compound key pkg::path");
            let iface = actual_d
                .get_interface(pkg_name, path)
                .unwrap_or_else(|| panic!("{distro_name}: missing interface {compound_key}"));
            let launch_summary = iface
                .launch_summary_json
                .as_deref()
                .and_then(|s| serde_json::from_str::<Value>(s).ok())
                .unwrap_or(Value::Null);
            let actual_det = json!({
                "distro": distro_name,
                "package": iface.package,
                "repo": iface.repo,
                "kind": iface.kind,
                "name": iface.name,
                "path": iface.path,
                "browse_uri": iface.browse_uri,
                "raw_uri": iface.raw_uri,
                "definition": iface.definition,
                "launch_summary": launch_summary,
            });
            assert_eq!(
                actual_det, *g_iface,
                "{distro_name}: interface_details mismatch for {compound_key}"
            );
        }

        // Verify EVERY SINGLE ROSDEP entry in golden_expected.json
        let g_rosdeps = gd["rosdep"].as_object().unwrap();
        assert_eq!(actual_d.rosdeps.len(), g_rosdeps.len());
        for (key, g_rd) in g_rosdeps {
            let rec = actual_d
                .get_rosdep(key)
                .unwrap_or_else(|| panic!("{distro_name}: missing rosdep {key}"));
            let actual_rd = build_get_system_dependency_json(actual_d, rec, None, None, 500, 0);
            assert_eq!(
                actual_rd["description"], g_rd["description"],
                "{distro_name}/rosdep/{key}.description mismatch"
            );
            assert_eq!(
                actual_rd["platforms"], g_rd["platforms"],
                "{distro_name}/rosdep/{key}.platforms mismatch"
            );
            assert_eq!(
                actual_rd["installers"], g_rd["installers"],
                "{distro_name}/rosdep/{key}.installers mismatch"
            );
            assert_eq!(
                actual_rd["raw"], g_rd["raw"],
                "{distro_name}/rosdep/{key}.raw mismatch"
            );
            assert_eq!(
                actual_rd["resolved"], g_rd["resolved"],
                "{distro_name}/rosdep/{key}.resolved mismatch"
            );
            assert_eq!(
                actual_rd["dependants"]["packages"], g_rd["dependants"],
                "{distro_name}/rosdep/{key}.dependants mismatch"
            );
        }

        // Verify EVERY SINGLE REPO in golden_expected.json
        let g_repos = gd["repos"].as_object().unwrap();
        for (repo_name, g_repo) in g_repos {
            let repo = actual_d
                .get_repo(repo_name)
                .unwrap_or_else(|| panic!("{distro_name}: missing repo {repo_name}"));
            let actual_json = build_get_repo_json(actual_d, repo);

            for field in [
                "name",
                "uri",
                "vcs_type",
                "version",
                "ref",
                "released",
                "status",
                "stars",
                "tags",
                "description",
                "last_commit_time",
                "last_update_time",
                "has_readme",
                "has_contributing",
                "failed_info",
                "release_failures",
                "links",
            ] {
                assert_eq!(
                    actual_json[field], g_repo[field],
                    "{distro_name}/repo/{repo_name}.{field} mismatch"
                );
            }
            assert_eq!(
                json!(repo.packages),
                g_repo["packages"],
                "{distro_name}/repo/{repo_name}.packages mismatch"
            );
        }
    }
}

#[tokio::test]
async fn default_index_filter_selects_active_ros2_distros_only() {
    let fixtures = shared_fixtures_dir();
    let validator = CacheSchemaValidator::load(None).expect("load schema");
    let source = CacheSourceSpec::IndexUrl {
        index_url: fixtures.join("index-v4.yaml").display().to_string(),
        cache_dir: None,
        distros_filter: None,
    };
    let mut client = IngestionClient::new(source).expect("client");
    let snapshot = client.load_initial(&validator).await.expect("load active");
    let names: Vec<&str> = snapshot.distros.keys().map(String::as_str).collect();
    assert_eq!(names, vec!["humble", "jazzy", "rolling"]);
}

#[tokio::test]
async fn cache_dir_deduplicates_json_and_json_gz_and_reads_self_describing_metadata() {
    let fixtures = shared_fixtures_dir();
    let validator = CacheSchemaValidator::load(None).expect("load schema");
    let source = CacheSourceSpec::CacheDir {
        cache_dir: fixtures,
        distros_filter: None,
    };
    let mut client = IngestionClient::new(source).expect("client");
    let snapshot = client
        .load_initial(&validator)
        .await
        .expect("load cache dir");

    let names: Vec<&str> = snapshot.distros.keys().map(String::as_str).collect();
    assert_eq!(names, vec!["humble", "iron", "jazzy", "noetic", "rolling"]);

    let noetic = snapshot.distros.get("noetic").unwrap();
    assert_eq!(noetic.distribution_type, "ros1");
    assert_eq!(noetic.distribution_status.as_deref(), Some("end-of-life"));
    assert_eq!(noetic.python_version, Some(3));
    let noetic_pkg = noetic.get_package("roscpp_noetic_pkg").unwrap();
    assert_eq!(
        noetic_pkg.links.docs_uri,
        "https://docs.ros.org/en/noetic/api/roscpp_noetic_pkg/html/"
    );

    let iron = snapshot.distros.get("iron").unwrap();
    assert_eq!(iron.distribution_type, "ros2");
    assert_eq!(iron.distribution_status.as_deref(), Some("end-of-life"));
    assert!(!iron.has_rosdep);
    assert!(!iron.config_summary.rosdep_enabled);
}
