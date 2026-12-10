"""CLI entrypoint for `rosdistro-mcp` matching shared/mcp_contract.md §1."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
from pathlib import Path
import sys
from typing import TYPE_CHECKING, Sequence

from rosdistro_mcp.config import ServerConfig, configure_stderr_logging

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
        help="Local directory containing <distro>-extended-cache.json(.gz) files.",
    )
    parser.add_argument(
        "--index-url",
        default=None,
        help="HTTP(S), file://, or local path to rosdistro index-v4.yaml (or v2/v3).",
    )
    parser.add_argument(
        "--distros",
        default=None,
        help="Comma-separated distro names (e.g. humble,jazzy,rolling) or 'all'.",
    )
    parser.add_argument(
        "--refresh-interval",
        type=int,
        default=900,
        help="Background refresh polling interval in seconds; 0 disables refresh (default: 900).",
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
        help="Path to prebuilt SQLite index (file or directory). Load on startup, or output path with --prebuild.",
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


def parse_args(argv: Sequence[str] | None = None) -> ServerConfig:
    parser = build_parser()
    ns = parser.parse_args(argv)
    if ns.refresh_interval < 0:
        parser.error("--refresh-interval must be >= 0")
    if ns.port <= 0 or ns.port > 65535:
        parser.error("--port must be between 1 and 65535")
    return ServerConfig(
        transport=ns.transport,
        host=ns.host,
        port=ns.port,
        cache_dir=ns.cache_dir,
        index_url=ns.index_url,
        distros=ns.distros,
        refresh_interval=ns.refresh_interval,
        schema_path=ns.schema_path,
        prebuilt_path=ns.prebuilt_path,
        prebuild=ns.prebuild,
        validate_only=ns.validate_only,
        validate_files=tuple(ns.cache_files or ()),
    )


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

    target = config.prebuilt_path or Path("./prebuilt")
    try:
        validator = SchemaValidator(config.schema_path)
        loader = CacheSourceLoader(config, validator)
        res = loader.load_all(force=True)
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
