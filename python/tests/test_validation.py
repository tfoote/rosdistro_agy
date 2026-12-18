# Copyright 2026 Intrinsic Innovation LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Tests for strict Draft 2020-12 schema validation and Format 3 JSON/gzip loading."""

from __future__ import annotations

import gzip
from importlib import resources
from pathlib import Path

import pytest

from rosdistro_mcp.cli import main
from rosdistro_mcp.validation import (
    CacheValidationError,
    SchemaValidator,
    load_and_validate_cache_bytes,
    load_and_validate_cache_file,
)


def test_bundled_schema_matches_shared_verbatim(schema_path: Path) -> None:
    bundled = resources.files("rosdistro_mcp.schemas").joinpath("rosdistro_cache_3.schema.json").read_bytes()
    shared = schema_path.read_bytes()
    assert bundled == shared


def test_valid_fixtures_pass_schema_validation(fixtures_dir: Path) -> None:
    validator = SchemaValidator()
    for name in (
        "rolling-extended-cache.json",
        "rolling-extended-cache.json.gz",
        "humble-extended-cache.json.gz",
        "jazzy-extended-cache.json.gz",
        "iron-extended-cache.json.gz",
        "noetic-extended-cache.json.gz",
    ):
        data = load_and_validate_cache_file(fixtures_dir / name, validator)
        assert data["version"] == 3
        assert data["type"] == "cache"
        assert data["generated_at"].endswith("Z")


def test_all_invalid_fixtures_fail_with_descriptive_error(fixtures_dir: Path) -> None:
    validator = SchemaValidator()
    invalid_dir = fixtures_dir / "invalid"
    files = sorted(p for p in invalid_dir.iterdir() if p.is_file())
    assert len(files) >= 14
    for inv in files:
        with pytest.raises(CacheValidationError) as exc_info:
            load_and_validate_cache_file(inv, validator)
        err = exc_info.value
        assert str(inv) in str(err)
        if inv.suffix == ".json":
            assert err.json_path is not None and err.json_path.startswith("$")


def test_corrupt_gzip_zstd_yaml_and_json_fail_cleanly() -> None:
    validator = SchemaValidator()
    with pytest.raises(CacheValidationError, match="Gzip decompression failed"):
        load_and_validate_cache_bytes(b"\x1f\x8bnot-valid-gzip", validator, "bad.json.gz", is_gzip=True)

    with pytest.raises(CacheValidationError, match="Unsupported zstd"):
        load_and_validate_cache_bytes(b"\x28\xb5\x2f\xfd" + b"\x00" * 12, validator, "legacy.json.zst")

    with pytest.raises(CacheValidationError, match="JSON parse error"):
        load_and_validate_cache_bytes(gzip.compress(b"type: cache\nversion: 3\n"), validator, "legacy.yaml.gz")

    with pytest.raises(CacheValidationError, match="JSON parse error"):
        load_and_validate_cache_bytes(b"type: cache\nversion: 3\n", validator, "legacy.yaml", is_gzip=False)

    with pytest.raises(CacheValidationError, match="Expected top-level JSON object"):
        load_and_validate_cache_bytes(b"[1, 2, 3]", validator, "list.json", is_gzip=False)

    # Auto-detect gzip magic bytes on invalid schema payload
    bad_gz = gzip.compress(b'{"version": 2}')
    with pytest.raises(CacheValidationError):
        load_and_validate_cache_bytes(bad_gz, validator, "auto_gz")


def test_cli_validate_only_positional_and_dir(fixtures_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc_pos = main(["--validate-only", str(fixtures_dir / "rolling-extended-cache.json")])
    assert rc_pos == 0

    rc_gz = main(["--validate-only", str(fixtures_dir / "humble-extended-cache.json.gz")])
    assert rc_gz == 0

    rc_dir = main(["--validate-only", "--cache-dir", str(fixtures_dir)])
    assert rc_dir == 0

    rc_bad = main(["--validate-only", str(fixtures_dir / "invalid" / "missing_repo_ref.json")])
    assert rc_bad != 0
    captured = capsys.readouterr()
    assert "ref" in captured.err
    assert "$" in captured.err

    rc_yaml = main(["--validate-only", str(fixtures_dir / "invalid" / "legacy_yaml_cache.yaml.gz")])
    assert rc_yaml != 0
    captured2 = capsys.readouterr()
    assert captured2.err.strip()

    zst_path = tmp_path / "rolling-extended-cache.json.zst"
    zst_path.write_bytes(b"\x28\xb5\x2f\xfd" + b"\x00" * 16)
    rc_zst = main(["--validate-only", str(zst_path)])
    assert rc_zst != 0
    captured3 = capsys.readouterr()
    assert captured3.err.strip()


def test_bundled_schema_uses_native_anyof_and_validates_release_failures(fixtures_dir: Path) -> None:
    import copy

    validator = SchemaValidator()
    defs = validator.schema["$defs"]

    # Upstream rosdistro#222 replaced all 8 nullable object properties from oneOf to anyOf
    expected_anyof = [
        ("repository_entry", "distribution", "#/$defs/distribution_repository"),
        ("repository_entry", "metadata", "#/$defs/repository_metadata"),
        ("repository_entry", "source_failure", "#/$defs/failed_repo_entry"),
        ("package_entry", "release", "#/$defs/release_package_resources"),
        ("package_entry", "source", "#/$defs/source_package_resources"),
        ("distribution_repository", "doc", "#/$defs/doc_repository_spec"),
        ("distribution_repository", "release", "#/$defs/release_repository_spec"),
        ("distribution_repository", "source", "#/$defs/source_repository_spec"),
    ]
    for def_name, prop_name, ref_target in expected_anyof:
        prop_schema = defs[def_name]["properties"][prop_name]
        assert "oneOf" not in prop_schema
        assert prop_schema["anyOf"] == [{"$ref": ref_target}, {"type": "null"}]

    def _contains_key(node: object, needle: str) -> bool:
        if isinstance(node, dict):
            return needle in node or any(_contains_key(v, needle) for v in node.values())
        if isinstance(node, list):
            return any(_contains_key(v, needle) for v in node)
        return False

    assert not _contains_key(validator.schema, "oneOf")

    # Verify nullable anyOf errors still unwrap to the specific leaf JSONPath
    with pytest.raises(CacheValidationError) as exc_ref:
        load_and_validate_cache_file(fixtures_dir / "invalid" / "missing_repo_ref.json", validator)
    assert exc_ref.value.json_path == "$.repositories.rclcpp.metadata"
    assert "'ref' is a required property" in str(exc_ref.value)

    # Verify nested anyOf + allOf ($defs.vcs_repository_base) unwraps cleanly to missing 'url'
    with pytest.raises(CacheValidationError) as exc_dist:
        load_and_validate_cache_file(fixtures_dir / "invalid" / "invalid_distribution_repo.json", validator)
    assert exc_dist.value.json_path == "$.repositories.rclcpp.distribution.source"
    assert "'url' is a required property" in str(exc_dist.value)

    # Verify simplified schema defs: vcs_repository_base + shared resource_option + permanent_failure_retry_delta
    for spec_name in ("doc_repository_spec", "release_repository_spec", "source_repository_spec"):
        assert defs[spec_name]["allOf"] == [{"$ref": "#/$defs/vcs_repository_base"}]
    assert "metadata_option" not in defs
    for cfg_section in ("release_package_resources", "source_package_resources", "source_repo_metadata"):
        assert defs["cache_config"]["properties"][cfg_section]["additionalProperties"] == {
            "$ref": "#/$defs/resource_option"
        }
    assert defs["cache_config"]["properties"]["permanent_failure_retry_delta"] == {
        "$ref": "#/$defs/nullable_int"
    }

    # Verify release_failures schema rules (rosdistro#223): minimal required fields pass, invalid shapes fail
    valid = load_and_validate_cache_file(fixtures_dir / "rolling-extended-cache.json", validator)
    minimal_rf = copy.deepcopy(valid)
    minimal_rf["repositories"]["rel_fail_only"] = {
        "release_failures": {
            "minimal_pkg": {
                "url": "https://github.com/example/rel-release.git",
                "failed_at": "2026-12-11T00:00:00Z",
            }
        }
    }
    validator.validate(minimal_rf, "minimal_release_failure")

    bad_extra = copy.deepcopy(minimal_rf)
    bad_extra["repositories"]["rel_fail_only"]["release_failures"]["minimal_pkg"]["extra_field"] = 1
    with pytest.raises(CacheValidationError) as exc_extra:
        validator.validate(bad_extra, "bad_release_failure_extra")
    assert exc_extra.value.json_path is not None and "release_failures" in exc_extra.value.json_path

    # Verify config.permanent_failure_retry_delta accepts int, null, or omitted, and rejects string/bool
    for valid_val in (604800, None):
        cfg_ok = copy.deepcopy(valid)
        cfg_ok["config"]["permanent_failure_retry_delta"] = valid_val
        validator.validate(cfg_ok, f"perm_retry_{valid_val}")
    cfg_omitted = copy.deepcopy(valid)
    cfg_omitted["config"].pop("permanent_failure_retry_delta", None)
    validator.validate(cfg_omitted, "perm_retry_omitted")
    for invalid_val in ("7d", True):
        cfg_bad = copy.deepcopy(valid)
        cfg_bad["config"]["permanent_failure_retry_delta"] = invalid_val
        with pytest.raises(CacheValidationError) as exc_retry:
            validator.validate(cfg_bad, f"perm_retry_bad_{invalid_val}")
        assert exc_retry.value.json_path == "$.config.permanent_failure_retry_delta"

    # Verify simplified schema accepts custom third-party scanner fields on source_package_resources
    # (string/array/object/null) and repository_metadata (additionalProperties: true), while rejecting
    # disallowed scalar types (e.g. bool/number) on source_package_resources.
    custom_scan = copy.deepcopy(valid)
    custom_scan["repositories"]["rclcpp"]["metadata"]["custom_ci_badge"] = {"status": "passing", "score": 99}
    rclcpp_src = custom_scan["repositories"]["rclcpp"]["packages"]["rclcpp"]["source"]
    rclcpp_src["custom_urdf_files"] = ["urdf/robot.urdf"]
    rclcpp_src["custom_summary"] = {"version": 1, "tags": ["experimental"]}
    rclcpp_src["custom_note"] = "scanner extension"
    rclcpp_src["custom_empty"] = None
    validator.validate(custom_scan, "custom_scanner_extensions")

    bad_scan = copy.deepcopy(custom_scan)
    bad_scan["repositories"]["rclcpp"]["packages"]["rclcpp"]["source"]["custom_bad_bool"] = True
    with pytest.raises(CacheValidationError) as exc_scan:
        validator.validate(bad_scan, "custom_scanner_bad_bool")
    assert exc_scan.value.json_path is not None and "custom_bad_bool" in exc_scan.value.json_path
