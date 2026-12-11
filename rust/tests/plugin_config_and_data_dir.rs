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

use std::collections::HashMap;
use std::path::PathBuf;
use std::process::{Command, Stdio};

use clap::Parser;
use rosdistro_mcp::cli::{Cli, DEFAULT_INDEX_URL, DEFAULT_REFRESH_INTERVAL};
use rosdistro_mcp::prebuilt::{load_prebuilt_if_matching, write_prebuilt_atomic};
use rosdistro_mcp::schema::CacheSchemaValidator;

fn shared_fixtures_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .expect("workspace root")
        .join("shared")
        .join("fixtures")
}

#[test]
fn cli_resolve_honors_precedence_and_ignores_placeholders() {
    let tmp = tempfile::tempdir().expect("tempdir");
    let cfg_path = tmp.path().join("config.json");
    std::fs::write(
        &cfg_path,
        r#"{
          "active_profile": "fork-a",
          "profiles": {
            "upstream": {
              "index_url": "https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml",
              "refresh_interval": 900
            },
            "fork-a": {
              "index_url": "https://raw.githubusercontent.com/acme/rosdistro/main/index-v4.yaml",
              "distros": "humble,jazzy",
              "refresh_interval": 300
            },
            "offline": {
              "cache_dir": "./local_caches",
              "distros": "rolling",
              "refresh_interval": 0
            }
          }
        }"#,
    )
    .expect("write config");

    // 1. Default active_profile from <data-dir>/config.json, ignoring blank / unexpanded placeholders
    let cli = Cli::try_parse_from(["rosdistro-mcp", "--data-dir", tmp.path().to_str().unwrap()])
        .expect("parse");
    let env_map: HashMap<&str, &str> = HashMap::from([
        ("ROSDISTRO_INDEX_URL", "${ROSDISTRO_INDEX_URL}"),
        ("ROSDISTRO_MCP_DISTROS", "   "),
        ("ROSDISTRO_MCP_REFRESH_INTERVAL", "<REFRESH>"),
    ]);
    let resolved = cli
        .resolve_with_env_lookup(|k| {
            env_map.get(k).and_then(|v| {
                let t = v.trim();
                if t.is_empty()
                    || (t.starts_with("${") && t.ends_with('}'))
                    || (t.starts_with('<') && t.ends_with('>'))
                {
                    None
                } else {
                    Some(t.to_string())
                }
            })
        })
        .expect("resolve");
    assert_eq!(resolved.active_profile.as_deref(), Some("fork-a"));
    assert_eq!(
        resolved.index_url.as_deref(),
        Some("https://raw.githubusercontent.com/acme/rosdistro/main/index-v4.yaml")
    );
    assert_eq!(resolved.distros.as_deref(), Some("humble,jazzy"));
    assert_eq!(resolved.refresh_interval, 300);

    // 2. Switching profile via --profile resolves relative cache_dir against config dir
    let cli_offline = Cli::try_parse_from([
        "rosdistro-mcp",
        "--data-dir",
        tmp.path().to_str().unwrap(),
        "--profile",
        "offline",
    ])
    .expect("parse offline");
    let res_offline = cli_offline
        .resolve_with_env_lookup(|_| None)
        .expect("resolve");
    assert_eq!(res_offline.active_profile.as_deref(), Some("offline"));
    assert_eq!(res_offline.index_url, None);
    assert_eq!(
        res_offline.cache_dir,
        Some(tmp.path().join("./local_caches"))
    );
    assert_eq!(res_offline.distros.as_deref(), Some("rolling"));
    assert_eq!(res_offline.refresh_interval, 0);

    // 3. Env ROSDISTRO_INDEX_URL overrides config.json
    let res_env = cli
        .resolve_with_env_lookup(|k| match k {
            "ROSDISTRO_INDEX_URL" => Some(
                "https://raw.githubusercontent.com/override/rosdistro/main/index-v4.yaml".into(),
            ),
            "ROSDISTRO_MCP_DISTROS" => Some("rolling".into()),
            "ROSDISTRO_MCP_REFRESH_INTERVAL" => Some("120".into()),
            _ => None,
        })
        .expect("resolve env");
    assert_eq!(
        res_env.index_url.as_deref(),
        Some("https://raw.githubusercontent.com/override/rosdistro/main/index-v4.yaml")
    );
    assert_eq!(res_env.distros.as_deref(), Some("rolling"));
    assert_eq!(res_env.refresh_interval, 120);

    // 4. Explicit CLI --cache-dir overrides env ROSDISTRO_INDEX_URL cleanly
    let cli_explicit = Cli::try_parse_from([
        "rosdistro-mcp",
        "--cache-dir",
        "/tmp/custom_cache",
        "--refresh-interval",
        "0",
    ])
    .expect("parse explicit");
    let res_cli = cli_explicit
        .resolve_with_env_lookup(|k| match k {
            "ROSDISTRO_INDEX_URL" => Some("https://example.com/index-v4.yaml".into()),
            _ => None,
        })
        .expect("resolve cli");
    assert_eq!(res_cli.index_url, None);
    assert_eq!(res_cli.effective_index_url(), None);
    assert_eq!(res_cli.cache_dir, Some(PathBuf::from("/tmp/custom_cache")));
    assert_eq!(res_cli.refresh_interval, 0);

    // 5. Unknown profile fails fast with clear message
    let cli_bad = Cli::try_parse_from([
        "rosdistro-mcp",
        "--data-dir",
        tmp.path().to_str().unwrap(),
        "--profile",
        "nonexistent",
    ])
    .expect("parse bad");
    let err = cli_bad
        .resolve_with_env_lookup(|_| None)
        .expect_err("unknown profile should error");
    assert!(err.to_string().contains("nonexistent"));

    // 6. Plain defaults without config or env
    let cli_default = Cli::try_parse_from(["rosdistro-mcp"]).expect("parse default");
    let res_default = cli_default
        .resolve_with_env_lookup(|_| None)
        .expect("resolve default");
    assert_eq!(
        res_default.effective_index_url().as_deref(),
        Some(DEFAULT_INDEX_URL)
    );
    assert_eq!(res_default.refresh_interval, DEFAULT_REFRESH_INTERVAL);
}

#[test]
fn source_fingerprint_isolates_forks_and_distros() {
    let validator = CacheSchemaValidator::load(None).expect("schema");
    let sha = validator.schema_sha256();

    let fork_a = Cli::try_parse_from([
        "rosdistro-mcp",
        "--index-url",
        "https://example.com/fork-a/index-v4.yaml",
        "--distros",
        "jazzy,humble",
    ])
    .unwrap()
    .resolve_with_env_lookup(|_| None)
    .unwrap();

    // Order-insensitive distro CSV produces identical fingerprint
    let fork_a_reordered = Cli::try_parse_from([
        "rosdistro-mcp",
        "--index-url",
        "https://example.com/fork-a/index-v4.yaml",
        "--distros",
        "humble, jazzy",
    ])
    .unwrap()
    .resolve_with_env_lookup(|_| None)
    .unwrap();

    let fork_b = Cli::try_parse_from([
        "rosdistro-mcp",
        "--index-url",
        "https://example.com/fork-b/index-v4.yaml",
        "--distros",
        "humble,jazzy",
    ])
    .unwrap()
    .resolve_with_env_lookup(|_| None)
    .unwrap();

    assert_eq!(
        fork_a.source_fingerprint(sha),
        fork_a_reordered.source_fingerprint(sha)
    );
    assert_ne!(
        fork_a.source_fingerprint(sha),
        fork_b.source_fingerprint(sha)
    );

    // Fingerprint for a local cache_dir must remain stable when the leaf directory is deleted,
    // even when an ancestor is a symlink (mirrors macOS `/var -> /private/var` & Windows short paths).
    #[cfg(unix)]
    {
        let tmp = tempfile::tempdir().expect("tempdir");
        let real_parent = tmp.path().join("real_parent");
        let link_parent = tmp.path().join("link_parent");
        let leaf_real = real_parent.join("src_cache");
        std::fs::create_dir_all(&leaf_real).expect("mkdir leaf");
        std::os::unix::fs::symlink(&real_parent, &link_parent).expect("symlink parent");

        let via_link = link_parent.join("src_cache");
        let cfg = Cli::try_parse_from([
            "rosdistro-mcp",
            "--cache-dir",
            via_link.to_str().unwrap(),
            "--distros",
            "rolling",
        ])
        .unwrap()
        .resolve_with_env_lookup(|_| None)
        .unwrap();
        let fp_existing = cfg.source_fingerprint(sha);

        std::fs::remove_dir_all(&leaf_real).expect("delete leaf");
        let fp_deleted = cfg.source_fingerprint(sha);
        assert_eq!(
            fp_existing, fp_deleted,
            "source_fingerprint must stay stable after deleting cache_dir under symlinked ancestor"
        );
    }
}

#[tokio::test]
async fn data_dir_prebuild_and_offline_cached_boot() {
    let fixtures = shared_fixtures_dir();
    let tmp = tempfile::tempdir().expect("tempdir");
    let data_dir = tmp.path().join("plugin_data");
    let src_cache = tmp.path().join("src_cache");
    std::fs::create_dir_all(&src_cache).expect("mkdir src_cache");
    std::fs::copy(
        fixtures.join("rolling-extended-cache.json.gz"),
        src_cache.join("rolling-extended-cache.json.gz"),
    )
    .expect("copy fixture");

    // 1. Prebuild into --data-dir using config.json + binary CLI
    let cfg_path = data_dir.join("config.json");
    std::fs::create_dir_all(&data_dir).expect("mkdir data_dir");
    std::fs::write(
        &cfg_path,
        serde_json::json!({
            "cache_dir": src_cache.to_string_lossy(),
            "distros": "rolling",
            "refresh_interval": 0
        })
        .to_string(),
    )
    .expect("write config.json");

    let bin = env!("CARGO_BIN_EXE_rosdistro-mcp");
    let status = Command::new(bin)
        .args(["--prebuild", "--data-dir", data_dir.to_str().unwrap()])
        .env_remove("ROSDISTRO_INDEX_URL")
        .env_remove("ROSDISTRO_MCP_CACHE_DIR")
        .env_remove("ROSDISTRO_MCP_DISTROS")
        .status()
        .expect("run prebuild");
    assert!(status.success(), "--prebuild with --data-dir must succeed");

    // 2. Verify schema-checked prebuilt load works and rejects mismatched schema hash
    let validator = CacheSchemaValidator::load(None).expect("schema");
    let resolved = Cli::try_parse_from(["rosdistro-mcp", "--data-dir", data_dir.to_str().unwrap()])
        .unwrap()
        .resolve_with_env_lookup(|_| None)
        .unwrap();
    let fp = resolved.source_fingerprint(validator.schema_sha256());
    let prebuilt_dir = data_dir.join("prebuilt").join(&fp);
    assert!(prebuilt_dir.join("manifest.json").is_file());

    assert!(
        load_prebuilt_if_matching(&prebuilt_dir, "0000000000000000")
            .unwrap()
            .is_none()
    );
    let (snap, _) = load_prebuilt_if_matching(&prebuilt_dir, validator.schema_sha256())
        .unwrap()
        .expect("matching schema should load");
    assert!(snap.distros.contains_key("rolling"));

    // Atomic rewrite round-trip
    write_prebuilt_atomic(&prebuilt_dir, &snap, validator.schema_sha256()).expect("atomic rewrite");
    assert!(
        load_prebuilt_if_matching(&prebuilt_dir, validator.schema_sha256())
            .unwrap()
            .is_some()
    );

    // 3. Delete source cache directory to prove offline boot from --data-dir works via stdio!
    std::fs::remove_dir_all(&src_cache).expect("delete source cache");

    let mut child = Command::new(bin)
        .args([
            "--transport",
            "stdio",
            "--data-dir",
            data_dir.to_str().unwrap(),
        ])
        .env_remove("ROSDISTRO_INDEX_URL")
        .env_remove("ROSDISTRO_MCP_CACHE_DIR")
        .env_remove("ROSDISTRO_MCP_DISTROS")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn stdio");

    use std::io::Write;
    let init_req = serde_json::json!({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0.1"}
        }
    });
    writeln!(child.stdin.as_mut().unwrap(), "{init_req}").expect("write init");
    drop(child.stdin.take());

    let output = child.wait_with_output().expect("wait stdio");
    assert!(
        output.status.success(),
        "offline stdio boot failed: stderr={}",
        String::from_utf8_lossy(&output.stderr)
    );
    let stdout_str = String::from_utf8_lossy(&output.stdout);
    let resp: serde_json::Value =
        serde_json::from_str(stdout_str.lines().next().expect("jsonrpc response"))
            .expect("valid jsonrpc");
    assert_eq!(resp["id"], 1);
    assert!(resp["result"]["serverInfo"].is_object());
}
