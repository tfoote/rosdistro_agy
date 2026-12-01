use std::path::PathBuf;

use rosdistro_mcp::ingest::validate_local_files;
use rosdistro_mcp::schema::CacheSchemaValidator;
use rosdistro_mcp::urls::derive_extended_cache_url;
use rosdistro_mcp::yaml_parse::parse_yaml_bytes_to_json;

fn shared_fixtures_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .expect("workspace root")
        .join("shared")
        .join("fixtures")
}

#[test]
fn serde_saphyr_resolves_yaml_anchors_and_aliases_and_passes_draft_2020_12() {
    let fixtures = shared_fixtures_dir();
    let raw = std::fs::read(fixtures.join("rolling-extended-cache.yaml")).unwrap();
    let text = String::from_utf8(raw.clone()).unwrap();
    assert!(text.contains("&id001") && text.contains("*id001"));

    let val = parse_yaml_bytes_to_json(&raw, "rolling-extended-cache.yaml")
        .expect("serde-saphyr should parse YAML anchors & aliases cleanly");

    // Verify anchor &id001 on release_resources.apriltag_ros.README.md was resolved to source_repo_resources
    let rel_readme = val["release_resources"]["apriltag_ros"]["README.md"]
        .as_str()
        .expect("release README.md");
    let src_readme = val["source_repo_resources"]["apriltag_ros"]["apriltag_ros"]["README.md"]
        .as_str()
        .expect("source README.md resolved via *id001");
    assert_eq!(rel_readme, src_readme);

    let validator = CacheSchemaValidator::load(None).expect("load embedded schema");
    validator
        .validate(&val, "rolling-extended-cache.yaml")
        .expect("valid rolling cache must pass Draft 2020-12");
}

#[test]
fn all_invalid_fixtures_are_strictly_rejected() {
    let invalid_dir = shared_fixtures_dir().join("invalid");
    let validator = CacheSchemaValidator::load(None).expect("load embedded schema");

    let mut files: Vec<PathBuf> = std::fs::read_dir(&invalid_dir)
        .unwrap()
        .filter_map(|e| e.ok().map(|e| e.path()))
        .filter(|p| p.is_file())
        .collect();
    files.sort();
    assert!(
        files.len() >= 5,
        "expected >=5 invalid fixtures, found {}",
        files.len()
    );

    for path in files {
        let res = validate_local_files(std::slice::from_ref(&path), &validator);
        assert!(
            res.is_err(),
            "invalid fixture {} unexpectedly passed validation!",
            path.display()
        );
        let msg = format!("{:#}", res.unwrap_err());
        assert!(
            msg.contains("validation failed") || msg.contains("YAML parse error"),
            "unexpected error message for {}: {msg}",
            path.display()
        );
    }
}

#[test]
fn derive_extended_cache_url_handles_all_contract_patterns() {
    assert_eq!(
        derive_extended_cache_url("jazzy-cache.yaml.gz"),
        "jazzy-extended-cache.yaml.gz"
    );
    assert_eq!(
        derive_extended_cache_url("https://example.org/rolling-cache.yaml?token=123"),
        "https://example.org/rolling-extended-cache.yaml?token=123"
    );
    assert_eq!(
        derive_extended_cache_url("custom.yaml.gz"),
        "custom-extended.yaml.gz"
    );
    assert_eq!(
        derive_extended_cache_url("custom.yaml?v=2"),
        "custom-extended.yaml?v=2"
    );
    assert_eq!(
        derive_extended_cache_url("https://example.org/cachefile?k=v"),
        "https://example.org/cachefile-extended?k=v"
    );
}
