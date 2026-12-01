"""Shared pytest configuration and fixture paths."""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SHARED_DIR = REPO_ROOT / "shared"
SHARED_FIXTURES_DIR = SHARED_DIR / "fixtures"
SHARED_SCHEMA_PATH = SHARED_DIR / "rosdistro_cache_3.schema.json"
GOLDEN_EXPECTED_PATH = SHARED_FIXTURES_DIR / "golden_expected.json"


@pytest.fixture(scope="session")
def fixtures_dir() -> Path:
    return SHARED_FIXTURES_DIR


@pytest.fixture(scope="session")
def schema_path() -> Path:
    return SHARED_SCHEMA_PATH
