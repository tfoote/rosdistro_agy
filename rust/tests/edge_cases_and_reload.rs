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
use std::process::Command;

use rosdistro_mcp::cache_format::parse_format3_cache_bytes;
use rosdistro_mcp::ingest::{
    CacheSourceSpec, DistroMeta, IngestionClient, RefreshOutcome, build_distro_catalog,
};
use rosdistro_mcp::model::CatalogSnapshot;
use rosdistro_mcp::plugin_xml::{parse_plugin_definitions, parse_single_plugin_xml};
use rosdistro_mcp::schema::CacheSchemaValidator;
use rosdistro_mcp::search::tantivy_backend::TantivySearchBackend;
use serde_json::{Map, Value};
use std::collections::BTreeMap;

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
    patched_val["repositories"]["slam_toolbox"]["metadata"]["stars"] = serde_json::json!(2401);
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
fn handles_colocated_edge_cases_ignored_repos_moved_packages_filenames_and_version_placeholder() {
    let fixtures = shared_fixtures_dir();
    let raw = std::fs::read(fixtures.join("rolling-extended-cache.json")).unwrap();
    let mut val = parse_format3_cache_bytes(&raw, "rolling-extended-cache.json").unwrap();

    val["generated_at"] = Value::String("2026-12-10T16:45:00Z".to_string());

    // Mark `apriltag_ros` repo metadata as `rosindex_ignore: true`
    val["repositories"]["apriltag_ros"]["metadata"]["rosindex_ignore"] = Value::Bool(true);

    // Replace version with `:{version}` placeholder inside `rclcpp` package.xml
    let orig_xml = val["repositories"]["rclcpp"]["packages"]["rclcpp"]["source"]["package.xml"]
        .as_str()
        .unwrap()
        .replace("<version>21.2.0</version>", "<version>:{version}</version>");
    val["repositories"]["rclcpp"]["packages"]["rclcpp"]["source"]["package.xml"] =
        Value::String(orig_xml);

    // Cross-repo moved package: `a_new_repo` owns `source`, `z_old_repo` owns `release`
    let moved_xml = concat!(
        r#"<?xml version="1.0"?><package format="2"><name>moved_pkg</name>"#,
        "<version>3.1.0</version><description>Moved package</description>",
        r#"<maintainer email="dev@example.org">Dev</maintainer><license>Apache-2.0</license></package>"#
    );
    val["repositories"]["a_new_repo"] = serde_json::json!({
        "distribution": {
            "source": {"type": "git", "url": "https://github.com/org/a_new_repo.git", "version": "main"},
            "status": "maintained"
        },
        "metadata": {
            "ref": "cccccccccccccccccccccccccccccccccccccccc",
            "stars": 123,
            "readme": "# Plain markdown text",
            "readme_filename": "README.rst",
            "contributing": "# Plain contributing",
            "contributing_filename": "CONTRIBUTING.rst"
        },
        "packages": {
            "moved_pkg": {
                "source": {
                    "package_path": "",
                    "package.xml": moved_xml,
                    "msg_files": ["msg/Moved.msg"],
                    "msg_definitions": {"msg/Moved.msg": "bool ok"}
                }
            }
        },
        "source_failure": {
            "url": "https://github.com/org/a_new_repo.git",
            "version": "main",
            "failed_at": "2026-12-10T16:00:00Z",
            "permanent": false,
            "error": "Transient timeout"
        }
    });
    val["repositories"]["z_old_repo"] = serde_json::json!({
        "distribution": {
            "release": {
                "packages": ["moved_pkg"],
                "tags": {"release": "release/rolling/{package}/{version}"},
                "url": "https://github.com/org/z_old_repo-release.git",
                "version": "3.0.0-1"
            },
            "status": "maintained"
        },
        "packages": {
            "moved_pkg": {
                "release": {
                    "version": "3.0.0-1",
                    "package.xml": moved_xml,
                    "CHANGELOG.rst": "3.0.0\n* Initial release\n",
                    "srv_files": ["srv/ShouldBeIgnoredFromRelease.srv"]
                }
            }
        },
        "release_failures": {
            "moved_pkg": {
                "url": "https://github.com/org/z_old_repo-release.git",
                "version": "3.0.0-1",
                "failed_at": "2026-12-11T02:00:00Z",
                "permanent": true,
                "error": "invalid package.xml in release tag"
            }
        }
    });
    val["repositories"]["only_release_failure_repo"] = serde_json::json!({
        "release_failures": {
            "orphan_release_pkg": {
                "url": "https://github.com/org/orphan-release.git",
                "tag": "release/rolling/orphan_release_pkg/0.1.0-1",
                "failed_at": "2026-12-11T01:02:03Z"
            }
        }
    });
    val["repositories"]["legacy_underscore_ignore_repo"] = serde_json::json!({
        "distribution": {
            "source": {"type": "git", "url": "https://github.com/org/legacy_underscore_ignore.git", "version": "main"},
            "status": "maintained"
        },
        "metadata": {
            "ref": "dddddddddddddddddddddddddddddddddddddddd",
            "_ignored": true,
            "_rosindex_ignore": true
        },
        "packages": {
            "legacy_underscore_kept_pkg": {
                "source": {
                    "package_path": "",
                    "package.xml": concat!(
                        r#"<?xml version="1.0"?><package format="2"><name>legacy_underscore_kept_pkg</name>"#,
                        "<version>0.2.0</version><description>Underscore ignore flags are no longer honored</description>",
                        r#"<maintainer email="dev@example.org">Dev</maintainer><license>MIT</license></package>"#
                    )
                }
            }
        }
    });

    // Must pass strict Draft 2020-12 schema!
    let validator = CacheSchemaValidator::load(None).expect("load schema");
    validator
        .validate(&val, "colocated-edge-cases-test")
        .expect("colocated edge cases must validate");

    let catalog =
        build_distro_catalog(&val, &DistroMeta::from_name_only("rolling")).expect("build catalog");

    assert_eq!(catalog.last_updated, "2026-12-10T16:45:00Z");
    // Ignored repo must not index packages; legacy `_ignored` / `_rosindex_ignore` are NOT honored
    assert!(catalog.get_package("apriltag_ros").is_none());
    assert!(catalog.get_package("legacy_underscore_kept_pkg").is_some());
    // `:{version}` placeholder must be expanded from release_version (`21.2.0-1` -> `21.2.0`)
    assert_eq!(catalog.get_package("rclcpp").unwrap().version, "21.2.0");

    // Moved package stays attached to `a_new_repo`, preserves source interfaces & explicit doc filenames,
    // merges release metadata/changelog from `z_old_repo`, and preserves coexisting `source_failure`.
    let moved = catalog.get_package("moved_pkg").expect("moved_pkg present");
    assert_eq!(moved.repo, "a_new_repo");
    assert!(moved.released);
    assert_eq!(moved.release_version.as_deref(), Some("3.0.0-1"));
    assert_eq!(
        moved.doc_contents.changelog.as_deref(),
        Some("3.0.0\n* Initial release\n")
    );
    assert_eq!(moved.interfaces.msg_files.len(), 1);
    assert_eq!(moved.interfaces.msg_files[0].path, "msg/Moved.msg");
    assert!(moved.interfaces.srv_files.is_empty());
    assert!(
        moved
            .doc_contents
            .readme_raw_uri
            .as_deref()
            .unwrap_or("")
            .ends_with("/README.rst")
    );
    assert!(
        moved
            .doc_contents
            .contributing_raw_uri
            .as_deref()
            .unwrap_or("")
            .ends_with("/CONTRIBUTING.rst")
    );
    let moved_repo = catalog.get_repo("a_new_repo").unwrap();
    assert!(moved_repo.failed_info.is_some());
    assert!(moved_repo.git_ref.is_some());
    let moved_rf = moved
        .release_failure
        .as_ref()
        .expect("cross-repo release_failure propagated to moved_pkg");
    assert_eq!(
        moved_rf.url,
        "https://github.com/org/z_old_repo-release.git"
    );
    assert_eq!(moved_rf.tag, None);
    assert_eq!(moved_rf.permanent, Some(true));

    let rel_only_repo = catalog
        .get_repo("only_release_failure_repo")
        .expect("release_failures-only repo present");
    assert_eq!(
        rel_only_repo.uri,
        "https://github.com/org/orphan-release.git"
    );
    assert_eq!(
        rel_only_repo.version,
        "release/rolling/orphan_release_pkg/0.1.0-1"
    );
    assert!(!rel_only_repo.released);
    assert!(rel_only_repo.failed_info.is_none());
    let orphan_rf = rel_only_repo
        .release_failures
        .get("orphan_release_pkg")
        .expect("orphan_release_pkg entry");
    assert_eq!(orphan_rf.version, None);
    assert_eq!(orphan_rf.permanent, None);
    assert_eq!(orphan_rf.error, None);

    // Empty generated_at must fail fast instead of falling back to repo last_update_time
    let mut empty_gen = val.clone();
    empty_gen["generated_at"] = Value::String("   ".to_string());
    assert!(
        build_distro_catalog(&empty_gen, &DistroMeta::from_name_only("rolling")).is_err(),
        "empty generated_at must fail fast"
    );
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
fn cli_validate_only_accepts_json_gz_and_rejects_invalid_yaml_or_zstd() {
    let fixtures = shared_fixtures_dir();
    let bin = env!("CARGO_BIN_EXE_rosdistro-mcp");

    let ok_out = Command::new(bin)
        .arg("--validate-only")
        .arg(fixtures.join("rolling-extended-cache.json"))
        .arg(fixtures.join("humble-extended-cache.json.gz"))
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

    // Directory containing only legacy Format 3 .yaml.gz or deprecated .json.zst must fail cleanly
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

    let zst_path = tmp.path().join("rolling-extended-cache.json.zst");
    std::fs::write(&zst_path, [0x28u8, 0xB5, 0x2F, 0xFD, 0x00, 0x00]).expect("write zst");
    let zst_pos_out = Command::new(bin)
        .arg("--validate-only")
        .arg(&zst_path)
        .output()
        .expect("run --validate-only on zst file");
    assert!(!zst_pos_out.status.success());
    assert!(!zst_pos_out.stderr.is_empty());
}

#[test]
fn release_only_failure_coexistence_and_defensive_scanner_fields() {
    let fixtures = shared_fixtures_dir();
    let raw = std::fs::read(fixtures.join("rolling-extended-cache.json")).unwrap();
    let mut val = parse_format3_cache_bytes(&raw, "rolling-extended-cache.json").unwrap();

    // 1. Release-only package with BOTH cached release["package.xml"] AND release_failures[pkg]
    // (upstream rosdistro 4b0219fd: optional README.md/CHANGELOG.rst fetch failure on release-only package).
    let rel_coexist_xml = concat!(
        r#"<?xml version="1.0"?><package format="2"><name>rel_partial_pkg</name>"#,
        "<version>1.2.3</version><description>Release-only package with optional doc fetch failure</description>",
        r#"<maintainer email="dev@example.org">Dev</maintainer><license>Apache-2.0</license></package>"#
    );
    val["repositories"]["rel_partial_repo"] = serde_json::json!({
        "distribution": {
            "release": {
                "packages": ["rel_partial_pkg"],
                "tags": {"release": "release/rolling/{package}/{version}"},
                "url": "https://github.com/org/rel_partial-release.git",
                "version": "1.2.3-1"
            },
            "status": "maintained"
        },
        "packages": {
            "rel_partial_pkg": {
                "release": {
                    "version": "1.2.3-1",
                    "package.xml": rel_coexist_xml,
                    "README.md": null
                }
            }
        },
        "release_failures": {
            "rel_partial_pkg": {
                "url": "https://github.com/org/rel_partial-release.git",
                "version": "1.2.3-1",
                "tag": "release/rolling/rel_partial_pkg/1.2.3-1",
                "failed_at": "2026-12-16T08:00:00Z",
                "permanent": false,
                "error": "Failed to fetch optional README.md (HTTP 503)"
            }
        }
    });

    // 2. Custom scanner keys + unexpected/partial shapes on scanner-owned fields
    // (valid under simplified static schema where scanner keys use additionalProperties).
    let defensive_xml = concat!(
        r#"<?xml version="1.0"?><package format="2"><name>defensive_scan_pkg</name>"#,
        "<version>0.5.0</version><description>Tests defensive scanner field parsing</description>",
        r#"<maintainer email="dev@example.org">Dev</maintainer><license>MIT</license></package>"#
    );
    val["repositories"]["defensive_scan_repo"] = serde_json::json!({
        "distribution": {
            "source": {"type": "git", "url": "https://github.com/org/defensive_scan.git", "version": "main"},
            "status": "developed"
        },
        "metadata": {
            "ref": "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
            "readme": 42,
            "readme_filename": ["README.md"],
            "contributing": {"not": "a string"},
            "contributing_filename": 99,
            "custom_ci_badge": {"status": "passing"}
        },
        "packages": {
            "defensive_scan_pkg": {
                "source": {
                    "package_path": "",
                    "package.xml": defensive_xml,
                    "README.md": ["unexpected", "list"],
                    "CHANGELOG.rst": {"unexpected": "dict"},
                    "msg_files": "not-a-list",
                    "srv_files": ["srv/Good.srv", 123, null],
                    "msg_definitions": "not-a-dict",
                    "srv_definitions": {"srv/Good.srv": {"nested": "not-a-str"}},
                    "plugin_definitions": ["not-a-dict"],
                    "launch_files": ["launch/partial_launch.py"],
                    "launch_summaries": {
                        "launch/partial_launch.py": {
                            "description": "Summary missing format and with non-list args",
                            "args": "not-a-list",
                            "nodes": 7,
                            "includes": {"bad": true}
                        }
                    },
                    "custom_urdf_files": ["urdf/bot.urdf"]
                }
            }
        }
    });

    let validator = CacheSchemaValidator::load(None).expect("load schema");
    validator
        .validate(&val, "coexistence-and-defensive-scanners")
        .expect("coexistence and defensive scanner fields must validate");

    let catalog =
        build_distro_catalog(&val, &DistroMeta::from_name_only("rolling")).expect("build catalog");

    let pkg = catalog
        .get_package("rel_partial_pkg")
        .expect("rel_partial_pkg indexed from cached release package.xml");
    assert!(pkg.released);
    assert_eq!(pkg.release_version.as_deref(), Some("1.2.3-1"));
    assert_eq!(pkg.version, "1.2.3");
    let rf = pkg
        .release_failure
        .as_ref()
        .expect("release_failure coexists on release-only package");
    assert_eq!(
        rf.tag.as_deref(),
        Some("release/rolling/rel_partial_pkg/1.2.3-1")
    );
    assert_eq!(rf.permanent, Some(false));
    assert!(rf.error.as_deref().unwrap_or("").contains("README.md"));

    let repo = catalog
        .get_repo("rel_partial_repo")
        .expect("rel_partial_repo present");
    assert_eq!(repo.packages, vec!["rel_partial_pkg".to_string()]);
    assert!(repo.release_failures.contains_key("rel_partial_pkg"));

    let d_pkg = catalog
        .get_package("defensive_scan_pkg")
        .expect("defensive_scan_pkg present");
    assert!(!d_pkg.docs.has_readme);
    assert!(!d_pkg.docs.has_changelog);
    assert!(!d_pkg.docs.has_contributing);
    assert!(d_pkg.interfaces.msg_files.is_empty());
    assert_eq!(d_pkg.interfaces.srv_files.len(), 1);
    assert_eq!(d_pkg.interfaces.srv_files[0].path, "srv/Good.srv");
    assert!(!d_pkg.interfaces.srv_files[0].has_definition);
    assert_eq!(d_pkg.interfaces.launch_files.len(), 1);
    let lf = &d_pkg.interfaces.launch_files[0];
    assert!(lf.has_summary);
    assert_eq!(lf.format, None);
    assert_eq!(lf.arg_count, 0);
    assert_eq!(lf.node_count, 0);
    assert_eq!(lf.include_count, 0);

    let d_repo = catalog
        .get_repo("defensive_scan_repo")
        .expect("defensive_scan_repo present");
    assert!(!d_repo.has_readme);
    assert!(!d_repo.has_contributing);

    // Build Tantivy search index to verify launch_summary flattening handles partial/malformed shapes cleanly
    let mut distros = BTreeMap::new();
    distros.insert("rolling".to_string(), catalog);
    let snapshot = CatalogSnapshot {
        loaded_at: "2026-12-16T08:05:00Z".to_string(),
        distros,
    };
    let _backend =
        TantivySearchBackend::build_in_ram(&snapshot).expect("build tantivy index defensively");
}
