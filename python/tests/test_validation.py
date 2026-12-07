"""Tests for strict Draft 2020-12 schema validation and Format 3 JSON/zstd loading."""

from __future__ import annotations

import gzip
from importlib import resources
from pathlib import Path

import pytest
import zstandard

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
        "rolling-extended-cache.json.zst",
        "humble-extended-cache.json.zst",
        "jazzy-extended-cache.json.zst",
        "iron-extended-cache.json.zst",
        "noetic-extended-cache.json.zst",
    ):
        data = load_and_validate_cache_file(fixtures_dir / name, validator)
        assert data["version"] == 3
        assert data["type"] == "cache"


def test_all_invalid_fixtures_fail_with_descriptive_error(fixtures_dir: Path) -> None:
    validator = SchemaValidator()
    invalid_dir = fixtures_dir / "invalid"
    files = sorted(p for p in invalid_dir.iterdir() if p.is_file())
    assert len(files) >= 9
    for inv in files:
        with pytest.raises(CacheValidationError) as exc_info:
            load_and_validate_cache_file(inv, validator)
        err = exc_info.value
        assert str(inv) in str(err)
        if inv.suffix == ".json":
            assert err.json_path is not None and err.json_path.startswith("$")


def test_corrupt_zstd_gzip_yaml_and_json_fail_cleanly() -> None:
    validator = SchemaValidator()
    with pytest.raises(CacheValidationError, match="Zstandard decompression failed"):
        load_and_validate_cache_bytes(b"\x28\xb5\x2f\xfdnot-valid-zstd", validator, "bad.json.zst", is_zstd=True)

    with pytest.raises(CacheValidationError, match="Unsupported gzip/YAML"):
        load_and_validate_cache_bytes(gzip.compress(b"version: 3\n"), validator, "legacy.yaml.gz")

    with pytest.raises(CacheValidationError, match="JSON parse error"):
        load_and_validate_cache_bytes(b"type: cache\nversion: 3\n", validator, "legacy.yaml", is_zstd=False)

    with pytest.raises(CacheValidationError, match="Expected top-level JSON object"):
        load_and_validate_cache_bytes(b"[1, 2, 3]", validator, "list.json", is_zstd=False)

    # Auto-detect zstd magic bytes with window_log=27 frame
    params = zstandard.ZstdCompressionParameters.from_level(3, enable_ldm=True, window_log=27)
    bad_zst = zstandard.ZstdCompressor(compression_params=params).compress(b'{"version": 2}')
    with pytest.raises(CacheValidationError):
        load_and_validate_cache_bytes(bad_zst, validator, "auto_zst")


def test_cli_validate_only_positional_and_dir(fixtures_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc_pos = main(["--validate-only", str(fixtures_dir / "rolling-extended-cache.json")])
    assert rc_pos == 0

    rc_zst = main(["--validate-only", str(fixtures_dir / "humble-extended-cache.json.zst")])
    assert rc_zst == 0

    rc_dir = main(["--validate-only", "--cache-dir", str(fixtures_dir)])
    assert rc_dir == 0

    rc_bad = main(["--validate-only", str(fixtures_dir / "invalid" / "missing_repo_ref.json")])
    assert rc_bad != 0
    captured = capsys.readouterr()
    assert "_ref" in captured.err
    assert "$" in captured.err

    rc_yaml = main(["--validate-only", str(fixtures_dir / "invalid" / "legacy_yaml_cache.yaml.gz")])
    assert rc_yaml != 0
    captured2 = capsys.readouterr()
    assert captured2.err.strip()
