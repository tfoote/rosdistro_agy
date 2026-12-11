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

use std::collections::BTreeSet;
use std::path::PathBuf;

use rosdistro_mcp::ingest::{CacheSourceSpec, IngestionClient};
use rosdistro_mcp::prebuilt::{load_prebuilt, write_prebuilt};
use rosdistro_mcp::schema::CacheSchemaValidator;
use rosdistro_mcp::search::tantivy_backend::TantivySearchBackend;
use rosdistro_mcp::search::{
    InterfaceSearchQuery, PackageSearchFilter, PluginSearchFilter, RepoSearchFilter,
    RosdepSearchFilter, SearchBackend, filter_rosdep_resolved,
};
use serde_json::{Value, json};

fn shared_fixtures_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .expect("workspace root")
        .join("shared")
        .join("fixtures")
}

#[tokio::test]
async fn search_ranking_filters_and_prebuilt_roundtrip() {
    let fixtures = shared_fixtures_dir();
    let validator = CacheSchemaValidator::load(None).expect("load schema");
    let source = CacheSourceSpec::CacheDir {
        cache_dir: fixtures,
        distros_filter: None,
    };
    let mut client = IngestionClient::new(source).expect("client");
    let snapshot = client.load_initial(&validator).await.expect("ingest");

    let ram_backend = TantivySearchBackend::build_in_ram(&snapshot).expect("build ram tantivy");

    // Prebuild write + load round-trip (Format V4: postcard + gzip)
    let tmp = tempfile::tempdir().expect("tempdir");
    let prebuilt_dir = tmp.path().join("prebuilt");
    write_prebuilt(&prebuilt_dir, &snapshot, validator.schema_sha256()).expect("write prebuilt");
    assert!(prebuilt_dir.join("snapshot.postcard.gz").is_file());
    assert!(!prebuilt_dir.join("snapshot.postcard.zst").exists());
    let (loaded_snap, mmap_backend) = load_prebuilt(&prebuilt_dir).expect("load prebuilt");
    assert_eq!(loaded_snap.distros.len(), snapshot.distros.len());

    // Stale Format V3 prebuilt manifest must be cleanly rejected
    let stale_dir = tmp.path().join("stale_v3");
    std::fs::create_dir_all(&stale_dir).unwrap();
    std::fs::write(
        stale_dir.join("manifest.json"),
        serde_json::json!({
            "format_version": 3,
            "schema_sha256": validator.schema_sha256(),
            "loaded_at": "2026-12-01T00:00:00Z",
            "distros": ["rolling"]
        })
        .to_string(),
    )
    .unwrap();
    assert!(
        load_prebuilt(&stale_dir).is_err(),
        "Format V3 prebuilt directory must be rejected"
    );

    // Verify prebuilt round-trip fidelity for new Format 3 fields
    let loaded_rolling = loaded_snap.distros.get("rolling").unwrap();
    let slam_pkg = loaded_rolling.get_package("slam_toolbox").unwrap();
    assert_eq!(slam_pkg.docs.readme_kept_lines, Some(100));
    assert_eq!(slam_pkg.docs.readme_total_lines, Some(185));
    let laser_iface = loaded_rolling
        .get_interface("sensor_msgs", "msg/LaserScan.msg")
        .unwrap();
    assert!(
        laser_iface
            .definition
            .as_deref()
            .unwrap_or("")
            .contains("angle_increment")
    );
    let nav_launch = loaded_rolling
        .get_interface("nav2_bringup", "launch/navigation_launch.py")
        .unwrap();
    assert!(nav_launch.launch_summary_json.is_some());
    assert_eq!(loaded_rolling.plugin_classes.len(), 4);
    assert!(loaded_rolling.has_rosdep);
    assert!(loaded_rolling.get_rosdep("eigen").is_some());
    assert!(!loaded_snap.distros.get("iron").unwrap().has_rosdep);
    assert_eq!(loaded_rolling.release_failure_count, 2);
    let loaded_ltb = loaded_rolling.get_package("legacy_tf_bridge").unwrap();
    assert!(loaded_ltb.release_failure.is_some());
    let loaded_rel_repo = loaded_rolling.get_repo("broken_release_repo").unwrap();
    assert!(
        loaded_rel_repo
            .release_failures
            .contains_key("broken_release_pkg")
    );

    // Run identical relevance & filter assertions on BOTH in-RAM and mmap-prebuilt backends
    for (label, snap, backend) in [
        ("in_ram", &snapshot, &ram_backend as &dyn SearchBackend),
        ("prebuilt_mmap", &loaded_snap, mmap_backend.as_ref()),
    ] {
        let rolling = snap.distros.get("rolling").unwrap();

        // 1. "lidar slam" -> slam_toolbox #1
        let slam = backend.search_packages(
            rolling,
            &PackageSearchFilter {
                query: "lidar slam".to_string(),
                limit: 5,
                ..Default::default()
            },
        );
        assert!(
            !slam.hits.is_empty()
                && rolling.packages[slam.hits[0].package_idx].name == "slam_toolbox",
            "[{label}] expected slam_toolbox #1 for 'lidar slam'"
        );

        // 2. "tf2" -> tf2_ros must outrank deprecated legacy_tf_bridge
        let tf2 = backend.search_packages(
            rolling,
            &PackageSearchFilter {
                query: "tf2".to_string(),
                limit: 10,
                ..Default::default()
            },
        );
        let tf2_names: Vec<&str> = tf2
            .hits
            .iter()
            .map(|h| rolling.packages[h.package_idx].name.as_str())
            .collect();
        assert!(tf2_names.contains(&"tf2_ros"), "[{label}] missing tf2_ros");
        if let Some(dep_pos) = tf2_names.iter().position(|&n| n == "legacy_tf_bridge") {
            let active_pos = tf2_names.iter().position(|&n| n == "tf2_ros").unwrap();
            assert!(
                active_pos < dep_pos,
                "[{label}] tf2_ros must outrank legacy_tf_bridge: {tf2_names:?}"
            );
        }

        // 3. CamelCase query "PointCloud2 LaserScan" -> sensor_msgs / pointcloud_to_laserscan in top 3
        let camel = backend.search_packages(
            rolling,
            &PackageSearchFilter {
                query: "PointCloud2 LaserScan".to_string(),
                limit: 5,
                ..Default::default()
            },
        );
        let top3: Vec<&str> = camel
            .hits
            .iter()
            .take(3)
            .map(|h| rolling.packages[h.package_idx].name.as_str())
            .collect();
        assert!(
            top3.contains(&"sensor_msgs") || top3.contains(&"pointcloud_to_laserscan"),
            "[{label}] expected sensor_msgs or pointcloud_to_laserscan in top3, got {top3:?}"
        );

        // 3b. BM25 package search over interface definition, launch summary, and plugin class
        let pkg_by_iface = backend.search_packages(
            rolling,
            &PackageSearchFilter {
                query: "angle_increment intensities".to_string(),
                limit: 3,
                ..Default::default()
            },
        );
        assert!(
            pkg_by_iface
                .hits
                .iter()
                .any(|h| rolling.packages[h.package_idx].name == "sensor_msgs"),
            "[{label}] expected sensor_msgs via msg_definitions BM25"
        );

        let pkg_by_launch = backend.search_packages(
            rolling,
            &PackageSearchFilter {
                query: "turtlebot3_world amcl".to_string(),
                limit: 3,
                ..Default::default()
            },
        );
        assert!(
            pkg_by_launch
                .hits
                .iter()
                .any(|h| rolling.packages[h.package_idx].name == "nav2_bringup"),
            "[{label}] expected nav2_bringup via launch_summaries BM25"
        );

        let pkg_by_plugin = backend.search_packages(
            rolling,
            &PackageSearchFilter {
                query: "NavfnPlanner GlobalPlanner".to_string(),
                limit: 3,
                ..Default::default()
            },
        );
        assert!(
            pkg_by_plugin
                .hits
                .iter()
                .any(|h| rolling.packages[h.package_idx].name == "nav2_planner"),
            "[{label}] expected nav2_planner via plugin_classes BM25"
        );

        // 4. Filters: core_tier & has_plugins
        let core = backend.search_packages(
            rolling,
            &PackageSearchFilter {
                query: String::new(),
                core_tier: Some("ros_core".to_string()),
                limit: 20,
                ..Default::default()
            },
        );
        let mut core_names: Vec<&str> = core
            .hits
            .iter()
            .map(|h| rolling.packages[h.package_idx].name.as_str())
            .collect();
        core_names.sort();
        assert_eq!(core_names, vec!["rclcpp", "rclpy", "ros_core", "std_msgs"]);

        let with_plugins = backend.search_packages(
            rolling,
            &PackageSearchFilter {
                query: String::new(),
                has_plugins: Some(true),
                limit: 20,
                ..Default::default()
            },
        );
        let mut plugin_pkg_names: Vec<&str> = with_plugins
            .hits
            .iter()
            .map(|h| rolling.packages[h.package_idx].name.as_str())
            .collect();
        plugin_pkg_names.sort();
        assert_eq!(
            plugin_pkg_names,
            vec![
                "diff_drive_controller",
                "image_proc",
                "mppi_experimental_controller",
                "nav2_planner"
            ]
        );

        // 5. Interface search (name + definition text + launch summary)
        let act = backend.search_interfaces(
            rolling,
            &InterfaceSearchQuery {
                query: "behavior_tree distance_remaining".to_string(),
                kind: Some("action".to_string()),
                limit: 10,
                offset: 0,
            },
        );
        assert!(
            act.hits.iter().any(|h| {
                let i = &rolling.interfaces[h.interface_idx];
                i.package == "nav2_msgs" && i.name == "NavigateToPose"
            }),
            "[{label}] missing NavigateToPose via action definition content"
        );

        let launch_hit = backend.search_interfaces(
            rolling,
            &InterfaceSearchQuery {
                query: "autostart".to_string(),
                kind: Some("launch".to_string()),
                limit: 10,
                offset: 0,
            },
        );
        assert!(
            launch_hit.hits.iter().any(|h| {
                let i = &rolling.interfaces[h.interface_idx];
                i.package == "nav2_bringup" && i.name == "navigation_launch"
            }),
            "[{label}] missing navigation_launch via launch_summary arg"
        );

        // 6. Plugin search (filters, BM25, pagination)
        let pl_all = backend.search_plugins(
            rolling,
            &PluginSearchFilter {
                query: String::new(),
                limit: 20,
                ..Default::default()
            },
        );
        assert_eq!(pl_all.total_matches, 4);

        let pl_base = backend.search_plugins(
            rolling,
            &PluginSearchFilter {
                query: String::new(),
                base_class_type: Some("nav2_core".to_string()),
                limit: 20,
                ..Default::default()
            },
        );
        let pl_pkgs: BTreeSet<&str> = pl_base
            .hits
            .iter()
            .map(|h| rolling.plugin_classes[h.plugin_idx].package.as_str())
            .collect();
        assert_eq!(
            pl_pkgs,
            BTreeSet::from(["mppi_experimental_controller", "nav2_planner"])
        );

        let pl_q = backend.search_plugins(
            rolling,
            &PluginSearchFilter {
                query: "Dijkstra costmaps".to_string(),
                limit: 10,
                ..Default::default()
            },
        );
        assert!(
            !pl_q.hits.is_empty()
                && rolling.plugin_classes[pl_q.hits[0].plugin_idx].package == "nav2_planner",
            "[{label}] expected nav2_planner #1 for 'Dijkstra costmaps'"
        );

        // 7. System dependency (rosdep) search
        let sd_used = backend.search_system_dependencies(
            rolling,
            &RosdepSearchFilter {
                query: String::new(),
                used_only: true,
                limit: 50,
                ..Default::default()
            },
        );
        assert!(
            sd_used
                .hits
                .iter()
                .all(|h| rolling.rosdeps[h.rosdep_idx].dependants_count > 0
                    && rolling.rosdeps[h.rosdep_idx].key != "unused_rosdep_key_demo")
        );

        let sd_pip = backend.search_system_dependencies(
            rolling,
            &RosdepSearchFilter {
                query: String::new(),
                installer: Some("pip".to_string()),
                limit: 20,
                ..Default::default()
            },
        );
        let pip_keys: BTreeSet<&str> = sd_pip
            .hits
            .iter()
            .map(|h| rolling.rosdeps[h.rosdep_idx].key.as_str())
            .collect();
        assert_eq!(
            pip_keys,
            BTreeSet::from(["python3-numpy", "wildcard_only_dep"])
        );

        let sd_jammy = backend.search_system_dependencies(
            rolling,
            &RosdepSearchFilter {
                query: String::new(),
                os_name: Some("ubuntu".to_string()),
                os_version: Some("jammy".to_string()),
                limit: 50,
                ..Default::default()
            },
        );
        assert!(
            sd_jammy
                .hits
                .iter()
                .any(|h| rolling.rosdeps[h.rosdep_idx].key == "behaviortree_cpp_v3")
        );

        let sd_noble = backend.search_system_dependencies(
            rolling,
            &RosdepSearchFilter {
                query: String::new(),
                os_name: Some("ubuntu".to_string()),
                os_version: Some("noble".to_string()),
                limit: 50,
                ..Default::default()
            },
        );
        assert!(
            sd_noble
                .hits
                .iter()
                .all(|h| rolling.rosdeps[h.rosdep_idx].key != "behaviortree_cpp_v3")
        );

        // Rosdep OS/version wildcard & null-mask filtering
        let bt_rec = rolling.get_rosdep("behaviortree_cpp_v3").unwrap();
        let bt_res: Value = serde_json::from_str(&bt_rec.resolved_json).unwrap();
        assert_eq!(
            filter_rosdep_resolved(&bt_res, Some("ubuntu"), Some("noble")),
            json!({"ubuntu": {"noble": null}})
        );
        let wild_rec = rolling.get_rosdep("wildcard_only_dep").unwrap();
        let wild_res: Value = serde_json::from_str(&wild_rec.resolved_json).unwrap();
        let wild_filtered = filter_rosdep_resolved(&wild_res, Some("ubuntu"), Some("noble"));
        assert!(wild_filtered.to_string().contains("some-py-pkg"));

        // 8. Repo search
        let repos = backend.search_repos(
            rolling,
            &RepoSearchFilter {
                query: "navigation".to_string(),
                released_only: true,
                limit: 10,
                ..Default::default()
            },
        );
        assert!(
            repos
                .hits
                .iter()
                .any(|h| rolling.repos[h.repo_idx].name == "navigation2"),
            "[{label}] missing navigation2 repo"
        );

        // 9. Full stateless offset pagination across packages, repos, interfaces, plugins, rosdeps
        let mut paged_pkgs: Vec<String> = Vec::new();
        let mut offset = 0usize;
        loop {
            let page = backend.search_packages(
                rolling,
                &PackageSearchFilter {
                    query: String::new(),
                    limit: 7,
                    offset,
                    ..Default::default()
                },
            );
            assert_eq!(page.total_matches, rolling.packages.len());
            for h in &page.hits {
                paged_pkgs.push(rolling.packages[h.package_idx].name.clone());
            }
            offset += page.hits.len();
            if offset >= page.total_matches {
                break;
            }
            assert!(!page.hits.is_empty());
        }
        assert_eq!(paged_pkgs.len(), rolling.packages.len());
        let unique_pkgs: BTreeSet<&str> = paged_pkgs.iter().map(String::as_str).collect();
        assert_eq!(
            unique_pkgs.len(),
            rolling.packages.len(),
            "[{label}] duplicate packages across pages"
        );

        let mut paged_plugins: Vec<usize> = Vec::new();
        let mut p_offset = 0usize;
        loop {
            let page = backend.search_plugins(
                rolling,
                &PluginSearchFilter {
                    query: String::new(),
                    limit: 2,
                    offset: p_offset,
                    ..Default::default()
                },
            );
            assert_eq!(page.total_matches, 4);
            paged_plugins.extend(page.hits.iter().map(|h| h.plugin_idx));
            p_offset += page.hits.len();
            if p_offset >= page.total_matches {
                break;
            }
        }
        assert_eq!(paged_plugins.len(), 4);
        assert_eq!(
            paged_plugins.iter().copied().collect::<BTreeSet<_>>().len(),
            4
        );

        let mut paged_rosdeps: Vec<usize> = Vec::new();
        let mut rd_offset = 0usize;
        loop {
            let page = backend.search_system_dependencies(
                rolling,
                &RosdepSearchFilter {
                    query: String::new(),
                    limit: 3,
                    offset: rd_offset,
                    ..Default::default()
                },
            );
            assert_eq!(page.total_matches, rolling.rosdeps.len());
            paged_rosdeps.extend(page.hits.iter().map(|h| h.rosdep_idx));
            rd_offset += page.hits.len();
            if rd_offset >= page.total_matches {
                break;
            }
        }
        assert_eq!(paged_rosdeps.len(), rolling.rosdeps.len());
        assert_eq!(
            paged_rosdeps.iter().copied().collect::<BTreeSet<_>>().len(),
            rolling.rosdeps.len()
        );
    }
}
