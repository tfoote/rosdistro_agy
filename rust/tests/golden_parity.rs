use std::path::PathBuf;

use rosdistro_mcp::ingest::{CacheSourceSpec, IngestionClient};
use rosdistro_mcp::mcp::{build_get_package_json, build_get_repo_json};
use rosdistro_mcp::schema::CacheSchemaValidator;
use serde_json::Value;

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
                "core_tier",
                "plugins",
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
                serde_json::json!(pkg.dependants),
                g_pkg["dependants"],
                "{distro_name}/{pkg_name}.dependants mismatch"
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
                "links",
            ] {
                assert_eq!(
                    actual_json[field], g_repo[field],
                    "{distro_name}/repo/{repo_name}.{field} mismatch"
                );
            }
            assert_eq!(
                serde_json::json!(repo.packages),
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
async fn cache_dir_deduplicates_yaml_and_yaml_gz_and_infers_ros1_noetic() {
    let fixtures = shared_fixtures_dir();
    let validator = CacheSchemaValidator::load(None).expect("load schema");
    let source = CacheSourceSpec::CacheDir {
        cache_dir: fixtures,
        distros_filter: None,
    };
    let mut client = IngestionClient::new(source).expect("client");
    let snapshot = client.load_initial(&validator).await.expect("load cache dir");

    let names: Vec<&str> = snapshot.distros.keys().map(String::as_str).collect();
    assert_eq!(names, vec!["humble", "iron", "jazzy", "noetic", "rolling"]);

    let noetic = snapshot.distros.get("noetic").unwrap();
    assert_eq!(noetic.distribution_type, "ros1");
    let noetic_pkg = noetic.get_package("roscpp_noetic_pkg").unwrap();
    assert_eq!(
        noetic_pkg.links.docs_uri,
        "https://docs.ros.org/en/noetic/api/roscpp_noetic_pkg/html/"
    );
}
