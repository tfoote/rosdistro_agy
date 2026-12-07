use std::path::PathBuf;

use rosdistro_mcp::cache_format::parse_format3_cache_bytes;
use rosdistro_mcp::ingest::validate_local_files;
use rosdistro_mcp::schema::CacheSchemaValidator;
use rosdistro_mcp::urls::derive_extended_cache_url;

fn shared_fixtures_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .expect("workspace root")
        .join("shared")
        .join("fixtures")
}

#[test]
fn format3_json_and_zstd_caches_parse_identically_and_pass_draft_2020_12() {
    let fixtures = shared_fixtures_dir();
    let json_raw = std::fs::read(fixtures.join("rolling-extended-cache.json")).unwrap();
    let zst_raw = std::fs::read(fixtures.join("rolling-extended-cache.json.zst")).unwrap();

    let val_json = parse_format3_cache_bytes(&json_raw, "rolling-extended-cache.json")
        .expect("parse Format 3 .json");
    let val_zst = parse_format3_cache_bytes(&zst_raw, "rolling-extended-cache.json.zst")
        .expect("parse Format 3 .json.zst (window_log=27)");
    assert_eq!(val_json, val_zst);

    let validator = CacheSchemaValidator::load(None).expect("load embedded schema");
    validator
        .validate(&val_json, "rolling-extended-cache.json")
        .expect("valid rolling cache must pass Draft 2020-12");

    // Verify compressed-only fixture (.json.zst with window_log=27) also validates cleanly
    let humble_raw = std::fs::read(fixtures.join("humble-extended-cache.json.zst")).unwrap();
    let humble_val = parse_format3_cache_bytes(&humble_raw, "humble-extended-cache.json.zst")
        .expect("parse humble .json.zst");
    validator
        .validate(&humble_val, "humble-extended-cache.json.zst")
        .expect("humble cache must pass Draft 2020-12");
}

#[test]
fn format3_parser_rejects_yaml_and_gzip_inputs() {
    let yaml_payload = b"type: cache\nversion: 3\n";
    let err = parse_format3_cache_bytes(yaml_payload, "rolling-extended-cache.yaml")
        .expect_err("YAML extension must be rejected");
    assert!(format!("{err:#}").contains("not supported"));

    let gz_magic = &[0x1F, 0x8B, 0x08, 0x00, 0x00, 0x00];
    let err_gz = parse_format3_cache_bytes(gz_magic, "rolling-extended-cache.json.zst")
        .expect_err("gzip magic bytes must be rejected");
    assert!(format!("{err_gz:#}").contains("gzip"));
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
        files.len() >= 9,
        "expected >=9 invalid fixtures, found {}",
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
            msg.contains("validation failed")
                || msg.contains("not supported")
                || msg.contains("JSON parse error")
                || msg.contains("gzip"),
            "unexpected error message for {}: {msg}",
            path.display()
        );
    }
}

#[test]
fn derive_extended_cache_url_handles_all_contract_patterns() {
    assert_eq!(
        derive_extended_cache_url("jazzy-cache.yaml.gz"),
        "jazzy-extended-cache.json.zst"
    );
    assert_eq!(
        derive_extended_cache_url("https://example.org/rolling-cache.yaml?token=123"),
        "https://example.org/rolling-extended-cache.json?token=123"
    );
    assert_eq!(
        derive_extended_cache_url("custom.yaml.gz"),
        "custom-extended.json.zst"
    );
    assert_eq!(
        derive_extended_cache_url("custom.yaml?v=2"),
        "custom-extended.json?v=2"
    );
    assert_eq!(
        derive_extended_cache_url("https://example.org/cachefile?k=v"),
        "https://example.org/cachefile-extended?k=v"
    );
}
