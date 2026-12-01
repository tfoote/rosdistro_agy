use std::path::PathBuf;

use rosdistro_mcp::ingest::{CacheSourceSpec, IngestionClient};
use rosdistro_mcp::prebuilt::{load_prebuilt, write_prebuilt};
use rosdistro_mcp::schema::CacheSchemaValidator;
use rosdistro_mcp::search::tantivy_backend::TantivySearchBackend;
use rosdistro_mcp::search::{
    InterfaceSearchQuery, PackageSearchFilter, RepoSearchFilter, SearchBackend,
};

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

    // Prebuild write + load round-trip
    let tmp = tempfile::tempdir().expect("tempdir");
    let prebuilt_dir = tmp.path().join("prebuilt");
    write_prebuilt(&prebuilt_dir, &snapshot, validator.schema_sha256()).expect("write prebuilt");
    let (loaded_snap, mmap_backend) = load_prebuilt(&prebuilt_dir).expect("load prebuilt");
    assert_eq!(loaded_snap.distros.len(), snapshot.distros.len());

    // Run identical relevance assertions on BOTH in-RAM and mmap-prebuilt backends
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
            !slam.hits.is_empty() && rolling.packages[slam.hits[0].package_idx].name == "slam_toolbox",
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

        // 4. Empty query with filter (`core_tier: ros_core`)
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

        // 5. Interface search
        let act = backend.search_interfaces(
            rolling,
            &InterfaceSearchQuery {
                query: "NavigateToPose".to_string(),
                kind: Some("action".to_string()),
                limit: 10,
            },
        );
        assert!(
            act.hits.iter().any(|h| {
                let i = &rolling.interfaces[h.interface_idx];
                i.package == "nav2_msgs" && i.name == "NavigateToPose"
            }),
            "[{label}] missing NavigateToPose action"
        );

        // 6. Repo search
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
    }
}
