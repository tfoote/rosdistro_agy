use std::path::PathBuf;
use std::process::Command;

use rosdistro_mcp::cache_format::parse_format3_cache_bytes;
use rosdistro_mcp::ingest::{
    CacheSourceSpec, DistroMeta, IngestionClient, RefreshOutcome, build_distro_catalog,
};
use rosdistro_mcp::plugin_xml::{parse_plugin_definitions, parse_single_plugin_xml};
use rosdistro_mcp::schema::CacheSchemaValidator;
use serde_json::{Map, Value};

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

    let target = tmp.path().join("rolling-extended-cache.json");
    std::fs::copy(fixtures.join("rolling-extended-cache.json"), &target).expect("copy fixture");

    let mut client = IngestionClient::new(CacheSourceSpec::CacheDir {
        cache_dir: tmp.path().to_path_buf(),
        distros_filter: None,
    })
    .expect("client");

    let snap1 = client.load_initial(&validator).await.expect("initial load");
    assert_eq!(snap1.distros.len(), 1);
    let initial_pkg_count = snap1.distros["rolling"].packages.len();

    // Unchanged file -> RefreshOutcome::Unchanged
    match client
        .refresh(&validator, false)
        .await
        .expect("noop refresh")
    {
        RefreshOutcome::Unchanged => {}
        RefreshOutcome::Updated(_) => panic!("expected Unchanged for identical file"),
    }

    // Write corrupt cache -> must return Err and leave cached state intact
    std::fs::copy(
        fixtures.join("invalid").join("missing_config.json"),
        &target,
    )
    .expect("copy invalid fixture");
    assert!(
        client.refresh(&validator, false).await.is_err(),
        "corrupt local cache update must be rejected"
    );

    // Restore valid modified cache -> must succeed and return Updated
    let valid_raw =
        std::fs::read(fixtures.join("rolling-extended-cache.json")).expect("read valid");
    let mut patched_val: Value = serde_json::from_slice(&valid_raw).expect("parse json");
    patched_val["source_repo_resources"]["slam_toolbox"]["_stars"] = serde_json::json!(2401);
    std::fs::write(&target, serde_json::to_vec(&patched_val).unwrap()).expect("write patched");

    match client
        .refresh(&validator, false)
        .await
        .expect("valid reload")
    {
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
    let raw = std::fs::read(fixtures.join("rolling-extended-cache.json")).unwrap();
    let mut val = parse_format3_cache_bytes(&raw, "rolling-extended-cache.json").unwrap();

    // Convert distribution_file from single object to array of objects
    let dist_obj = val["distribution_file"].clone();
    val["distribution_file"] = Value::Array(vec![dist_obj]);

    // Mark `apriltag_ros` source repo as `_rosindex_ignore: true`
    val["source_repo_resources"]["apriltag_ros"]["_rosindex_ignore"] = Value::Bool(true);

    // Replace version with `:{version}` placeholder inside `rclcpp` package.xml
    let orig_xml = val["source_repo_resources"]["rclcpp"]["rclcpp"]["package.xml"]
        .as_str()
        .unwrap()
        .replace("<version>21.2.0</version>", "<version>:{version}</version>");
    val["source_repo_resources"]["rclcpp"]["rclcpp"]["package.xml"] = Value::String(orig_xml);

    // Must still pass strict Draft 2020-12 schema!
    let validator = CacheSchemaValidator::load(None).expect("load schema");
    validator
        .validate(&val, "array-dist-file-test")
        .expect("array distribution_file must validate");

    let catalog = build_distro_catalog(
        &val,
        &DistroMeta::from_name_only("rolling"),
        "2026-12-01T00:00:00Z",
    )
    .expect("build catalog");

    // Ignored repo must not index packages
    assert!(catalog.get_package("apriltag_ros").is_none());
    // `:{version}` placeholder must be expanded from release_version (`21.2.0-1` -> `21.2.0`)
    assert_eq!(catalog.get_package("rclcpp").unwrap().version, "21.2.0");
}

#[test]
fn plugin_xml_parser_handles_library_class_libraries_default_name_and_malformed() {
    let xml_wrapped = r#"<?xml version="1.0"?>
<class_libraries>
  <library path="my_ctrl_lib">
    <class type="my_pkg::MyCtrl" base_class_type="controller_interface::ControllerInterface">
      <description>  Line one
        and   line two  </description>
    </class>
  </library>
</class_libraries>"#;
    let parsed = parse_single_plugin_xml("plugins.xml", xml_wrapped).expect("parse wrapped");
    assert_eq!(parsed.len(), 1);
    assert_eq!(parsed[0].library_path.as_deref(), Some("my_ctrl_lib"));
    assert_eq!(parsed[0].name, "my_pkg::MyCtrl");
    assert_eq!(parsed[0].class_type, "my_pkg::MyCtrl");
    assert_eq!(
        parsed[0].base_class_type,
        "controller_interface::ControllerInterface"
    );
    assert_eq!(parsed[0].description, "Line one and line two");

    // Malformed XML is skipped gracefully when parsing a package's plugin_definitions map
    let mut map = Map::new();
    map.insert(
        "good.xml".to_string(),
        Value::String(xml_wrapped.to_string()),
    );
    map.insert(
        "broken.xml".to_string(),
        Value::String("<library><class>unclosed".to_string()),
    );
    map.insert("null.xml".to_string(), Value::Null);
    let classes = parse_plugin_definitions(Some(&map), "test_pkg");
    assert_eq!(classes.len(), 1);
    assert_eq!(classes[0].xml_path, "good.xml");
}

#[test]
fn cli_validate_only_accepts_json_zst_and_rejects_invalid_or_yaml() {
    let fixtures = shared_fixtures_dir();
    let bin = env!("CARGO_BIN_EXE_rosdistro-mcp");

    let ok_out = Command::new(bin)
        .arg("--validate-only")
        .arg(fixtures.join("rolling-extended-cache.json"))
        .arg(fixtures.join("humble-extended-cache.json.zst"))
        .output()
        .expect("run rosdistro-mcp --validate-only");
    assert!(
        ok_out.status.success(),
        "expected success on valid positional files: {}",
        String::from_utf8_lossy(&ok_out.stderr)
    );

    for bad_name in ["v2_cache.json", "legacy_yaml_cache.yaml.gz"] {
        let bad_out = Command::new(bin)
            .arg("--validate-only")
            .arg(fixtures.join("invalid").join(bad_name))
            .output()
            .expect("run rosdistro-mcp --validate-only on invalid");
        assert!(
            !bad_out.status.success(),
            "expected failure on invalid positional file {bad_name}"
        );
        assert!(!bad_out.stderr.is_empty());
    }

    // Directory containing only legacy Format 3 .yaml.gz must fail cleanly
    let tmp = tempfile::tempdir().expect("tempdir");
    std::fs::copy(
        fixtures.join("invalid").join("legacy_yaml_cache.yaml.gz"),
        tmp.path().join("rolling-extended-cache.yaml.gz"),
    )
    .expect("copy legacy yaml");
    let yaml_dir_out = Command::new(bin)
        .arg("--validate-only")
        .arg("--cache-dir")
        .arg(tmp.path())
        .output()
        .expect("run --validate-only on yaml-only dir");
    assert!(!yaml_dir_out.status.success());
    assert!(!yaml_dir_out.stderr.is_empty());
}
