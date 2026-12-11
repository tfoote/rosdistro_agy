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

"""Tests for Format 3 JSON+gzip cache discovery, index filtering, local refresh, HTTP ETag polling, and corrupt reload resilience."""

from __future__ import annotations

import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import threading
from typing import Any

import pytest

from rosdistro_mcp.config import ServerConfig
from rosdistro_mcp.loader import CacheSourceLoader
from rosdistro_mcp.state import AppState
from rosdistro_mcp.validation import CacheValidationError, SchemaValidator


def _compress_gzip(raw: bytes) -> bytes:
    return gzip.compress(raw, compresslevel=9, mtime=0)


def test_cache_dir_deduplication_and_distro_filtering(fixtures_dir: Path, tmp_path: Path) -> None:
    # rolling has BOTH .json and .json.gz -> must load once
    cfg = ServerConfig(cache_dir=fixtures_dir)
    loader = CacheSourceLoader(cfg, SchemaValidator())
    res = loader.load_all(force=True)
    names = [d.name for d in res.distros]
    assert names == ["humble", "iron", "jazzy", "noetic", "rolling"]

    # Explicit CSV filter
    cfg_sub = ServerConfig(cache_dir=fixtures_dir, distros="humble,rolling")
    res_sub = CacheSourceLoader(cfg_sub, SchemaValidator()).load_all(force=True)
    assert [d.name for d in res_sub.distros] == ["humble", "rolling"]

    # Missing requested distro fails fast
    cfg_missing = ServerConfig(cache_dir=fixtures_dir, distros="humble,nonexistent")
    with pytest.raises(CacheValidationError, match="nonexistent"):
        CacheSourceLoader(cfg_missing, SchemaValidator()).load_all(force=True)

    # Directory containing ONLY legacy .yaml.gz is rejected (ignored -> empty discovery)
    yaml_only_dir = tmp_path / "yaml_only"
    yaml_only_dir.mkdir()
    shutil.copy2(fixtures_dir / "invalid" / "legacy_yaml_cache.yaml.gz", yaml_only_dir / "rolling-extended-cache.yaml.gz")
    with pytest.raises(CacheValidationError, match="No \\*-extended-cache\\.json"):
        CacheSourceLoader(ServerConfig(cache_dir=yaml_only_dir), SchemaValidator()).load_all(force=True)


def test_index_default_active_ros2_filtering_and_local_hot_reload(fixtures_dir: Path, tmp_path: Path) -> None:
    # Default omitted --distros on index-v4.yaml -> ONLY active ROS 2 distros (humble, jazzy, rolling)
    cfg = ServerConfig(index_url=str(fixtures_dir / "index-v4.yaml"))
    state = AppState(cfg)
    try:
        state.load_initial()
        code, ready = state.readyz_payload()
        assert code == 200
        assert ready["distros"] == ["humble", "jazzy", "rolling"]
        assert ready["snapshot_generation"] == 1
        assert state.refresh_once() is False
        assert state.readyz_payload()[1]["snapshot_generation"] == 1
    finally:
        state.close()

    # Local --cache-dir hot reload on JSON edit + corrupt rejection + recovery
    work = tmp_path / "local_caches"
    work.mkdir()
    target = work / "rolling-extended-cache.json"
    shutil.copy2(fixtures_dir / "rolling-extended-cache.json", target)

    local_state = AppState(ServerConfig(cache_dir=work, refresh_interval=0))
    try:
        local_state.load_initial()
        assert local_state.readyz_payload()[1]["snapshot_generation"] == 1
        assert local_state.refresh_once() is False

        # Valid edit -> hot reload to gen 2
        doc = json.loads(target.read_text(encoding="utf-8"))
        doc["generated_at"] = "2026-12-01T01:00:00Z"
        doc["repositories"]["local_new_pkg"] = {
            "distribution": {
                "source": {"type": "git", "url": "https://github.com/org/local_new_pkg.git", "version": "main"},
                "status": "maintained",
            },
            "metadata": {
                "ref": "9" * 40,
            },
            "packages": {
                "local_new_pkg": {
                    "source": {
                        "package_path": "",
                        "package.xml": (
                            '<?xml version="1.0"?><package format="2"><name>local_new_pkg</name>'
                            "<version>1.0.0</version><description>Added locally</description>"
                            '<maintainer email="dev@example.org">Dev</maintainer><license>Apache-2.0</license></package>'
                        ),
                    }
                }
            },
        }
        target.write_text(json.dumps(doc), encoding="utf-8")
        assert local_state.refresh_once() is True
        assert local_state.readyz_payload()[1]["snapshot_generation"] == 2
        assert local_state.get_store().get_package("local_new_pkg", "rolling")["version"] == "1.0.0"

        # Corrupt write -> rejected, stays on gen 2, /readyz stays 200 with error
        shutil.copy2(fixtures_dir / "invalid" / "missing_config.json", target)
        assert local_state.refresh_once() is False
        code_err, ready_err = local_state.readyz_payload()
        assert code_err == 200
        assert ready_err["snapshot_generation"] == 2
        assert ready_err["last_refresh_status"] == "error"
        assert "config" in (ready_err["last_refresh_error"] or "")
        assert local_state.get_store().get_package("local_new_pkg", "rolling")["name"] == "local_new_pkg"

        # Restore valid cache -> recovers to gen 3 and clears error!
        shutil.copy2(fixtures_dir / "rolling-extended-cache.json", target)
        assert local_state.refresh_once() is True
        code_rec, ready_rec = local_state.readyz_payload()
        assert code_rec == 200
        assert ready_rec["snapshot_generation"] == 3
        assert ready_rec["last_refresh_status"] == "ok"
        assert ready_rec["last_refresh_error"] is None
    finally:
        local_state.close()


def test_http_etag_polling_reload_and_recovery(fixtures_dir: Path) -> None:
    files = {p.name: p.read_bytes() for p in fixtures_dir.iterdir() if p.is_file()}
    etags = {k: f'"v1-{k}"' for k in files}
    requests_seen: list[dict[str, Any]] = []
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            name = self.path.lstrip("/").split("?", 1)[0]
            with lock:
                requests_seen.append({"name": name, "inm": self.headers.get("If-None-Match")})
                body = files.get(name)
                etag = etags.get(name)
            if body is None or etag is None:
                self.send_error(404)
                return
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", etag)
            # Simulate a CDN/server that adds Content-Encoding: gzip on .json.gz
            if name == "jazzy-extended-cache.json.gz":
                self.send_header("Content-Encoding", "gzip")
            self.end_headers()
            self.wfile.write(body)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()

    state = AppState(ServerConfig(index_url=f"http://127.0.0.1:{port}/index-v4.yaml", refresh_interval=0))
    try:
        state.load_initial()
        assert state.readyz_payload()[1]["distros"] == ["humble", "jazzy", "rolling"]

        # Conditional refresh -> sends If-None-Match and receives 304
        assert state.refresh_once() is False
        with lock:
            assert any(r["inm"] for r in requests_seen)

        # Corrupt rolling cache -> rejected, keeps gen 1, surfaces error
        corrupt = _compress_gzip((fixtures_dir / "invalid" / "extra_top_level_key.json").read_bytes())
        with lock:
            files["rolling-extended-cache.json.gz"] = corrupt
            etags["rolling-extended-cache.json.gz"] = '"v2-corrupt"'
        assert state.refresh_once() is False
        _, r_err = state.readyz_payload()
        assert r_err["snapshot_generation"] == 1
        assert r_err["last_refresh_status"] == "error"
        assert "unexpected_extra_key" in (r_err["last_refresh_error"] or "")

        # Recover with updated valid cache -> swaps to gen 2
        rolling_doc = json.loads((fixtures_dir / "rolling-extended-cache.json").read_text(encoding="utf-8"))
        rolling_doc["repositories"]["slam_toolbox"]["metadata"]["stars"] = 9999
        good_gz = _compress_gzip(json.dumps(rolling_doc).encode("utf-8"))
        with lock:
            files["rolling-extended-cache.json.gz"] = good_gz
            etags["rolling-extended-cache.json.gz"] = '"v3-good"'
        assert state.refresh_once() is True
        _, r_ok = state.readyz_payload()
        assert r_ok["snapshot_generation"] == 2
        assert r_ok["last_refresh_status"] == "ok"
        assert state.get_store().get_repo("slam_toolbox", "rolling")["stars"] == 9999
    finally:
        state.close()
        httpd.shutdown()
        httpd.server_close()
