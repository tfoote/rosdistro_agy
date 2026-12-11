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

"""CLI entrypoint for `rosdistro-mcp` matching shared/mcp_contract.md §1."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
from pathlib import Path
import sys
from typing import TYPE_CHECKING, Mapping, Sequence

from rosdistro_mcp.config import (
    PREBUILT_FORMAT_VERSION,
    ServerConfig,
    configure_stderr_logging,
    resolve_layered_config,
)

if TYPE_CHECKING:
    from rosdistro_mcp.state import AppState

logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rosdistro-mcp",
        description="ROS Distro V3 Extended Cache MCP Server.",
    )
    parser.add_argument(
        "--transport",
        choices=("http", "stdio"),
        default="http",
        help="Transport mode: stateless Streamable HTTP + ops routes, or stdio JSON-RPC (default: http).",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("ROSDISTRO_MCP_HOST", "127.0.0.1"),
        help="Bind address for --transport http (default: 127.0.0.1, or ROSDISTRO_MCP_HOST).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("ROSDISTRO_MCP_PORT", "8000")),
        help="Bind port for --transport http (default: 8000, or ROSDISTRO_MCP_PORT).",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="Local directory containing <distro>-extended-cache.json(.gz) files (env: ROSDISTRO_MCP_CACHE_DIR).",
    )
    parser.add_argument(
        "--index-url",
        default=None,
        help="HTTP(S), file://, or local path to rosdistro index-v4.yaml (or v2/v3; env: ROSDISTRO_INDEX_URL).",
    )
    parser.add_argument(
        "--distros",
        default=None,
        help="Comma-separated distro names (e.g. humble,jazzy,rolling) or 'all' (env: ROSDISTRO_MCP_DISTROS).",
    )
    parser.add_argument(
        "--refresh-interval",
        type=int,
        default=None,
        help="Background refresh polling interval in seconds; 0 disables refresh (default: 900; env: ROSDISTRO_MCP_REFRESH_INTERVAL).",
    )
    parser.add_argument(
        "--schema-path",
        type=Path,
        default=None,
        help="Override path to Draft 2020-12 rosdistro_cache_3.schema.json.",
    )
    parser.add_argument(
        "--prebuilt-path",
        type=Path,
        default=None,
        help="Path to prebuilt SQLite index (file or directory). Load on startup, or output path with --prebuild (env: ROSDISTRO_MCP_PREBUILT_PATH).",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Persistent data directory for auto-prebuilt indexes and optional config.json (env: ROSDISTRO_MCP_DATA_DIR).",
    )
    parser.add_argument(
        "--config-file",
        type=Path,
        default=None,
        help="Path to JSON configuration file for custom rosdistro forks/profiles (env: ROSDISTRO_MCP_CONFIG).",
    )
    parser.add_argument(
        "--profile",
        default=None,
        help="Named profile inside config.json to activate (env: ROSDISTRO_MCP_PROFILE).",
    )
    parser.add_argument(
        "--prebuild",
        action="store_true",
        help="Ingest, strictly validate, compile prebuilt SQLite index to --prebuilt-path (default ./prebuilt), and exit.",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Strictly validate resolved cache files against schema and exit without starting server.",
    )
    parser.add_argument(
        "cache_files",
        nargs="*",
        type=Path,
        help="Optional positional cache files (used with --validate-only).",
    )
    return parser


def parse_args(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> ServerConfig:
    parser = build_parser()
    ns = parser.parse_args(argv)
    if ns.refresh_interval is not None and ns.refresh_interval < 0:
        parser.error("--refresh-interval must be >= 0")
    if ns.port <= 0 or ns.port > 65535:
        parser.error("--port must be between 1 and 65535")
    try:
        return resolve_layered_config(
            transport=ns.transport,
            host=ns.host,
            port=ns.port,
            cache_dir=ns.cache_dir,
            index_url=ns.index_url,
            distros=ns.distros,
            refresh_interval=ns.refresh_interval,
            schema_path=ns.schema_path,
            prebuilt_path=ns.prebuilt_path,
            data_dir=ns.data_dir,
            config_file=ns.config_file,
            profile=ns.profile,
            prebuild=ns.prebuild,
            validate_only=ns.validate_only,
            validate_files=tuple(ns.cache_files or ()),
            env=os.environ if env is None else env,
        )
    except Exception as exc:
        parser.error(str(exc))


def _run_validate_only(config: ServerConfig) -> int:
    from rosdistro_mcp.loader import CacheSourceLoader
    from rosdistro_mcp.validation import CacheValidationError, SchemaValidator

    try:
        validator = SchemaValidator(config.schema_path)
        loader = CacheSourceLoader(config, validator)
        validated = loader.validate_only()
        for item in validated:
            print(f"[OK] {item}", file=sys.stderr)
        return 0
    except (CacheValidationError, Exception) as exc:
        print(f"[ERROR] Validation failed: {exc}", file=sys.stderr)
        return 1


def _run_prebuild(config: ServerConfig) -> int:
    from rosdistro_mcp.loader import CacheSourceLoader
    from rosdistro_mcp.storage import compile_sqlite_index
    from rosdistro_mcp.validation import CacheValidationError, SchemaValidator
    try:
        validator = SchemaValidator(config.schema_path)
        loader = CacheSourceLoader(config, validator)
        res = loader.load_all(force=True)
        if config.prebuilt_path is None and config.data_dir is not None:
            fp = config.source_fingerprint(validator.schema_sha256)
            out_dir = config.data_dir / "prebuilt" / fp
            out_dir.mkdir(parents=True, exist_ok=True)
            target = out_dir / "index.db"
            out_path = compile_sqlite_index(res.distros, target, built_at=res.loaded_at)
            manifest = {
                "format_version": PREBUILT_FORMAT_VERSION,
                "schema_sha256": validator.schema_sha256,
                "loaded_at": res.loaded_at,
                "distros": [d.name for d in res.distros],
            }
            (out_dir / "manifest.json").write_text(
                json.dumps(manifest, indent=2), encoding="utf-8"
            )
        else:
            target = config.prebuilt_path or Path("./prebuilt")
            out_path = compile_sqlite_index(res.distros, target, built_at=res.loaded_at)
        print(
            f"[OK] Prebuilt SQLite index at {out_path} ({len(res.distros)} distros: {[d.name for d in res.distros]})",
            file=sys.stderr,
        )
        return 0
    except (CacheValidationError, Exception) as exc:
        print(f"[ERROR] Prebuild failed: {exc}", file=sys.stderr)
        return 1


async def _run_stdio(state: AppState) -> None:
    from rosdistro_mcp.server import create_mcp_server

    mcp = create_mcp_server(state)
    await state.start_background_refresh()
    try:
        await mcp.run_stdio_async()
    finally:
        await state.stop_background_refresh()
        state.close()


def _run_http(state: AppState) -> None:
    import uvicorn

    from rosdistro_mcp.server import create_starlette_app

    app = create_starlette_app(state)
    uv_config = uvicorn.Config(
        app,
        host=state.config.host,
        port=state.config.port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(uv_config)
    server.run()


def main(argv: Sequence[str] | None = None) -> int:
    config = parse_args(argv)
    configure_stderr_logging(logging.WARNING if config.transport == "stdio" else logging.INFO)

    if config.validate_only:
        return _run_validate_only(config)

    if config.prebuild:
        return _run_prebuild(config)

    from rosdistro_mcp.state import AppState
    from rosdistro_mcp.validation import CacheValidationError

    state = AppState(config)
    try:
        state.load_initial()
    except (CacheValidationError, Exception) as exc:
        print(f"[ERROR] Startup failed: {exc}", file=sys.stderr)
        state.close()
        return 1

    try:
        if config.transport == "stdio":
            asyncio.run(_run_stdio(state))
        else:
            _run_http(state)
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        state.close()


if __name__ == "__main__":
    raise SystemExit(main())
