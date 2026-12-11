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
fn format3_json_and_gzip_caches_parse_identically_and_pass_draft_2020_12() {
    let fixtures = shared_fixtures_dir();
    let json_raw = std::fs::read(fixtures.join("rolling-extended-cache.json")).unwrap();
    let gz_raw = std::fs::read(fixtures.join("rolling-extended-cache.json.gz")).unwrap();

    let val_json = parse_format3_cache_bytes(&json_raw, "rolling-extended-cache.json")
        .expect("parse Format 3 .json");
    let val_gz = parse_format3_cache_bytes(&gz_raw, "rolling-extended-cache.json.gz")
        .expect("parse Format 3 .json.gz");
    assert_eq!(val_json, val_gz);

    let validator = CacheSchemaValidator::load(None).expect("load embedded schema");
    validator
        .validate(&val_json, "rolling-extended-cache.json")
        .expect("valid rolling cache must pass Draft 2020-12");

    // Verify compressed-only fixture (.json.gz) also validates cleanly
    let humble_raw = std::fs::read(fixtures.join("humble-extended-cache.json.gz")).unwrap();
    let humble_val = parse_format3_cache_bytes(&humble_raw, "humble-extended-cache.json.gz")
        .expect("parse humble .json.gz");
    validator
        .validate(&humble_val, "humble-extended-cache.json.gz")
        .expect("humble cache must pass Draft 2020-12");
}

#[test]
fn format3_parser_rejects_yaml_and_zstd_inputs() {
    let yaml_payload = b"type: cache\nversion: 3\n";
    let err = parse_format3_cache_bytes(yaml_payload, "rolling-extended-cache.yaml")
        .expect_err("YAML extension must be rejected");
    assert!(format!("{err:#}").contains("not supported"));

    let zst_magic = &[0x28, 0xB5, 0x2F, 0xFD, 0x00, 0x00];
    let err_zst_ext = parse_format3_cache_bytes(zst_magic, "rolling-extended-cache.json.zst")
        .expect_err(".json.zst extension must be rejected");
    assert!(format!("{err_zst_ext:#}").contains("not supported"));

    let err_zst_magic = parse_format3_cache_bytes(zst_magic, "rolling-extended-cache.json.gz")
        .expect_err("zstd magic bytes must be rejected");
    assert!(format!("{err_zst_magic:#}").contains("zstd"));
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
        files.len() >= 10,
        "expected >=10 invalid fixtures, found {}",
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
                || msg.contains("zstd")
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
        "jazzy-extended-cache.json.gz"
    );
    assert_eq!(
        derive_extended_cache_url("https://example.org/rolling-cache.yaml?token=123"),
        "https://example.org/rolling-extended-cache.json?token=123"
    );
    assert_eq!(
        derive_extended_cache_url("custom.yaml.gz"),
        "custom-extended.json.gz"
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
