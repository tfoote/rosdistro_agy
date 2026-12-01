use std::path::PathBuf;
use std::process::Command;

use rosdistro_mcp::ingest::{
    CacheSourceSpec, DistroMeta, IngestionClient, RefreshOutcome, build_distro_catalog,
};
use rosdistro_mcp::schema::CacheSchemaValidator;
use rosdistro_mcp::yaml_parse::parse_yaml_bytes_to_json;

fn shared_fixtures_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .expect("workspace root")
        .join("shared")
        .join("fixtures")
}

#[tokio::test]
async fn local_cache_dir_refresh_detects_changes_and_rejects_corrupt_updates() {
    let fixtures = shared_fixtures_dir();
    let validator = CacheSchemaValidator::load(None).expect("load schema");
    let tmp = tempfile::tempdir().expect("tempdir");

    let target = tmp.path().join("rolling-extended-cache.yaml");
    std::fs::copy(fixtures.join("rolling-extended-cache.yaml"), &target).expect("copy fixture");

    let mut client = IngestionClient::new(CacheSourceSpec::CacheDir {
        cache_dir: tmp.path().to_path_buf(),
        distros_filter: None,
    })
    .expect("client");

    let snap1 = client.load_initial(&validator).await.expect("initial load");
    assert_eq!(snap1.distros.len(), 1);
    let initial_pkg_count = snap1.distros["rolling"].packages.len();

    // Unchanged file -> RefreshOutcome::Unchanged
    match client.refresh(&validator, false).await.expect("noop refresh") {
        RefreshOutcome::Unchanged => {}
        RefreshOutcome::Updated(_) => panic!("expected Unchanged for identical file"),
    }

    // Write corrupt cache -> must return Err and leave cached state intact
    std::fs::copy(
        fixtures.join("invalid").join("missing_config.yaml"),
        &target,
    )
    .expect("copy invalid fixture");
    assert!(
        client.refresh(&validator, false).await.is_err(),
        "corrupt local cache update must be rejected"
    );

    // Restore valid modified cache -> must succeed and return Updated
    let valid_text = std::fs::read_to_string(fixtures.join("rolling-extended-cache.yaml"))
        .expect("read valid");
    let patched = valid_text.replace("_stars: 2400", "_stars: 2401");
    std::fs::write(&target, patched).expect("write patched");

    match client.refresh(&validator, false).await.expect("valid reload") {
        RefreshOutcome::Updated(snap2) => {
            assert_eq!(snap2.distros["rolling"].packages.len(), initial_pkg_count);
            assert_eq!(
                snap2.distros["rolling"]
                    .get_repo("slam_toolbox")
                    .unwrap()
                    .stars,
                Some(2401)
            );
        }
        RefreshOutcome::Unchanged => panic!("expected Updated after file content modification"),
    }
}

#[test]
fn handles_array_distribution_file_ignored_repos_and_version_placeholder() {
    let fixtures = shared_fixtures_dir();
    let raw = std::fs::read(fixtures.join("rolling-extended-cache.yaml")).unwrap();
    let mut val = parse_yaml_bytes_to_json(&raw, "rolling").unwrap();

    // Convert distribution_file from single object to array of objects
    let dist_obj = val["distribution_file"].clone();
    val["distribution_file"] = serde_json::Value::Array(vec![dist_obj]);

    // Mark `apriltag_ros` source repo as `_rosindex_ignore: true`
    val["source_repo_resources"]["apriltag_ros"]["_rosindex_ignore"] =
        serde_json::Value::Bool(true);

    // Replace version with `:{version}` placeholder inside `rclcpp` package.xml
    let orig_xml = val["source_repo_resources"]["rclcpp"]["rclcpp"]["package.xml"]
        .as_str()
        .unwrap()
        .replace("<version>21.2.0</version>", "<version>:{version}</version>");
    val["source_repo_resources"]["rclcpp"]["rclcpp"]["package.xml"] =
        serde_json::Value::String(orig_xml);

    // Must still pass strict Draft 2020-12 schema!
    let validator = CacheSchemaValidator::load(None).expect("load schema");
    validator
        .validate(&val, "array-dist-file-test")
        .expect("array distribution_file must validate");

    let catalog = build_distro_catalog(
        &val,
        &DistroMeta::inferred_from_name("rolling"),
        "2026-12-01T00:00:00Z",
    )
    .expect("build catalog");

    // Ignored repo must not index packages
    assert!(catalog.get_package("apriltag_ros").is_none());
    // `:{version}` placeholder must be expanded from release_version (`21.2.0-1` -> `21.2.0`)
    assert_eq!(catalog.get_package("rclcpp").unwrap().version, "21.2.0");
}

#[test]
fn cli_validate_only_accepts_positional_cache_files() {
    let fixtures = shared_fixtures_dir();
    let bin = env!("CARGO_BIN_EXE_rosdistro-mcp");

    let ok_out = Command::new(bin)
        .arg("--validate-only")
        .arg(fixtures.join("rolling-extended-cache.yaml"))
        .arg(fixtures.join("humble-extended-cache.yaml.gz"))
        .output()
        .expect("run rosdistro-mcp --validate-only");
    assert!(
        ok_out.status.success(),
        "expected success on valid positional files: {}",
        String::from_utf8_lossy(&ok_out.stderr)
    );

    let bad_out = Command::new(bin)
        .arg("--validate-only")
        .arg(fixtures.join("invalid").join("v2_cache.yaml.gz"))
        .output()
        .expect("run rosdistro-mcp --validate-only on invalid");
    assert!(
        !bad_out.status.success(),
        "expected failure on invalid positional file"
    );
    assert!(!bad_out.stderr.is_empty());
}
