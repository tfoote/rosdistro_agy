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

"""Tests for layered config/profile parameterization, ROS env vars, and --data-dir persistence."""

from __future__ import annotations

import json
from pathlib import Path
import shutil

import pytest

from rosdistro_mcp.cli import parse_args
from rosdistro_mcp.config import DEFAULT_INDEX_URL, DEFAULT_REFRESH_INTERVAL
from rosdistro_mcp.state import AppState
from rosdistro_mcp.validation import SchemaValidator


def test_layered_config_precedence_and_profiles(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "active_profile": "fork-a",
                "profiles": {
                    "upstream": {
                        "index_url": DEFAULT_INDEX_URL,
                        "refresh_interval": 900,
                    },
                    "fork-a": {
                        "index_url": "https://raw.githubusercontent.com/acme/rosdistro/main/index-v4.yaml",
                        "distros": "humble,jazzy",
                        "refresh_interval": 300,
                    },
                    "offline": {
                        "cache_dir": "./local_caches",
                        "distros": "rolling",
                        "refresh_interval": 0,
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    # 1. Uses active_profile from <data-dir>/config.json and ignores placeholders / blanks
    cfg = parse_args(
        ["--data-dir", str(tmp_path)],
        env={
            "ROSDISTRO_INDEX_URL": "${ROSDISTRO_INDEX_URL}",
            "ROSDISTRO_MCP_DISTROS": "   ",
            "ROSDISTRO_MCP_REFRESH_INTERVAL": "<REFRESH>",
        },
    )
    assert cfg.active_profile == "fork-a"
    assert cfg.index_url == "https://raw.githubusercontent.com/acme/rosdistro/main/index-v4.yaml"
    assert cfg.distros == "humble,jazzy"
    assert cfg.refresh_interval == 300

    # 2. --profile selects offline profile and resolves relative cache_dir
    cfg_off = parse_args(["--data-dir", str(tmp_path), "--profile", "offline"], env={})
    assert cfg_off.active_profile == "offline"
    assert cfg_off.index_url is None
    assert cfg_off.cache_dir == tmp_path / "local_caches"
    assert cfg_off.distros == "rolling"
    assert cfg_off.refresh_interval == 0

    # 3. Standard ROSDISTRO_INDEX_URL env overrides config.json
    cfg_env = parse_args(
        ["--data-dir", str(tmp_path)],
        env={
            "ROSDISTRO_INDEX_URL": "https://raw.githubusercontent.com/override/rosdistro/main/index-v4.yaml",
            "ROSDISTRO_MCP_DISTROS": "rolling",
            "ROSDISTRO_MCP_REFRESH_INTERVAL": "120",
        },
    )
    assert cfg_env.index_url == "https://raw.githubusercontent.com/override/rosdistro/main/index-v4.yaml"
    assert cfg_env.distros == "rolling"
    assert cfg_env.refresh_interval == 120

    # 4. Explicit CLI --cache-dir overrides env ROSDISTRO_INDEX_URL cleanly
    cfg_cli = parse_args(
        ["--cache-dir", "/tmp/custom_cache", "--refresh-interval", "0"],
        env={"ROSDISTRO_INDEX_URL": "https://example.com/index-v4.yaml"},
    )
    assert cfg_cli.index_url is None
    assert cfg_cli.effective_index_url is None
    assert cfg_cli.cache_dir == Path("/tmp/custom_cache")
    assert cfg_cli.refresh_interval == 0

    # 5. Plain defaults
    cfg_def = parse_args([], env={})
    assert cfg_def.effective_index_url == DEFAULT_INDEX_URL
    assert cfg_def.refresh_interval == DEFAULT_REFRESH_INTERVAL


def test_source_fingerprint_isolates_forks(tmp_path: Path) -> None:
    sha = SchemaValidator().schema_sha256
    a1 = parse_args(["--index-url", "https://example.com/fork-a/index-v4.yaml", "--distros", "jazzy,humble"], env={})
    a2 = parse_args(["--index-url", "https://example.com/fork-a/index-v4.yaml", "--distros", "humble, jazzy"], env={})
    b1 = parse_args(["--index-url", "https://example.com/fork-b/index-v4.yaml", "--distros", "humble,jazzy"], env={})
    assert a1.source_fingerprint(sha) == a2.source_fingerprint(sha)
    assert a1.source_fingerprint(sha) != b1.source_fingerprint(sha)

    # Fingerprint remains stable after deleting leaf cache_dir under a symlinked ancestor
    real_parent = tmp_path / "real_parent"
    link_parent = tmp_path / "link_parent"
    leaf_real = real_parent / "src_cache"
    leaf_real.mkdir(parents=True)
    link_parent.symlink_to(real_parent, target_is_directory=True)
    cfg = parse_args(["--cache-dir", str(link_parent / "src_cache"), "--distros", "rolling"], env={})
    fp_before = cfg.source_fingerprint(sha)
    shutil.rmtree(leaf_real)
    fp_after = cfg.source_fingerprint(sha)
    assert fp_before == fp_after


def test_data_dir_persists_prebuilt_and_boots_offline(fixtures_dir: Path, tmp_path: Path) -> None:
    data_dir = tmp_path / "plugin_data"
    src_cache = tmp_path / "src_cache"
    src_cache.mkdir()
    shutil.copy2(
        fixtures_dir / "rolling-extended-cache.json.gz",
        src_cache / "rolling-extended-cache.json.gz",
    )

    data_dir.mkdir()
    (data_dir / "config.json").write_text(
        json.dumps(
            {
                "cache_dir": str(src_cache),
                "distros": "rolling",
                "refresh_interval": 0,
            }
        ),
        encoding="utf-8",
    )

    cfg = parse_args(["--data-dir", str(data_dir)], env={})
    state1 = AppState(cfg)
    try:
        state1.load_initial()
        assert state1.get_store().distros == ["rolling"]
    finally:
        state1.close()

    # Verify manifest + sqlite index written into --data-dir/prebuilt/<fp>
    sha = SchemaValidator().schema_sha256
    fp = cfg.source_fingerprint(sha)
    cached_dir = data_dir / "prebuilt" / fp
    assert (cached_dir / "manifest.json").is_file()
    assert (cached_dir / "index.db").is_file()

    # Delete source cache completely and verify second boot succeeds offline from cached prebuilt!
    shutil.rmtree(src_cache)
    state2 = AppState(cfg)
    try:
        state2.load_initial()
        assert state2.get_store().distros == ["rolling"]
        assert state2.get_store().get_package("slam_toolbox", "rolling")["name"] == "slam_toolbox"
    finally:
        state2.close()
