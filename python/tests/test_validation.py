"""Tests for strict Draft 2020-12 schema validation and YAML/gzip loading."""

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
        "rolling-extended-cache.yaml",
        "rolling-extended-cache.yaml.gz",
        "humble-extended-cache.yaml.gz",
        "jazzy-extended-cache.yaml.gz",
        "iron-extended-cache.yaml.gz",
        "noetic-extended-cache.yaml.gz",
    ):
        data = load_and_validate_cache_file(fixtures_dir / name, validator)
        assert data["version"] == 3
        assert data["type"] == "cache"


def test_all_invalid_fixtures_fail_with_jsonpath(fixtures_dir: Path) -> None:
    validator = SchemaValidator()
    invalid_dir = fixtures_dir / "invalid"
    files = sorted(p for p in invalid_dir.iterdir() if p.is_file())
    assert len(files) >= 5
    for inv in files:
        with pytest.raises(CacheValidationError) as exc_info:
            load_and_validate_cache_file(inv, validator)
        err = exc_info.value
        assert err.json_path is not None and err.json_path.startswith("$")
        assert str(inv) in str(err)


def test_corrupt_gzip_and_yaml_fail_cleanly() -> None:
    validator = SchemaValidator()
    with pytest.raises(CacheValidationError, match="Gzip decompression failed"):
        load_and_validate_cache_bytes(b"\x1f\x8bnot-valid-gzip", validator, "bad.yaml.gz", is_gzip=True)

    with pytest.raises(CacheValidationError, match="YAML parse error"):
        load_and_validate_cache_bytes(b"foo: [unclosed", validator, "bad.yaml", is_gzip=False)

    with pytest.raises(CacheValidationError, match="Expected top-level mapping"):
        load_and_validate_cache_bytes(b"- just\n- a\n- list\n", validator, "list.yaml", is_gzip=False)

    # Auto-detect gzip magic bytes even without .gz hint
    bad_gz = gzip.compress(b"version: 2\n")
    with pytest.raises(CacheValidationError):
        load_and_validate_cache_bytes(bad_gz, validator, "auto_gz")


def test_cli_validate_only_positional_and_dir(fixtures_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc_pos = main(["--validate-only", str(fixtures_dir / "rolling-extended-cache.yaml")])
    assert rc_pos == 0

    rc_dir = main(["--validate-only", "--cache-dir", str(fixtures_dir)])
    assert rc_dir == 0

    rc_bad = main(["--validate-only", str(fixtures_dir / "invalid" / "missing_repo_ref.yaml")])
    assert rc_bad != 0
    captured = capsys.readouterr()
    assert "_ref" in captured.err
    assert "$" in captured.err
