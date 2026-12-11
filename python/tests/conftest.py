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
