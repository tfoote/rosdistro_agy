#!/usr/bin/env python3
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

"""Black-box MCP conformance suite for ROS Distro Format 3 JSON+gzip colocated MCP servers.

Validates any server binary/command (Python, Rust, etc.) purely via its CLI,
HTTP ops endpoints (/healthz, /readyz), Streamable HTTP (/mcp), and stdio transport
against shared/mcp_contract.md and shared/fixtures/golden_expected.json.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import deque
import gzip
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import IO, Any
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener

from mcp import MCPError
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client

DEFAULT_FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"
DEFAULT_SCHEMA_PATH = Path(__file__).resolve().parent.parent / "rosdistro_cache_3.schema.json"

REQUIRED_TOOLS = {
    "list_distros",
    "search_packages",
    "get_package",
    "get_package_docs",
    "get_package_dependencies",
    "search_interfaces",
    "search_repos",
    "get_repo",
    "compare_package_distros",
    "get_interface_details",
    "search_plugins",
    "search_system_dependencies",
    "get_system_dependency",
}

REQUIRED_RESOURCE_TEMPLATES = {
    "ros://distro/{distro}/package/{pkg}",
    "ros://distro/{distro}/package/{pkg}/readme",
    "ros://distro/{distro}/package/{pkg}/changelog",
    "ros://distro/{distro}/repo/{repo}",
    "ros://distro/{distro}/package/{pkg}/interface/{kind}/{name}",
    "ros://distro/{distro}/system_dep/{key}",
}

REQUIRED_PROMPTS = {
    "find_existing_ros_packages",
    "assess_package_suitability",
    "compose_ros_application",
}

DEP_ROLES = (
    "build_depend",
    "build_export_depend",
    "buildtool_depend",
    "buildtool_export_depend",
    "exec_depend",
    "doc_depend",
    "test_depend",
)


def compress_gzip(data_bytes: bytes) -> bytes:
    return gzip.compress(data_bytes, compresslevel=9, mtime=0)


def decompress_gzip(data_bytes: bytes) -> bytes:
    return gzip.decompress(data_bytes)


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def build_server_cmd(
    template: str,
    *,
    transport: str | None = None,
    host: str | None = None,
    port: int | None = None,
    cache_dir: str | Path | None = None,
    index_url: str | None = None,
    distros: str | None = None,
    refresh_interval: int | None = None,
    schema_path: str | Path | None = None,
    prebuilt_path: str | Path | None = None,
    prebuild: bool = False,
    validate_only: bool = False,
    positional_files: list[str | Path] | None = None,
) -> list[str]:
    placeholders = (
        "{transport}",
        "{host}",
        "{port}",
        "{cache_dir}",
        "{index_url}",
        "{distros}",
        "{refresh_interval}",
        "{schema_path}",
        "{prebuilt_path}",
    )
    if any(p in template for p in placeholders):
        formatted = template.format(
            transport=transport or "http",
            host=host or "127.0.0.1",
            port=port or 8000,
            cache_dir=str(cache_dir) if cache_dir is not None else "",
            index_url=index_url or "",
            distros=distros or "",
            refresh_interval=refresh_interval if refresh_interval is not None else 900,
            schema_path=str(schema_path) if schema_path is not None else "",
            prebuilt_path=str(prebuilt_path) if prebuilt_path is not None else "",
        )
        args = shlex.split(formatted)
        if prebuild and "--prebuild" not in args:
            args.append("--prebuild")
        if validate_only and "--validate-only" not in args:
            args.append("--validate-only")
    else:
        args = shlex.split(template)
        if transport is not None:
            args.extend(["--transport", transport])
        if host is not None:
            args.extend(["--host", host])
        if port is not None:
            args.extend(["--port", str(port)])
        if cache_dir is not None:
            args.extend(["--cache-dir", str(cache_dir)])
        if index_url is not None:
            args.extend(["--index-url", index_url])
        if distros is not None:
            args.extend(["--distros", distros])
        if refresh_interval is not None:
            args.extend(["--refresh-interval", str(refresh_interval)])
        if schema_path is not None:
            args.extend(["--schema-path", str(schema_path)])
        if prebuilt_path is not None:
            args.extend(["--prebuilt-path", str(prebuilt_path)])
        if prebuild:
            args.append("--prebuild")
        if validate_only:
            args.append("--validate-only")
    for pf in positional_files or []:
        args.append(str(pf))
    return args


def start_server_proc(cmd: list[str]) -> tuple[subprocess.Popen[str], IO[str], IO[str]]:
    out_f = tempfile.TemporaryFile(mode="w+", encoding="utf-8")
    err_f = tempfile.TemporaryFile(mode="w+", encoding="utf-8")
    proc = subprocess.Popen(cmd, stdout=out_f, stderr=err_f, text=True)
    return proc, out_f, err_f


def read_proc_logs(out_f: IO[str], err_f: IO[str]) -> tuple[str, str]:
    out_f.seek(0)
    err_f.seek(0)
    return out_f.read(), err_f.read()


def stop_server_proc(proc: subprocess.Popen[str], out_f: IO[str], err_f: IO[str]) -> None:
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
    finally:
        out_f.close()
        err_f.close()


_LOCAL_HTTP_OPENER = build_opener(ProxyHandler({}))


def _http_get_sync(url: str, timeout: float = 2.0) -> tuple[int, str]:
    try:
        with _LOCAL_HTTP_OPENER.open(url, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            body = resp.read().decode("utf-8", errors="replace")
            return int(status), body
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        exc.close()
        return int(exc.code), body


async def _http_get_json(url: str, timeout: float = 2.0) -> tuple[int, Any]:
    status, body = await asyncio.to_thread(_http_get_sync, url, timeout)
    return status, json.loads(body)


async def wait_for_readyz(
    port: int,
    proc: subprocess.Popen[str],
    out_f: IO[str],
    err_f: IO[str],
    timeout: float = 20.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    url = f"http://127.0.0.1:{port}/readyz"
    last_err: str | None = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            stdout, stderr = read_proc_logs(out_f, err_f)
            raise AssertionError(
                f"Server exited early with code {proc.returncode}.\nSTDOUT:\n{stdout}\nSTDERR:\n{stderr}"
            )
        try:
            status, body = await asyncio.to_thread(_http_get_sync, url, 2.0)
            if status == 200:
                return json.loads(body)
            last_err = f"HTTP {status}: {body}"
        except Exception as exc:  # noqa: BLE001
            last_err = repr(exc)
        await asyncio.sleep(0.15)
    stdout, stderr = read_proc_logs(out_f, err_f)
    raise AssertionError(
        f"Timed out waiting for {url} (last error: {last_err})\nSTDOUT:\n{stdout}\nSTDERR:\n{stderr}"
    )


def parse_tool_json(result: Any, tool_name: str) -> dict[str, Any]:
    assert not result.is_error, f"Tool {tool_name} unexpectedly returned error: {result.content}"
    assert result.content, f"Tool {tool_name} returned empty content"
    text = getattr(result.content[0], "text", None)
    assert isinstance(text, str), f"Tool {tool_name} first content item has no text: {result.content[0]}"
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AssertionError(f"Tool {tool_name} returned non-JSON text: {text[:300]}") from exc
    assert isinstance(data, dict), f"Tool {tool_name} expected JSON object, got {type(data)}"
    return data


async def call_json_tool(session: ClientSession, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    res = await session.call_tool(name, arguments or {})
    return parse_tool_json(res, name)


def compute_expected_bfs_forward(pkgs: dict[str, Any], start_pkg: str, max_depth: int) -> tuple[dict[str, int], set[str]]:
    visited_depth: dict[str, int] = {}
    system_deps: set[str] = set(pkgs[start_pkg]["dependencies"]["system"])
    q: deque[tuple[str, int]] = deque([(start_pkg, 0)])
    seen = {start_pkg}
    while q:
        cur, d = q.popleft()
        if d >= max_depth:
            continue
        for nxt in pkgs[cur]["dependencies"]["ros"]:
            if nxt in pkgs and nxt not in seen:
                seen.add(nxt)
                visited_depth[nxt] = d + 1
                if d + 1 < max_depth:
                    system_deps.update(pkgs[nxt]["dependencies"]["system"])
                q.append((nxt, d + 1))
    return visited_depth, system_deps


def compute_expected_bfs_reverse(pkgs: dict[str, Any], start_pkg: str, max_depth: int) -> dict[str, int]:
    visited_depth: dict[str, int] = {}
    q: deque[tuple[str, int]] = deque([(start_pkg, 0)])
    seen = {start_pkg}
    while q:
        cur, d = q.popleft()
        if d >= max_depth:
            continue
        for nxt in pkgs[cur]["dependants"]:
            if nxt in pkgs and nxt not in seen:
                seen.add(nxt)
                visited_depth[nxt] = d + 1
                q.append((nxt, d + 1))
    return visited_depth


# ---------------------------------------------------------------------------
# Mock HTTP Server for Index + ETag Hot-Reload + Corrupt-Reload Resilience
# ---------------------------------------------------------------------------


class _StatefulMockHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:  # noqa: N802
        state = self.server.mock_state  # type: ignore[attr-defined]
        rel = self.path.split("?", 1)[0].lstrip("/")
        if not rel:
            self.send_error(404)
            return

        with state["lock"]:
            state["requests"].append(
                {
                    "path": rel,
                    "if_none_match": self.headers.get("If-None-Match"),
                    "if_modified_since": self.headers.get("If-Modified-Since"),
                }
            )
            payload = state["files"].get(rel)
            if payload is None:
                self.send_error(404)
                return
            etag = f'"{state["etags"][rel]}"'
            last_mod = state["last_modified"][rel]
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Last-Modified", last_mod)
                self.end_headers()
                return

        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("ETag", etag)
        self.send_header("Last-Modified", last_mod)
        self.end_headers()
        self.wfile.write(payload)


class MockDistroHttpServer:
    def __init__(self, source_dir: Path) -> None:
        self.files: dict[str, bytes] = {}
        self.etags: dict[str, str] = {}
        self.last_modified: dict[str, str] = {}
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        for p in sorted(source_dir.iterdir()):
            if p.is_file():
                data = p.read_bytes()
                self.files[p.name] = data
                self.etags[p.name] = f"v1-{len(data)}"
                self.last_modified[p.name] = "Tue, 01 Dec 2026 00:00:00 GMT"

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _StatefulMockHandler)
        self._httpd.mock_state = {  # type: ignore[attr-defined]
            "files": self.files,
            "etags": self.etags,
            "last_modified": self.last_modified,
            "requests": self.requests,
            "lock": self.lock,
        }
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def update_file(self, name: str, data: bytes, etag: str, last_modified: str) -> None:
        with self.lock:
            self.files[name] = data
            self.etags[name] = etag
            self.last_modified[name] = last_modified


# ---------------------------------------------------------------------------
# Conformance Test Suites
# ---------------------------------------------------------------------------


def suite_validate_only(server_cmd: str, fixtures_dir: Path, schema_path: Path) -> None:
    # 1. Valid local cache-dir (.json and .json.gz)
    cmd = build_server_cmd(
        server_cmd,
        validate_only=True,
        cache_dir=fixtures_dir,
        schema_path=schema_path,
    )
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, f"--validate-only failed on valid fixtures:\n{res.stderr}\n{res.stdout}"

    # 2. Valid local index-v4.yaml
    cmd_idx = build_server_cmd(
        server_cmd,
        validate_only=True,
        index_url=str(fixtures_dir / "index-v4.yaml"),
        distros="all",
        schema_path=schema_path,
    )
    res_idx = subprocess.run(cmd_idx, capture_output=True, text=True, timeout=30)
    assert res_idx.returncode == 0, f"--validate-only failed on index-v4.yaml:\n{res_idx.stderr}"

    # 3. Valid positional files (.json and .json.gz)
    for valid_file in ("rolling-extended-cache.json", "humble-extended-cache.json.gz"):
        pos_cmd = build_server_cmd(
            server_cmd,
            validate_only=True,
            schema_path=schema_path,
            positional_files=[fixtures_dir / valid_file],
        )
        pos_res = subprocess.run(pos_cmd, capture_output=True, text=True, timeout=30)
        assert pos_res.returncode == 0, f"--validate-only {valid_file} failed:\n{pos_res.stderr}"

    # 3b. Deprecated .json.zst positional file and zstd-only --cache-dir must fail cleanly
    with tempfile.TemporaryDirectory(prefix="conformance_zstd_") as tmp:
        zst_file = Path(tmp) / "rolling-extended-cache.json.zst"
        zst_file.write_bytes(b"\x28\xb5\x2f\xfd" + b"\x00" * 16)
        zst_pos_res = subprocess.run(
            build_server_cmd(server_cmd, validate_only=True, schema_path=schema_path, positional_files=[zst_file]),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert zst_pos_res.returncode != 0, "Deprecated .json.zst unexpectedly passed positional --validate-only!"
        assert zst_pos_res.stderr.strip(), "Deprecated .json.zst produced empty stderr"

        zst_dir_res = subprocess.run(
            build_server_cmd(server_cmd, validate_only=True, cache_dir=tmp, schema_path=schema_path),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert zst_dir_res.returncode != 0, "Directory containing only .json.zst unexpectedly passed!"

    # 4. Every invalid fixture must fail --validate-only non-zero with descriptive stderr
    invalid_dir = fixtures_dir / "invalid"
    invalid_files = sorted(p for p in invalid_dir.iterdir() if p.is_file())
    assert len(invalid_files) >= 9, f"Expected >=9 invalid fixtures, found {invalid_files}"
    for inv in invalid_files:
        if inv.suffix == ".json":
            with tempfile.TemporaryDirectory(prefix="conformance_invalid_") as tmp:
                shutil.copy2(inv, Path(tmp) / "rolling-extended-cache.json")
                bad_cmd = build_server_cmd(
                    server_cmd,
                    validate_only=True,
                    cache_dir=tmp,
                    schema_path=schema_path,
                )
                bad_res = subprocess.run(bad_cmd, capture_output=True, text=True, timeout=30)
                assert bad_res.returncode != 0, f"Invalid fixture {inv.name} unexpectedly passed --validate-only!"
                assert bad_res.stderr.strip(), f"Invalid fixture {inv.name} produced empty stderr"
        else:
            # legacy_yaml_cache.yaml.gz: must fail both as positional argument and when ignored in empty --cache-dir
            pos_bad_cmd = build_server_cmd(
                server_cmd,
                validate_only=True,
                schema_path=schema_path,
                positional_files=[inv],
            )
            pos_bad_res = subprocess.run(pos_bad_cmd, capture_output=True, text=True, timeout=30)
            assert pos_bad_res.returncode != 0, f"Format 3 YAML {inv.name} unexpectedly passed positional --validate-only!"
            assert pos_bad_res.stderr.strip(), f"Format 3 YAML {inv.name} produced empty stderr"

            with tempfile.TemporaryDirectory(prefix="conformance_legacy_yaml_") as tmp:
                shutil.copy2(inv, Path(tmp) / "rolling-extended-cache.yaml.gz")
                dir_bad_cmd = build_server_cmd(
                    server_cmd,
                    validate_only=True,
                    cache_dir=tmp,
                    schema_path=schema_path,
                )
                dir_bad_res = subprocess.run(dir_bad_cmd, capture_output=True, text=True, timeout=30)
                assert dir_bad_res.returncode != 0, "Directory containing only Format 3 .yaml.gz unexpectedly passed!"

    # 5. Initial HTTP startup fail-fast on invalid JSON fixture and on YAML-only cache-dir
    for bad_file in (invalid_dir / "missing_package_path.json", invalid_dir / "empty_pkg_key.json"):
        with tempfile.TemporaryDirectory(prefix="conformance_failfast_") as tmp:
            shutil.copy2(bad_file, Path(tmp) / "rolling-extended-cache.json")
            port = pick_free_port()
            ff_cmd = build_server_cmd(
                server_cmd,
                transport="http",
                host="127.0.0.1",
                port=port,
                cache_dir=tmp,
                refresh_interval=0,
                schema_path=schema_path,
            )
            ff_res = subprocess.run(ff_cmd, capture_output=True, text=True, timeout=20)
            assert ff_res.returncode != 0, f"Server started with invalid {bad_file.name} instead of failing fast!"


async def suite_prebuild(server_cmd: str, fixtures_dir: Path, schema_path: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="conformance_prebuilt_") as tmp:
        prebuilt_target = Path(tmp) / "index_artifact"
        cmd = build_server_cmd(
            server_cmd,
            prebuild=True,
            cache_dir=fixtures_dir,
            prebuilt_path=prebuilt_target,
            schema_path=schema_path,
        )
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        assert res.returncode == 0, f"--prebuild failed:\n{res.stderr}\n{res.stdout}"
        assert prebuilt_target.exists(), f"--prebuild did not create {prebuilt_target}"
        if prebuilt_target.is_dir():
            assert any(prebuilt_target.rglob("*")), f"Prebuilt directory {prebuilt_target} is empty"
        else:
            assert prebuilt_target.stat().st_size > 0, f"Prebuilt file {prebuilt_target} is empty"

        port = pick_free_port()
        srv_cmd = build_server_cmd(
            server_cmd,
            transport="http",
            host="127.0.0.1",
            port=port,
            prebuilt_path=prebuilt_target,
            refresh_interval=0,
            schema_path=schema_path,
        )
        proc, out_f, err_f = start_server_proc(srv_cmd)
        try:
            ready = await wait_for_readyz(port, proc, out_f, err_f)
            assert ready["status"] == "ready"
            assert sorted(ready["distros"]) == ["humble", "iron", "jazzy", "noetic", "rolling"]
            async with streamable_http_client(f"http://127.0.0.1:{port}/mcp") as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    pkg = await call_json_tool(session, "get_package", {"package": "slam_toolbox", "distro": "rolling"})
                    assert pkg["name"] == "slam_toolbox"
                    assert pkg["docs"]["readme_kept_lines"] == 100
                    assert pkg["docs"]["readme_total_lines"] == 185
                    iface = await call_json_tool(
                        session,
                        "get_interface_details",
                        {"package": "sensor_msgs", "path": "msg/LaserScan.msg", "distro": "rolling"},
                    )
                    assert "angle_increment" in (iface.get("definition") or "")
                    dep = await call_json_tool(session, "get_system_dependency", {"key": "eigen", "distro": "rolling"})
                    assert dep["key"] == "eigen"
        finally:
            stop_server_proc(proc, out_f, err_f)


def _assert_package_matches_golden(actual: dict[str, Any], g: dict[str, Any], pkg_name: str, distro: str) -> None:
    assert actual["distro"] == distro
    assert actual["name"] == pkg_name
    assert actual["version"] == g["version"], f"{pkg_name} version mismatch: {actual['version']} != {g['version']}"
    assert actual["repo"] == g["repo"]
    assert actual["package_path"] == g["package_path"]
    assert actual["description"] == g["description"]
    assert actual["build_type"] == g["build_type"]
    assert actual["licenses"] == g["licenses"]
    assert actual["maintainers"] == g["maintainers"]
    assert actual["authors"] == g["authors"]
    assert actual["urls"] == g["urls"]
    assert actual["deprecated"] == g["deprecated"]
    assert actual["is_deprecated"] == g["is_deprecated"]
    assert actual["released"] == g["released"]
    assert actual["release_version"] == g["release_version"]
    assert actual["release_failure"] == g["release_failure"], (
        f"{pkg_name} release_failure mismatch: {actual['release_failure']} != {g['release_failure']}"
    )
    assert actual["core_tier"] == g["core_tier"], f"{pkg_name} core_tier mismatch: {actual['core_tier']} != {g['core_tier']}"
    assert actual["plugins"] == g["plugins"]
    assert actual["plugin_classes"] == g["plugin_classes"], (
        f"{pkg_name} plugin_classes mismatch: {actual['plugin_classes']} != {g['plugin_classes']}"
    )
    assert actual["dependants_count"] == g["dependants_count"]
    assert actual["dependencies"]["ros"] == g["dependencies"]["ros"]
    assert actual["dependencies"]["system"] == g["dependencies"]["system"]
    for role in DEP_ROLES:
        assert actual["dependencies"]["by_tag"][role] == g["dependencies"]["by_tag"][role], (
            f"{pkg_name} by_tag[{role}] mismatch: {actual['dependencies']['by_tag'][role]} != {g['dependencies']['by_tag'][role]}"
        )
    assert actual["docs"] == g["docs"], f"{pkg_name} docs mismatch: {actual['docs']} != {g['docs']}"
    assert actual["links"] == g["links"], f"{pkg_name} links mismatch: {actual['links']} != {g['links']}"
    assert actual["interfaces"] == g["interfaces"], f"{pkg_name} interfaces mismatch: {actual['interfaces']} != {g['interfaces']}"


async def suite_http_conformance(server_cmd: str, fixtures_dir: Path, schema_path: Path) -> None:
    golden = json.loads((fixtures_dir / "golden_expected.json").read_text(encoding="utf-8"))
    rolling_golden = golden["distros"]["rolling"]
    rolling_pkgs = rolling_golden["packages"]
    rolling_repos = rolling_golden["repos"]

    port = pick_free_port()
    cmd = build_server_cmd(
        server_cmd,
        transport="http",
        host="127.0.0.1",
        port=port,
        cache_dir=fixtures_dir,
        refresh_interval=0,
        schema_path=schema_path,
    )
    proc, out_f, err_f = start_server_proc(cmd)
    try:
        ready = await wait_for_readyz(port, proc, out_f, err_f)
        assert ready["status"] == "ready"
        assert ready["distros"] == ["humble", "iron", "jazzy", "noetic", "rolling"]
        assert ready["snapshot_generation"] >= 1
        assert isinstance(ready["loaded_at"], str) and ready["loaded_at"].endswith("Z")
        assert ready["last_refresh_status"] == "ok"
        assert ready["last_refresh_error"] is None

        hz_status, hz_json = await _http_get_json(f"http://127.0.0.1:{port}/healthz", timeout=5.0)
        assert hz_status == 200
        assert hz_json == {"status": "ok"}

        async with streamable_http_client(f"http://127.0.0.1:{port}/mcp") as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()

                # Capability discovery (13 tools, 7 resources, 3 prompts)
                tools_res = await session.list_tools()
                tool_names = {t.name for t in tools_res.tools}
                assert REQUIRED_TOOLS.issubset(tool_names), f"Missing tools: {REQUIRED_TOOLS - tool_names}"

                res_list = await session.list_resources()
                static_uris = {str(r.uri) for r in res_list.resources}
                assert "ros://distros" in static_uris, f"Missing ros://distros in {static_uris}"

                tmpl_list = await session.list_resource_templates()
                tmpl_uris = {t.uri_template for t in tmpl_list.resource_templates}
                assert REQUIRED_RESOURCE_TEMPLATES.issubset(tmpl_uris), (
                    f"Missing resource templates: {REQUIRED_RESOURCE_TEMPLATES - tmpl_uris}"
                )

                prompts_res = await session.list_prompts()
                prompt_names = {p.name for p in prompts_res.prompts}
                assert REQUIRED_PROMPTS.issubset(prompt_names), f"Missing prompts: {REQUIRED_PROMPTS - prompt_names}"

                # 1. list_distros (verifies rolling .json/.json.gz deduplication + self-describing distro metadata + counts!)
                distros_payload = await call_json_tool(session, "list_distros")
                assert distros_payload["default_distro"] == "rolling"
                by_name = {d["name"]: d for d in distros_payload["distros"]}
                assert sorted(by_name.keys()) == ["humble", "iron", "jazzy", "noetic", "rolling"]
                for d_name, d_info in by_name.items():
                    gd = golden["distros"][d_name]
                    assert d_info["distribution_type"] == gd["distribution_type"], f"{d_name} distribution_type mismatch"
                    assert d_info["distribution_status"] == gd["distribution_status"], f"{d_name} distribution_status mismatch"
                    assert d_info["python_version"] == gd["python_version"], f"{d_name} python_version mismatch"
                    assert d_info["last_updated"] == gd["last_updated"], f"{d_name} last_updated (generated_at) mismatch"
                    assert d_info["package_count"] == gd["package_count"], f"{d_name} pkg count mismatch"
                    assert d_info["repo_count"] == gd["repo_count"], f"{d_name} repo count mismatch"
                    assert d_info["failed_repo_count"] == gd["failed_repo_count"], f"{d_name} failed repo count mismatch"
                    assert d_info["release_failure_count"] == gd["release_failure_count"], (
                        f"{d_name} release_failure_count mismatch"
                    )
                    assert d_info["has_rosdep"] == gd["has_rosdep"], f"{d_name} has_rosdep mismatch"
                    assert d_info["rosdep_key_count"] == gd["rosdep_key_count"], f"{d_name} rosdep_key_count mismatch"
                    assert d_info["plugin_count"] == gd["plugin_count"], f"{d_name} plugin_count mismatch"
                    assert d_info["interface_definition_count"] == gd["interface_definition_count"], (
                        f"{d_name} interface_definition_count mismatch"
                    )
                    assert d_info["launch_summary_count"] == gd["launch_summary_count"], (
                        f"{d_name} launch_summary_count mismatch"
                    )
                    assert d_info["config_summary"]["rosdep_enabled"] == (d_name not in ("iron", "noetic"))

                # Self-describing distribution_type == "ros1" works in standalone --cache-dir mode!
                noetic_pkg = await call_json_tool(
                    session, "get_package", {"package": "roscpp_noetic_pkg", "distro": "noetic"}
                )
                assert noetic_pkg["links"]["docs_uri"] == "https://docs.ros.org/en/noetic/api/roscpp_noetic_pkg/html/"

                # 2. get_package across edge-case packages + omitted default distro == rolling
                for pkg_name in (
                    "nav2_planner",
                    "nav2_bringup",
                    "nav_msgs",
                    "slam_toolbox",
                    "apriltag_ros",
                    "camera_calibration",
                    "image_proc",
                    "diff_drive_controller",
                    "mppi_experimental_controller",
                    "fmt1_bridge_utils",
                    "legacy_tf_bridge",
                    "vendor_lidar_driver",
                    "pointcloud_to_laserscan",
                    "rclcpp",
                    "rclpy",
                    "sensor_msgs",
                    "ros_core",
                    "ros_base",
                    "desktop",
                    "desktop_full",
                ):
                    actual_pkg = await call_json_tool(session, "get_package", {"package": pkg_name, "distro": "rolling"})
                    _assert_package_matches_golden(actual_pkg, rolling_pkgs[pkg_name], pkg_name, "rolling")

                default_pkg = await call_json_tool(session, "get_package", {"package": "slam_toolbox"})
                assert default_pkg["distro"] == "rolling"

                # Verify REP-149 condition filtering explicitly
                rclcpp_deps = (await call_json_tool(session, "get_package", {"package": "rclcpp", "distro": "rolling"}))["dependencies"]
                assert "std_msgs" in rclcpp_deps["ros"]
                assert "roscpp_legacy_skip" not in rclcpp_deps["system"] and "roscpp_legacy_skip" not in rclcpp_deps["ros"]
                rclpy_deps = (await call_json_tool(session, "get_package", {"package": "rclpy", "distro": "rolling"}))["dependencies"]
                assert "python3-numpy" in rclpy_deps["system"]
                assert "python-enum34" not in rclpy_deps["system"]

                # 3. get_package_docs (structured truncation, NO sentinel line!)
                docs_default = await call_json_tool(session, "get_package_docs", {"package": "slam_toolbox"})
                assert docs_default["readme"]["present"] is True
                assert docs_default["readme"]["truncated"] is True
                assert docs_default["readme"]["kept_lines"] == 100
                assert docs_default["readme"]["total_lines"] == 185
                assert docs_default["readme"]["source"] == "package"
                assert "slam_toolbox" in docs_default["readme"]["content"]
                assert "Truncated content" not in docs_default["readme"]["content"]
                assert docs_default["changelog"] is None
                assert docs_default["contributing"] is None

                docs_all = await call_json_tool(
                    session,
                    "get_package_docs",
                    {
                        "package": "slam_toolbox",
                        "distro": "rolling",
                        "include_readme": True,
                        "include_changelog": True,
                        "include_contributing": True,
                    },
                )
                assert docs_all["changelog"]["present"] is True
                assert docs_all["changelog"]["truncated"] is False
                assert docs_all["changelog"]["kept_lines"] is None
                assert docs_all["changelog"]["total_lines"] is None
                assert docs_all["contributing"]["present"] is True
                assert docs_all["contributing"]["truncated"] is False
                assert docs_all["contributing"]["kept_lines"] is None
                assert docs_all["contributing"]["total_lines"] is None
                assert docs_all["contributing"]["raw_uri"].endswith("/CONTRIBUTING.md")

                docs_root = await call_json_tool(
                    session,
                    "get_package_docs",
                    {"package": "pointcloud_to_laserscan", "include_readme": True, "include_contributing": True},
                )
                assert docs_root["readme"]["present"] is True
                assert docs_root["readme"]["source"] == "repo_root"
                assert docs_root["readme"]["truncated"] is True
                assert docs_root["readme"]["kept_lines"] == 20
                assert docs_root["readme"]["total_lines"] == 75
                assert docs_root["readme"]["raw_uri"].endswith("/README.rst"), (
                    f"Expected explicit readme_filename README.rst, got {docs_root['readme']['raw_uri']}"
                )
                assert docs_root["contributing"]["present"] is True
                assert docs_root["contributing"]["truncated"] is True
                assert docs_root["contributing"]["kept_lines"] == 10
                assert docs_root["contributing"]["total_lines"] == 32
                assert docs_root["contributing"]["raw_uri"].endswith("/CONTRIBUTING.rst"), (
                    f"Expected explicit contributing_filename CONTRIBUTING.rst, got {docs_root['contributing']['raw_uri']}"
                )

                docs_missing = await call_json_tool(session, "get_package_docs", {"package": "sensor_msgs"})
                assert docs_missing["readme"]["present"] is False
                assert docs_missing["readme"]["truncated"] is False
                assert docs_missing["readme"]["kept_lines"] is None
                assert docs_missing["readme"]["total_lines"] is None
                assert docs_missing["readme"]["content"] is None

                # 4. get_package_dependencies (forward, reverse, both, depth=1, depth=2)
                deps_bt = await call_json_tool(
                    session,
                    "get_package_dependencies",
                    {"package": "nav2_bt_navigator", "distro": "rolling", "direction": "both", "depth": 1},
                )
                assert deps_bt["forward"]["system"] == rolling_pkgs["nav2_bt_navigator"]["dependencies"]["system"]
                assert {d["name"] for d in deps_bt["forward"]["ros"]} == set(rolling_pkgs["nav2_bt_navigator"]["dependencies"]["ros"])
                assert {d["name"] for d in deps_bt["reverse"]["dependants"]} == set(rolling_pkgs["nav2_bt_navigator"]["dependants"])

                deps_fwd_only = await call_json_tool(
                    session, "get_package_dependencies", {"package": "nav2_bt_navigator", "direction": "forward", "depth": 1}
                )
                assert deps_fwd_only["reverse"] is None
                deps_rev_only = await call_json_tool(
                    session, "get_package_dependencies", {"package": "rclcpp", "direction": "reverse", "depth": 1}
                )
                assert deps_rev_only["forward"] is None
                assert {d["name"] for d in deps_rev_only["reverse"]["dependants"]} == set(rolling_pkgs["rclcpp"]["dependants"])

                deps_d2 = await call_json_tool(
                    session, "get_package_dependencies", {"package": "desktop_full", "distro": "rolling", "direction": "forward", "depth": 2}
                )
                exp_d2, exp_sys_d2 = compute_expected_bfs_forward(rolling_pkgs, "desktop_full", 2)
                actual_d2 = {item["name"]: item["depth"] for item in deps_d2["forward"]["ros"]}
                assert actual_d2 == exp_d2, f"depth=2 mismatch: {actual_d2} != {exp_d2}"
                assert sorted(deps_d2["forward"]["system"]) == sorted(exp_sys_d2)

                deps_rev_d2 = await call_json_tool(
                    session, "get_package_dependencies", {"package": "std_msgs", "distro": "rolling", "direction": "reverse", "depth": 2}
                )
                exp_rev_d2 = compute_expected_bfs_reverse(rolling_pkgs, "std_msgs", 2)
                actual_rev_d2 = {item["name"]: item["depth"] for item in deps_rev_d2["reverse"]["dependants"]}
                assert actual_rev_d2 == exp_rev_d2, f"reverse depth=2 mismatch: {actual_rev_d2} != {exp_rev_d2}"

                # 5. search_interfaces + include_content + content search + get_interface_details
                act_res = await call_json_tool(
                    session, "search_interfaces", {"query": "NavigateToPose", "kind": "action", "include_content": False}
                )
                act_hit = next(
                    r for r in act_res["results"] if r["package"] == "nav2_msgs" and r["name"] == "NavigateToPose"
                )
                assert act_hit["has_definition"] is True
                assert act_hit["has_summary"] is False
                assert act_hit["definition"] is None
                assert act_hit["launch_summary"] is None

                act_content_res = await call_json_tool(
                    session, "search_interfaces", {"query": "behavior_tree distance_remaining", "kind": "action", "include_content": True}
                )
                act_hit2 = next(
                    r for r in act_content_res["results"] if r["package"] == "nav2_msgs" and r["name"] == "NavigateToPose"
                )
                assert "distance_remaining" in (act_hit2["definition"] or "")
                assert act_hit2["launch_summary"] is None

                launch_res = await call_json_tool(
                    session, "search_interfaces", {"query": "autostart", "kind": "launch", "include_content": True}
                )
                nav_l = next(
                    r for r in launch_res["results"] if r["package"] == "nav2_bringup" and r["name"] == "navigation_launch"
                )
                assert nav_l["has_summary"] is True and nav_l["has_definition"] is False
                assert nav_l["launch_summary"]["format"] == "python"

                msg_res = await call_json_tool(session, "search_interfaces", {"query": "angle_increment intensities", "kind": "msg"})
                assert any(r["package"] == "sensor_msgs" and r["name"] == "LaserScan" for r in msg_res["results"])

                srv_res = await call_json_tool(session, "search_interfaces", {"query": "ClearEntireCostmap", "kind": "srv"})
                assert any(r["package"] == "nav2_msgs" and r["name"] == "ClearEntireCostmap" for r in srv_res["results"])

                # 5b. get_interface_details across .msg/.srv/.action/.py/.xml/.yml/empty-yaml/null-definition/null-summary
                for pkg_name, iface_path in (
                    ("sensor_msgs", "msg/LaserScan.msg"),
                    ("nav2_msgs", "srv/ClearEntireCostmap.srv"),
                    ("nav2_msgs", "action/NavigateToPose.action"),
                    ("nav2_bringup", "launch/navigation_launch.py"),
                    ("nav2_bringup", "launch/localization_launch.xml"),
                    ("apriltag_ros", "launch/tag_36h11.launch.yml"),
                    ("nav2_bringup", "launch/nav2_params.yaml"),
                    ("nav_msgs", "srv/GetPlan.srv"),
                    ("camera_calibration", "launch/cameracalibrator.launch.py"),
                ):
                    det = await call_json_tool(
                        session, "get_interface_details", {"package": pkg_name, "path": iface_path, "distro": "rolling"}
                    )
                    exp_det = rolling_golden["interface_details"][f"{pkg_name}::{iface_path}"]
                    assert det == exp_det, f"get_interface_details mismatch for {pkg_name}::{iface_path}"

                # 6. search_packages (ranking, tokenization, filters, has_plugins, interface/launch/plugin BM25)
                sp_slam = await call_json_tool(session, "search_packages", {"query": "lidar slam", "limit": 5})
                assert sp_slam["results"] and sp_slam["results"][0]["name"] == "slam_toolbox"
                top_item = sp_slam["results"][0]
                for key in (
                    "name", "version", "repo", "description", "build_type", "licenses",
                    "released", "deprecated", "core_tier", "stars", "tags",
                    "dependants_count", "last_commit_time", "msg_count", "srv_count",
                    "action_count", "launch_count", "plugin_count", "score",
                ):
                    assert key in top_item, f"Missing key {key} in search_packages result"
                assert isinstance(top_item["deprecated"], bool)
                assert top_item["plugin_count"] == 0

                sp_tag = await call_json_tool(session, "search_packages", {"query": "apriltag"})
                assert sp_tag["results"] and sp_tag["results"][0]["name"] == "apriltag_ros"

                sp_camel = await call_json_tool(session, "search_packages", {"query": "PointCloud2 LaserScan"})
                assert any(r["name"] in {"sensor_msgs", "pointcloud_to_laserscan"} for r in sp_camel["results"][:3])

                # BM25 finds package via interface definition field / launch node / plugin class description
                sp_iface_field = await call_json_tool(session, "search_packages", {"query": "angle_increment intensities"})
                assert any(r["name"] == "sensor_msgs" for r in sp_iface_field["results"][:3])
                sp_launch_arg = await call_json_tool(session, "search_packages", {"query": "turtlebot3_world amcl"})
                assert any(r["name"] == "nav2_bringup" for r in sp_launch_arg["results"][:3])
                sp_plugin_txt = await call_json_tool(session, "search_packages", {"query": "NavfnPlanner GlobalPlanner"})
                assert any(r["name"] == "nav2_planner" for r in sp_plugin_txt["results"][:3])

                # Deprecated exclusion + ranking penalty
                sp_tf_all = await call_json_tool(session, "search_packages", {"query": "tf bridge"})
                assert any(r["name"] == "legacy_tf_bridge" for r in sp_tf_all["results"])
                sp_tf_no_dep = await call_json_tool(
                    session, "search_packages", {"query": "tf bridge", "exclude_deprecated": True}
                )
                assert all(not r["deprecated"] and r["name"] != "legacy_tf_bridge" for r in sp_tf_no_dep["results"])

                sp_tf2 = await call_json_tool(session, "search_packages", {"query": "tf2"})
                names_tf2 = [r["name"] for r in sp_tf2["results"]]
                assert "tf2_ros" in names_tf2
                if "legacy_tf_bridge" in names_tf2:
                    assert names_tf2.index("tf2_ros") < names_tf2.index("legacy_tf_bridge")

                # Filter checks including has_plugins
                sp_plugins = await call_json_tool(session, "search_packages", {"has_plugins": True, "limit": 20})
                assert {r["name"] for r in sp_plugins["results"]} == {
                    "diff_drive_controller",
                    "image_proc",
                    "mppi_experimental_controller",
                    "nav2_planner",
                }
                assert all(r["plugin_count"] >= 1 for r in sp_plugins["results"])
                sp_no_plugins = await call_json_tool(session, "search_packages", {"has_plugins": False, "limit": 50})
                assert all(r["plugin_count"] == 0 for r in sp_no_plugins["results"])

                sp_py = await call_json_tool(session, "search_packages", {"build_type": "ament_python", "limit": 20})
                assert sp_py["results"] and all(r["build_type"] == "ament_python" for r in sp_py["results"])
                sp_act = await call_json_tool(session, "search_packages", {"has_actions": True, "limit": 20})
                assert {r["name"] for r in sp_act["results"]} == {"nav2_msgs"}
                sp_core = await call_json_tool(session, "search_packages", {"core_tier": "ros_core", "limit": 20})
                assert {r["name"] for r in sp_core["results"]} == {"rclcpp", "rclpy", "ros_core", "std_msgs"}
                sp_rel = await call_json_tool(session, "search_packages", {"released_only": True, "limit": 50})
                assert all(r["released"] is True for r in sp_rel["results"])
                assert "pointcloud_to_laserscan" not in {r["name"] for r in sp_rel["results"]}
                sp_mit = await call_json_tool(session, "search_packages", {"license": "MIT", "limit": 20})
                assert any(r["name"] == "apriltag_ros" for r in sp_mit["results"])
                sp_maint = await call_json_tool(session, "search_packages", {"maintainer": "Macenski", "limit": 20})
                assert {"nav2_planner", "slam_toolbox"}.issubset({r["name"] for r in sp_maint["results"]})

                # 6b. search_plugins (filters, sorting, pagination)
                pl_all = await call_json_tool(session, "search_plugins", {"query": "", "distro": "rolling", "limit": 20})
                assert pl_all["total_matches"] == 4
                pl_base = await call_json_tool(
                    session, "search_plugins", {"query": "", "base_class_type": "nav2_core", "distro": "rolling"}
                )
                assert {r["package"] for r in pl_base["results"]} == {"mppi_experimental_controller", "nav2_planner"}
                pl_pkg = await call_json_tool(
                    session, "search_plugins", {"query": "", "package": "diff_drive_controller", "distro": "rolling"}
                )
                assert len(pl_pkg["results"]) == 1
                assert pl_pkg["results"][0]["name"] == "diff_drive_controller::DiffDriveController"
                pl_q = await call_json_tool(
                    session, "search_plugins", {"query": "Dijkstra costmaps", "distro": "rolling"}
                )
                assert pl_q["results"] and pl_q["results"][0]["package"] == "nav2_planner"

                # 6c. search_system_dependencies & get_system_dependency
                sd_all = await call_json_tool(
                    session, "search_system_dependencies", {"query": "", "distro": "rolling", "limit": 20}
                )
                assert sd_all["has_rosdep"] is True
                assert sd_all["total_matches"] == rolling_golden["rosdep_key_count"]
                assert any(r["key"] == "unused_rosdep_key_demo" for r in sd_all["results"])

                sd_used = await call_json_tool(
                    session, "search_system_dependencies", {"query": "", "used_only": True, "distro": "rolling", "limit": 20}
                )
                assert all(r["dependants_count"] > 0 and r["key"] != "unused_rosdep_key_demo" for r in sd_used["results"])

                sd_pip = await call_json_tool(
                    session, "search_system_dependencies", {"query": "", "installer": "pip", "distro": "rolling"}
                )
                assert {r["key"] for r in sd_pip["results"]} == {"python3-numpy", "wildcard_only_dep"}

                sd_jammy = await call_json_tool(
                    session,
                    "search_system_dependencies",
                    {"query": "", "os_name": "ubuntu", "os_version": "jammy", "distro": "rolling"},
                )
                assert any(r["key"] == "behaviortree_cpp_v3" for r in sd_jammy["results"])

                sd_noble = await call_json_tool(
                    session,
                    "search_system_dependencies",
                    {"query": "", "os_name": "ubuntu", "os_version": "noble", "distro": "rolling"},
                )
                assert all(r["key"] != "behaviortree_cpp_v3" for r in sd_noble["results"])

                # Missing rosdep_resources in iron returns graceful empty payload in search_system_dependencies
                sd_iron = await call_json_tool(
                    session, "search_system_dependencies", {"query": "eigen", "distro": "iron"}
                )
                assert sd_iron["has_rosdep"] is False and sd_iron["total_matches"] == 0 and sd_iron["results"] == []

                # get_system_dependency
                g_eigen = await call_json_tool(session, "get_system_dependency", {"key": "eigen", "distro": "rolling"})
                exp_eigen = rolling_golden["rosdep"]["eigen"]
                assert g_eigen["description"] == exp_eigen["description"]
                assert g_eigen["platforms"] == exp_eigen["platforms"]
                assert g_eigen["installers"] == exp_eigen["installers"]
                assert g_eigen["raw"] == exp_eigen["raw"]
                assert g_eigen["resolved"] == exp_eigen["resolved"]
                assert g_eigen["dependants"]["packages"] == exp_eigen["dependants"]

                g_bt_jammy = await call_json_tool(
                    session,
                    "get_system_dependency",
                    {"key": "behaviortree_cpp_v3", "os_name": "ubuntu", "os_version": "jammy", "distro": "rolling"},
                )
                assert "ubuntu" in g_bt_jammy["resolved"] and "ros-humble-behaviortree-cpp-v3" in json.dumps(g_bt_jammy["resolved"])

                g_bt_noble = await call_json_tool(
                    session,
                    "get_system_dependency",
                    {"key": "behaviortree_cpp_v3", "os_name": "ubuntu", "os_version": "noble", "distro": "rolling"},
                )
                assert g_bt_noble["resolved"] == {"ubuntu": {"noble": None}}

                g_wild = await call_json_tool(
                    session,
                    "get_system_dependency",
                    {"key": "wildcard_only_dep", "os_name": "ubuntu", "os_version": "noble", "distro": "rolling"},
                )
                assert "some-py-pkg" in json.dumps(g_wild["resolved"])

                # 7. search_repos & get_repo (including source_failure & release_failures)
                sr_nav = await call_json_tool(session, "search_repos", {"query": "navigation", "released_only": True})
                assert any(
                    r["name"] == "navigation2" and r["packages_count"] == 5 and r["release_failure_count"] == 0
                    for r in sr_nav["results"]
                )

                sr_tf = await call_json_tool(session, "search_repos", {"query": "tf_tools", "distro": "rolling"})
                assert any(
                    r["name"] == "tf_tools" and r["failed"] is False and r["release_failure_count"] == 1
                    for r in sr_tf["results"]
                )

                gr_nav = await call_json_tool(session, "get_repo", {"repo": "navigation2", "distro": "rolling"})
                exp_nav = rolling_repos["navigation2"]
                assert gr_nav["name"] == "navigation2"
                assert gr_nav["stars"] == exp_nav["stars"]
                assert gr_nav["links"] == exp_nav["links"]
                assert gr_nav["release_failures"] == {}
                assert sorted(p["name"] for p in gr_nav["packages"]) == sorted(exp_nav["packages"])

                gr_tf = await call_json_tool(session, "get_repo", {"repo": "tf_tools", "distro": "rolling"})
                assert gr_tf["failed_info"] is None
                assert gr_tf["release_failures"] == rolling_repos["tf_tools"]["release_failures"]

                gr_rel_fail = await call_json_tool(session, "get_repo", {"repo": "broken_release_repo", "distro": "rolling"})
                assert gr_rel_fail["failed_info"] is None
                assert gr_rel_fail["release_failures"] == rolling_repos["broken_release_repo"]["release_failures"]
                assert gr_rel_fail["release_failures"]["broken_release_pkg"]["tag"] is None
                assert gr_rel_fail["release_failures"]["broken_release_pkg"]["error"] is None

                gr_fail = await call_json_tool(session, "get_repo", {"repo": "broken_upstream_driver", "distro": "rolling"})
                assert gr_fail["failed_info"] == rolling_repos["broken_upstream_driver"]["failed_info"]
                assert gr_fail["release_failures"] == {}

                # 8. compare_package_distros
                cmp_exp = await call_json_tool(session, "compare_package_distros", {"package": "mppi_experimental_controller"})
                assert cmp_exp["present_in"] == ["rolling"]
                assert cmp_exp["distros"]["rolling"]["present"] is True
                assert cmp_exp["distros"]["humble"]["present"] is False

                cmp_slam = await call_json_tool(session, "compare_package_distros", {"package": "slam_toolbox"})
                assert cmp_slam["present_in"] == ["humble", "jazzy", "rolling"]
                assert cmp_slam["distros"]["humble"]["version"] != cmp_slam["distros"]["rolling"]["version"]

                # 9. Pagination checks across all paginated tools
                # 9a. search_packages
                paged_pkgs: list[str] = []
                offset: int | None = 0
                expected_total_pkgs = len(rolling_pkgs)
                while offset is not None:
                    page = await call_json_tool(
                        session, "search_packages", {"query": "", "distro": "rolling", "limit": 10, "offset": offset}
                    )
                    assert page["offset"] == offset
                    assert page["limit"] == 10
                    assert page["total_matches"] == expected_total_pkgs
                    paged_pkgs.extend(r["name"] for r in page["results"])
                    if page["has_more"]:
                        assert page["next_offset"] == offset + len(page["results"])
                        offset = page["next_offset"]
                    else:
                        assert page["next_offset"] is None
                        offset = None
                assert len(paged_pkgs) == expected_total_pkgs and len(set(paged_pkgs)) == expected_total_pkgs
                assert set(paged_pkgs) == set(rolling_pkgs.keys())

                sp_nav_all = await call_json_tool(session, "search_packages", {"query": "nav2", "distro": "rolling", "limit": 20, "offset": 0})
                sp_nav_p1 = await call_json_tool(session, "search_packages", {"query": "nav2", "distro": "rolling", "limit": 2, "offset": 0})
                sp_nav_p2 = await call_json_tool(session, "search_packages", {"query": "nav2", "distro": "rolling", "limit": 2, "offset": 2})
                combined_nav = [r["name"] for r in sp_nav_p1["results"]] + [r["name"] for r in sp_nav_p2["results"]]
                assert combined_nav == [r["name"] for r in sp_nav_all["results"][: len(combined_nav)]]
                sp_past = await call_json_tool(session, "search_packages", {"query": "", "distro": "rolling", "limit": 10, "offset": 500})
                assert sp_past["results"] == [] and sp_past["has_more"] is False and sp_past["next_offset"] is None

                # 9b. search_repos
                sr_all = await call_json_tool(session, "search_repos", {"query": "", "distro": "rolling", "limit": 100, "offset": 0})
                paged_repos: list[str] = []
                offset = 0
                while offset is not None:
                    page = await call_json_tool(
                        session, "search_repos", {"query": "", "distro": "rolling", "limit": 5, "offset": offset}
                    )
                    assert page["offset"] == offset and page["limit"] == 5
                    assert page["total_matches"] == sr_all["total_matches"]
                    paged_repos.extend(r["name"] for r in page["results"])
                    offset = page["next_offset"] if page["has_more"] else None
                assert paged_repos == [r["name"] for r in sr_all["results"]]

                # 9c. search_interfaces
                si_all = await call_json_tool(session, "search_interfaces", {"query": "", "distro": "rolling", "limit": 100, "offset": 0})
                paged_ifaces: list[tuple[str, str, str]] = []
                offset = 0
                while offset is not None:
                    page = await call_json_tool(
                        session, "search_interfaces", {"query": "", "distro": "rolling", "limit": 6, "offset": offset}
                    )
                    assert page["offset"] == offset and page["limit"] == 6
                    assert page["total_matches"] == si_all["total_matches"]
                    paged_ifaces.extend((r["package"], r["kind"], r["path"]) for r in page["results"])
                    offset = page["next_offset"] if page["has_more"] else None
                assert paged_ifaces == [(r["package"], r["kind"], r["path"]) for r in si_all["results"]]

                # 9d. search_plugins
                paged_plugins: list[tuple[str, str, str, str]] = []
                offset = 0
                while offset is not None:
                    page = await call_json_tool(
                        session, "search_plugins", {"query": "", "distro": "rolling", "limit": 2, "offset": offset}
                    )
                    assert page["total_matches"] == 4
                    paged_plugins.extend((r["package"], r["xml_path"], r["name"], r["type"]) for r in page["results"])
                    offset = page["next_offset"] if page["has_more"] else None
                assert len(paged_plugins) == 4 and len(set(paged_plugins)) == 4

                # 9e. search_system_dependencies
                paged_rosdep: list[str] = []
                offset = 0
                while offset is not None:
                    page = await call_json_tool(
                        session, "search_system_dependencies", {"query": "", "distro": "rolling", "limit": 3, "offset": offset}
                    )
                    assert page["total_matches"] == rolling_golden["rosdep_key_count"]
                    paged_rosdep.extend(r["key"] for r in page["results"])
                    offset = page["next_offset"] if page["has_more"] else None
                assert len(paged_rosdep) == rolling_golden["rosdep_key_count"] and set(paged_rosdep) == set(rolling_golden["rosdep"].keys())

                # 9f. get_package_dependencies forward & reverse pagination
                paged_rev: list[str] = []
                offset = 0
                while offset is not None:
                    page = await call_json_tool(
                        session,
                        "get_package_dependencies",
                        {"package": "std_msgs", "distro": "rolling", "direction": "reverse", "depth": 2, "limit": 4, "offset": offset},
                    )
                    assert page["reverse"]["total_dependants"] == len(exp_rev_d2)
                    paged_rev.extend(d["name"] for d in page["reverse"]["dependants"])
                    offset = page["reverse"]["next_offset"] if page["reverse"]["has_more"] else None
                assert len(paged_rev) == len(exp_rev_d2) and set(paged_rev) == set(exp_rev_d2.keys())

                paged_fwd: list[str] = []
                offset = 0
                while offset is not None:
                    page = await call_json_tool(
                        session,
                        "get_package_dependencies",
                        {"package": "desktop_full", "distro": "rolling", "direction": "forward", "depth": 2, "limit": 3, "offset": offset},
                    )
                    assert page["forward"]["total_ros"] == len(exp_d2)
                    paged_fwd.extend(d["name"] for d in page["forward"]["ros"])
                    offset = page["forward"]["next_offset"] if page["forward"]["has_more"] else None
                assert len(paged_fwd) == len(exp_d2) and set(paged_fwd) == set(exp_d2.keys())

                # 9g. get_system_dependency dependants pagination
                p_dep1 = await call_json_tool(
                    session,
                    "get_system_dependency",
                    {"key": "libopencv-dev", "distro": "rolling", "dependants_limit": 1, "dependants_offset": 0},
                )
                assert p_dep1["dependants"]["total_dependants"] == 1
                assert p_dep1["dependants"]["packages"] == ["image_proc"]

                # 9h. MCP Tool error semantics (is_error=True)
                for bad_tool, bad_args in (
                    ("get_package", {"package": "nonexistent_pkg_xyz"}),
                    ("get_package", {"package": "rclcpp", "distro": "nonexistent_distro"}),
                    ("get_repo", {"repo": "nonexistent_repo_xyz"}),
                    ("compare_package_distros", {"package": "nonexistent_pkg_xyz"}),
                    ("get_interface_details", {"package": "sensor_msgs", "path": "msg/NoSuch.msg"}),
                    ("get_interface_details", {"package": "no_such_pkg", "path": "msg/LaserScan.msg"}),
                    ("get_system_dependency", {"key": "nonexistent_sys_dep", "distro": "rolling"}),
                    ("get_system_dependency", {"key": "eigen", "distro": "iron"}),
                    ("get_system_dependency", {"key": "eigen", "distro": "rolling", "dependants_limit": 0}),
                    ("get_system_dependency", {"key": "eigen", "distro": "rolling", "dependants_limit": 501}),
                    ("get_system_dependency", {"key": "eigen", "distro": "rolling", "dependants_offset": -1}),
                    ("search_packages", {"limit": 0}),
                    ("search_packages", {"limit": 101}),
                    ("search_packages", {"offset": -1}),
                    ("search_repos", {"offset": -1}),
                    ("search_interfaces", {"query": "LaserScan", "offset": -1}),
                    ("search_plugins", {"limit": 0}),
                    ("search_plugins", {"offset": -1}),
                    ("search_system_dependencies", {"limit": 101}),
                    ("search_system_dependencies", {"offset": -1}),
                    ("get_package_dependencies", {"package": "rclcpp", "direction": "invalid"}),
                    ("get_package_dependencies", {"package": "rclcpp", "depth": 4}),
                    ("get_package_dependencies", {"package": "rclcpp", "limit": 0}),
                    ("get_package_dependencies", {"package": "rclcpp", "limit": 501}),
                    ("get_package_dependencies", {"package": "rclcpp", "offset": -1}),
                    ("search_interfaces", {"query": "LaserScan", "kind": "invalid"}),
                ):
                    err_res = await session.call_tool(bad_tool, bad_args)
                    assert err_res.is_error, f"Expected isError=True for {bad_tool}({bad_args}), got success"

                # 10. 7 MCP Resources
                res_distros = await session.read_resource("ros://distros")
                assert "rolling" in json.dumps(json.loads(res_distros.contents[0].text))

                res_pkg = await session.read_resource("ros://distro/rolling/package/nav2_planner")
                assert json.loads(res_pkg.contents[0].text)["name"] == "nav2_planner"

                res_readme = await session.read_resource("ros://distro/rolling/package/slam_toolbox/readme")
                assert "slam_toolbox" in res_readme.contents[0].text
                assert "Truncated content" not in res_readme.contents[0].text

                res_chg = await session.read_resource("ros://distro/rolling/package/slam_toolbox/changelog")
                assert "2.9.0" in res_chg.contents[0].text

                res_repo = await session.read_resource("ros://distro/rolling/repo/navigation2")
                assert json.loads(res_repo.contents[0].text)["name"] == "navigation2"

                res_iface_msg = await session.read_resource("ros://distro/rolling/package/sensor_msgs/interface/msg/LaserScan")
                assert "angle_increment" in res_iface_msg.contents[0].text

                res_iface_launch = await session.read_resource(
                    "ros://distro/rolling/package/nav2_bringup/interface/launch/navigation_launch"
                )
                assert json.loads(res_iface_launch.contents[0].text)["format"] == "python"

                res_sysdep = await session.read_resource("ros://distro/rolling/system_dep/eigen")
                assert json.loads(res_sysdep.contents[0].text)["key"] == "eigen"

                for missing_uri in (
                    "ros://distro/rolling/package/nonexistent_pkg_xyz",
                    "ros://distro/rolling/package/sensor_msgs/readme",
                    "ros://distro/rolling/package/nav_msgs/interface/srv/GetPlan",
                    "ros://distro/rolling/package/camera_calibration/interface/launch/cameracalibrator",
                    "ros://distro/rolling/system_dep/nonexistent_sys_dep",
                    "ros://distro/iron/system_dep/eigen",
                ):
                    try:
                        await session.read_resource(missing_uri)
                    except (MCPError, Exception):  # noqa: BLE001
                        pass
                    else:
                        raise AssertionError(f"Expected resource error for {missing_uri}")

                # 11. 3 MCP Prompts
                p1 = await session.get_prompt(
                    "find_existing_ros_packages",
                    {"task_description": "2D LiDAR SLAM", "distro": "rolling"},
                )
                assert p1.messages
                p1_text = " ".join(getattr(m.content, "text", str(m.content)) for m in p1.messages)
                assert "2D LiDAR SLAM" in p1_text and "rolling" in p1_text

                p2 = await session.get_prompt(
                    "assess_package_suitability",
                    {"package": "slam_toolbox", "distro": "rolling"},
                )
                assert p2.messages
                p2_text = " ".join(getattr(m.content, "text", str(m.content)) for m in p2.messages)
                assert "slam_toolbox" in p2_text and "rolling" in p2_text

                p3 = await session.get_prompt(
                    "compose_ros_application",
                    {"goal": "Autonomous warehouse navigation", "distro": "rolling"},
                )
                assert p3.messages
                p3_text = " ".join(getattr(m.content, "text", str(m.content)) for m in p3.messages)
                assert "Autonomous warehouse navigation" in p3_text and "rolling" in p3_text
    finally:
        stop_server_proc(proc, out_f, err_f)


async def suite_index_and_hot_reload(server_cmd: str, fixtures_dir: Path, schema_path: Path) -> None:
    mock = MockDistroHttpServer(fixtures_dir)
    mock.start()
    try:
        # 4A. --index-url with omitted --distros => active ROS 2 distros + jazzy .json.gz auto-derivation + live reload
        port = pick_free_port()
        cmd = build_server_cmd(
            server_cmd,
            transport="http",
            host="127.0.0.1",
            port=port,
            index_url=f"http://127.0.0.1:{mock.port}/index-v4.yaml",
            refresh_interval=1,
            schema_path=schema_path,
        )
        proc, out_f, err_f = start_server_proc(cmd)
        try:
            ready = await wait_for_readyz(port, proc, out_f, err_f)
            assert ready["distros"] == ["humble", "jazzy", "rolling"], (
                f"Expected active ROS2 distros ['humble','jazzy','rolling'], got {ready['distros']}"
            )
            gen1 = ready["snapshot_generation"]
            assert gen1 == 1

            # Wait >1.5s to ensure background poll triggers conditional ETag/If-Modified-Since check (304)
            await asyncio.sleep(1.8)
            with mock.lock:
                cond_reqs = [
                    r for r in mock.requests if r["if_none_match"] or r["if_modified_since"]
                ]
            assert cond_reqs, "Expected conditional HTTP poll (If-None-Match or If-Modified-Since) during refresh!"

            # Mutate rolling cache on mock server with a new canonical package + interface def + plugin -> hot reload!
            rolling_data = json.loads((fixtures_dir / "rolling-extended-cache.json").read_text(encoding="utf-8"))
            rolling_data["generated_at"] = "2026-12-01T01:00:00Z"
            rolling_data["repositories"]["hot_reload_test_pkg"] = {
                "distribution": {
                    "source": {"type": "git", "url": "https://github.com/ros2/hot_reload_test_pkg.git", "version": "main"},
                    "status": "maintained",
                },
                "metadata": {
                    "ref": "7777777777777777777777777777777777777777",
                    "stars": 42,
                    "description": "Hot reloaded package",
                    "tags": ["reload"],
                },
                "packages": {
                    "hot_reload_test_pkg": {
                        "source": {
                            "package_path": "",
                            "package.xml": (
                                '<?xml version="1.0"?><package format="2"><name>hot_reload_test_pkg</name>'
                                "<version>0.1.0</version><description>Added dynamically via hot reload</description>"
                                '<maintainer email="test@ros.org">Test</maintainer><license>Apache-2.0</license>'
                                "<buildtool_depend>ament_cmake</buildtool_depend><export><build_type>ament_cmake</build_type></export></package>"
                            ),
                            "launch_files": [],
                            "msg_files": ["msg/ReloadStatus.msg"],
                            "srv_files": [],
                            "action_files": [],
                            "msg_definitions": {"msg/ReloadStatus.msg": "bool ready\nuint32 reload_seq"},
                            "plugin_definitions": {
                                "hot_reload_plugin.xml": (
                                    '<?xml version="1.0" ?><library path="hot_reload_test_pkg">'
                                    '<class name="hot_reload::Plugin" type="hot_reload::Plugin" '
                                    'base_class_type="nav2_core::GlobalPlanner">'
                                    "<description>Hot reloaded plugin</description></class></library>"
                                )
                            },
                        }
                    }
                },
            }
            mutated_bytes = json.dumps(
                rolling_data, separators=(",", ":"), sort_keys=True, ensure_ascii=False
            ).encode("utf-8")
            mock.update_file(
                "rolling-extended-cache.json.gz",
                compress_gzip(mutated_bytes),
                etag="v2-mutated",
                last_modified="Tue, 01 Dec 2026 01:00:00 GMT",
            )

            deadline = time.monotonic() + 6.0
            reloaded = None
            while time.monotonic() < deadline:
                _, data = await _http_get_json(f"http://127.0.0.1:{port}/readyz", timeout=2.0)
                if data["snapshot_generation"] > gen1:
                    reloaded = data
                    break
                await asyncio.sleep(0.2)
            assert reloaded is not None, "Server did not hot-reload within 6s after mock cache update"
            assert reloaded["last_refresh_status"] == "ok"
            assert reloaded["last_refresh_error"] is None
            gen2 = reloaded["snapshot_generation"]

            async with streamable_http_client(f"http://127.0.0.1:{port}/mcp") as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    hot_pkg = await call_json_tool(
                        session, "get_package", {"package": "hot_reload_test_pkg", "distro": "rolling"}
                    )
                    assert hot_pkg["name"] == "hot_reload_test_pkg"
                    hot_iface = await call_json_tool(
                        session,
                        "get_interface_details",
                        {"package": "hot_reload_test_pkg", "path": "msg/ReloadStatus.msg", "distro": "rolling"},
                    )
                    assert "reload_seq" in (hot_iface.get("definition") or "")
                    hot_plug = await call_json_tool(
                        session,
                        "search_plugins",
                        {"query": "", "package": "hot_reload_test_pkg", "distro": "rolling"},
                    )
                    assert len(hot_plug["results"]) == 1

            # Corrupt rolling cache -> must reject invalid reload, keep serving gen2, and report error on /readyz
            corrupt_bytes = (fixtures_dir / "invalid" / "missing_config.json").read_bytes()
            mock.update_file(
                "rolling-extended-cache.json.gz",
                compress_gzip(corrupt_bytes),
                etag="v3-corrupt",
                last_modified="Tue, 01 Dec 2026 02:00:00 GMT",
            )

            deadline_err = time.monotonic() + 6.0
            err_ready = None
            while time.monotonic() < deadline_err:
                r_status, data = await _http_get_json(f"http://127.0.0.1:{port}/readyz", timeout=2.0)
                assert r_status == 200, f"/readyz must stay HTTP 200 on bad reload, got {r_status}"
                if data["last_refresh_status"] == "error":
                    err_ready = data
                    break
                await asyncio.sleep(0.2)
            assert err_ready is not None, "Expected last_refresh_status=='error' after corrupt cache reload"
            assert err_ready["last_refresh_error"], "Expected non-empty last_refresh_error"
            assert err_ready["snapshot_generation"] == gen2

            async with streamable_http_client(f"http://127.0.0.1:{port}/mcp") as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    still_good = await call_json_tool(
                        session, "get_package", {"package": "hot_reload_test_pkg", "distro": "rolling"}
                    )
                    assert still_good["name"] == "hot_reload_test_pkg"
        finally:
            stop_server_proc(proc, out_f, err_f)

        # Restore valid rolling cache on mock server before starting fresh 4B server
        mock.update_file(
            "rolling-extended-cache.json.gz",
            (fixtures_dir / "rolling-extended-cache.json.gz").read_bytes(),
            etag="v1-restored",
            last_modified="Tue, 01 Dec 2026 00:00:00 GMT",
        )

        # 4B. --index-url with --distros all => includes iron + noetic (ROS 1 docs_uri)
        port_all = pick_free_port()
        cmd_all = build_server_cmd(
            server_cmd,
            transport="http",
            host="127.0.0.1",
            port=port_all,
            index_url=f"http://127.0.0.1:{mock.port}/index-v4.yaml",
            distros="all",
            refresh_interval=0,
            schema_path=schema_path,
        )
        proc_all, out_all, err_all = start_server_proc(cmd_all)
        try:
            ready_all = await wait_for_readyz(port_all, proc_all, out_all, err_all)
            assert ready_all["distros"] == ["humble", "iron", "jazzy", "noetic", "rolling"]
            async with streamable_http_client(f"http://127.0.0.1:{port_all}/mcp") as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    noetic_pkg = await call_json_tool(
                        session, "get_package", {"package": "roscpp_noetic_pkg", "distro": "noetic"}
                    )
                    assert (
                        noetic_pkg["links"]["docs_uri"]
                        == "https://docs.ros.org/en/noetic/api/roscpp_noetic_pkg/html/"
                    )
        finally:
            stop_server_proc(proc_all, out_all, err_all)
    finally:
        mock.stop()


async def suite_stdio_transport(server_cmd: str, fixtures_dir: Path, schema_path: Path) -> None:
    cmd = build_server_cmd(
        server_cmd,
        transport="stdio",
        cache_dir=fixtures_dir,
        refresh_interval=0,
        schema_path=schema_path,
    )
    params = StdioServerParameters(command=cmd[0], args=cmd[1:])
    with tempfile.NamedTemporaryFile(mode="w+", encoding="utf-8") as errlog:
        async with stdio_client(params, errlog=errlog) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                tools_res = await session.list_tools()
                assert REQUIRED_TOOLS.issubset({t.name for t in tools_res.tools})
                distros = await call_json_tool(session, "list_distros")
                assert distros["default_distro"] == "rolling"
                pkg = await call_json_tool(session, "get_package", {"package": "slam_toolbox"})
                assert pkg["name"] == "slam_toolbox"
                iface = await call_json_tool(
                    session,
                    "get_interface_details",
                    {"package": "sensor_msgs", "path": "msg/LaserScan.msg"},
                )
                assert "angle_increment" in (iface.get("definition") or "")
                plugs = await call_json_tool(session, "search_plugins", {"query": "GlobalPlanner"})
                assert plugs["results"]
                sdeps = await call_json_tool(session, "search_system_dependencies", {"query": "eigen"})
                assert sdeps["results"] and sdeps["results"][0]["key"] == "eigen"
                res_distros = await session.read_resource("ros://distros")
                assert "humble" in res_distros.contents[0].text
                prompt = await session.get_prompt(
                    "compose_ros_application",
                    {"goal": "navigation", "distro": "rolling"},
                )
                assert prompt.messages


async def run_all(args: argparse.Namespace) -> dict[str, Any]:
    selected = {x.strip() for x in args.only.split(",") if x.strip()} if args.only else {
        "validate",
        "prebuild",
        "http",
        "reload",
        "stdio",
    }
    results: list[dict[str, Any]] = []

    suites = [
        ("validate", lambda: asyncio.to_thread(suite_validate_only, args.server_cmd, args.fixtures_dir, args.schema_path)),
        ("prebuild", lambda: suite_prebuild(args.server_cmd, args.fixtures_dir, args.schema_path)),
        ("http", lambda: suite_http_conformance(args.server_cmd, args.fixtures_dir, args.schema_path)),
        ("reload", lambda: suite_index_and_hot_reload(args.server_cmd, args.fixtures_dir, args.schema_path)),
        ("stdio", lambda: suite_stdio_transport(args.server_cmd, args.fixtures_dir, args.schema_path)),
    ]

    for name, fn in suites:
        if name not in selected:
            continue
        t0 = time.perf_counter()
        try:
            await fn()
            elapsed = time.perf_counter() - t0
            print(f"[PASS] {name} ({elapsed:.2f}s)")
            results.append({"suite": name, "passed": True, "elapsed_s": round(elapsed, 3)})
        except Exception as exc:  # noqa: BLE001
            elapsed = time.perf_counter() - t0
            print(f"[FAIL] {name} ({elapsed:.2f}s): {exc}", file=sys.stderr)
            results.append({"suite": name, "passed": False, "elapsed_s": round(elapsed, 3), "error": str(exc)})

    passed = all(r["passed"] for r in results)
    return {"passed": passed, "suites": results}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run black-box conformance tests against a ROS Distro Format 3 MCP server implementation."
    )
    parser.add_argument(
        "--server-cmd",
        required=True,
        help="Server binary/command (optionally with placeholders like {transport}, {port}, {cache_dir}).",
    )
    parser.add_argument(
        "--fixtures-dir",
        type=Path,
        default=DEFAULT_FIXTURES_DIR,
        help=f"Path to offline fixtures directory (default: {DEFAULT_FIXTURES_DIR}).",
    )
    parser.add_argument(
        "--schema-path",
        type=Path,
        default=DEFAULT_SCHEMA_PATH,
        help=f"Path to rosdistro_cache_3.schema.json (default: {DEFAULT_SCHEMA_PATH}).",
    )
    parser.add_argument(
        "--only",
        default="",
        help="Optional comma-separated subset of suites: validate,prebuild,http,reload,stdio.",
    )
    parser.add_argument(
        "--json-report",
        type=Path,
        default=None,
        help="Optional path to write JSON conformance report.",
    )
    args = parser.parse_args()

    summary = asyncio.run(run_all(args))
    if args.json_report is not None:
        args.json_report.parent.mkdir(parents=True, exist_ok=True)
        args.json_report.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
