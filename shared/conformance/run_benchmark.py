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

"""Black-box performance & search-relevance benchmark for ROS Distro V3 MCP servers.

Measures cold startup, --prebuild speed & artifact size, prebuilt startup,
steady-state VmRSS memory (/proc/<pid>/status), p50/p95 MCP tool latencies,
and top-5 search results across 8 canonical ROS queries on a 3,000-package dataset.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any

from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

CONFORMANCE_DIR = Path(__file__).resolve().parent
if str(CONFORMANCE_DIR) not in sys.path:
    sys.path.insert(0, str(CONFORMANCE_DIR))

from run_conformance import (  # noqa: E402
    DEFAULT_FIXTURES_DIR,
    DEFAULT_SCHEMA_PATH,
    build_server_cmd,
    call_json_tool,
    pick_free_port,
    start_server_proc,
    stop_server_proc,
    wait_for_readyz,
)

SCALED_GENERATOR = DEFAULT_FIXTURES_DIR / "generate_scaled_fixtures.py"

CANONICAL_QUERIES = [
    "lidar slam",
    "apriltag fiducial",
    "nav2 planner",
    "differential drive controller",
    "pointcloud laser scan",
    "camera calibration",
    "behavior tree navigation",
    "tf2 transforms",
]

SAMPLE_PACKAGES = [
    "slam_toolbox",
    "nav2_planner",
    "sensor_msgs",
    "rclcpp",
    "apriltag_ros",
]

SAMPLE_INTERFACES = [
    ("NavigateToPose", "action"),
    ("LaserScan", "msg"),
    ("ClearEntireCostmap", "srv"),
    ("navigation_launch", "launch"),
]

SAMPLE_PLUGIN_QUERIES = [
    ("GlobalPlanner", None),
    ("", "controller_interface"),
    ("Dijkstra", None),
    ("Controller", "nav2_core"),
]

SAMPLE_SYSDEP_QUERIES = [
    "eigen",
    "opencv",
    "numpy",
    "robotics-sys-dep",
]


def read_proc_rss_mib(pid: int) -> float | None:
    status_path = Path(f"/proc/{pid}/status")
    if not status_path.exists():
        return None
    for line in status_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.startswith("VmRSS:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return round(int(parts[1]) / 1024.0, 2)
    return None


def path_size_bytes(target: Path) -> int:
    if target.is_file():
        return target.stat().st_size
    if target.is_dir():
        return sum(p.stat().st_size for p in target.rglob("*") if p.is_file())
    return 0


def summarize_latencies(samples_ms: list[float]) -> dict[str, float]:
    ordered = sorted(samples_ms)
    n = len(ordered)

    def pct(p: float) -> float:
        idx = min(n - 1, max(0, math.ceil(p * n) - 1))
        return round(ordered[idx], 3)

    return {
        "count": float(n),
        "min_ms": round(ordered[0], 3),
        "p50_ms": pct(0.50),
        "p95_ms": pct(0.95),
        "max_ms": round(ordered[-1], 3),
        "mean_ms": round(sum(ordered) / n, 3),
    }


async def benchmark_session(port: int, iterations: int) -> tuple[dict[str, dict[str, float]], dict[str, list[dict[str, Any]]]]:
    async with streamable_http_client(f"http://127.0.0.1:{port}/mcp") as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            # Warmup
            for q in CANONICAL_QUERIES[:4]:
                await call_json_tool(session, "search_packages", {"query": q, "limit": 5})

            # Top-5 canonical search quality snapshot
            top5_results: dict[str, list[dict[str, Any]]] = {}
            for q in CANONICAL_QUERIES:
                res = await call_json_tool(session, "search_packages", {"query": q, "distro": "rolling", "limit": 5})
                top5_results[q] = [
                    {
                        "name": r["name"],
                        "score": r.get("score"),
                        "released": r.get("released"),
                        "stars": r.get("stars"),
                        "dependants_count": r.get("dependants_count"),
                        "deprecated": r.get("deprecated"),
                    }
                    for r in res.get("results", [])[:5]
                ]

            # Timed workloads
            latencies: dict[str, list[float]] = {
                "search_packages": [],
                "get_package": [],
                "get_package_dependencies": [],
                "search_interfaces": [],
                "search_plugins": [],
                "search_system_dependencies": [],
            }

            for i in range(iterations):
                q = CANONICAL_QUERIES[i % len(CANONICAL_QUERIES)]
                t0 = time.perf_counter()
                await call_json_tool(session, "search_packages", {"query": q, "distro": "rolling", "limit": 10})
                latencies["search_packages"].append((time.perf_counter() - t0) * 1000.0)

            for i in range(iterations):
                pkg = SAMPLE_PACKAGES[i % len(SAMPLE_PACKAGES)]
                t0 = time.perf_counter()
                await call_json_tool(session, "get_package", {"package": pkg, "distro": "rolling"})
                latencies["get_package"].append((time.perf_counter() - t0) * 1000.0)

            dep_cases = [
                {"package": "desktop_full", "distro": "rolling", "direction": "forward", "depth": 2},
                {"package": "nav2_bt_navigator", "distro": "rolling", "direction": "both", "depth": 1},
                {"package": "std_msgs", "distro": "rolling", "direction": "reverse", "depth": 2},
            ]
            for i in range(iterations):
                t0 = time.perf_counter()
                await call_json_tool(session, "get_package_dependencies", dep_cases[i % len(dep_cases)])
                latencies["get_package_dependencies"].append((time.perf_counter() - t0) * 1000.0)

            for i in range(iterations):
                iq, ikind = SAMPLE_INTERFACES[i % len(SAMPLE_INTERFACES)]
                t0 = time.perf_counter()
                await call_json_tool(
                    session,
                    "search_interfaces",
                    {"query": iq, "distro": "rolling", "kind": ikind, "limit": 20},
                )
                latencies["search_interfaces"].append((time.perf_counter() - t0) * 1000.0)

            for i in range(iterations):
                pq, pbase = SAMPLE_PLUGIN_QUERIES[i % len(SAMPLE_PLUGIN_QUERIES)]
                t0 = time.perf_counter()
                await call_json_tool(
                    session,
                    "search_plugins",
                    {"query": pq, "base_class_type": pbase, "distro": "rolling", "limit": 20},
                )
                latencies["search_plugins"].append((time.perf_counter() - t0) * 1000.0)

            for i in range(iterations):
                sq = SAMPLE_SYSDEP_QUERIES[i % len(SAMPLE_SYSDEP_QUERIES)]
                t0 = time.perf_counter()
                await call_json_tool(
                    session,
                    "search_system_dependencies",
                    {"query": sq, "distro": "rolling", "limit": 20},
                )
                latencies["search_system_dependencies"].append((time.perf_counter() - t0) * 1000.0)

            summary = {k: summarize_latencies(v) for k, v in latencies.items()}
            return summary, top5_results


async def measure_startup_and_run(
    server_cmd: str,
    *,
    cache_dir: Path | None,
    prebuilt_path: Path | None,
    schema_path: Path,
    iterations: int | None = None,
) -> dict[str, Any]:
    port = pick_free_port()
    cmd = build_server_cmd(
        server_cmd,
        transport="http",
        host="127.0.0.1",
        port=port,
        cache_dir=cache_dir,
        prebuilt_path=prebuilt_path,
        refresh_interval=0,
        schema_path=schema_path,
    )
    t0 = time.perf_counter()
    proc, out_f, err_f = start_server_proc(cmd)
    try:
        ready = await wait_for_readyz(port, proc, out_f, err_f, timeout=60.0)
        startup_s = round(time.perf_counter() - t0, 4)
        rss_before_queries = read_proc_rss_mib(proc.pid)

        latencies = None
        top5 = None
        rss_steady = rss_before_queries
        if iterations is not None:
            latencies, top5 = await benchmark_session(port, iterations)
            rss_steady = read_proc_rss_mib(proc.pid) or rss_before_queries

        return {
            "startup_to_readyz_s": startup_s,
            "distros": ready.get("distros", []),
            "rss_ready_mib": rss_before_queries,
            "rss_steady_mib": rss_steady,
            "latencies": latencies,
            "canonical_top5": top5,
        }
    finally:
        stop_server_proc(proc, out_f, err_f)


async def run_benchmark(args: argparse.Namespace) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="rosdistro_bench_") as tmp_str:
        tmp = Path(tmp_str)
        if args.scaled_dir is not None:
            scaled_dir = args.scaled_dir
        else:
            scaled_dir = tmp / "scaled_fixtures"
            gen_cmd = [
                sys.executable,
                str(SCALED_GENERATOR),
                "--output-dir",
                str(scaled_dir),
                "--packages-per-distro",
                str(args.packages_per_distro),
            ]
            gen_res = subprocess.run(gen_cmd, capture_output=True, text=True, timeout=60)
            if gen_res.returncode != 0:
                raise RuntimeError(f"Failed to generate scaled fixtures:\n{gen_res.stderr}\n{gen_res.stdout}")

        # 1. Cold parse + validate + startup + query benchmark
        cold_metrics = await measure_startup_and_run(
            args.server_cmd,
            cache_dir=scaled_dir,
            prebuilt_path=None,
            schema_path=args.schema_path,
            iterations=args.iterations,
        )

        # 2. --prebuild time and disk footprint
        prebuilt_target = tmp / "prebuilt_artifact"
        prebuild_cmd = build_server_cmd(
            args.server_cmd,
            prebuild=True,
            cache_dir=scaled_dir,
            prebuilt_path=prebuilt_target,
            schema_path=args.schema_path,
        )
        t_pb0 = time.perf_counter()
        pb_res = subprocess.run(prebuild_cmd, capture_output=True, text=True, timeout=120)
        prebuild_s = round(time.perf_counter() - t_pb0, 4)
        if pb_res.returncode != 0:
            raise RuntimeError(f"--prebuild failed:\n{pb_res.stderr}\n{pb_res.stdout}")
        prebuilt_bytes = path_size_bytes(prebuilt_target)

        # 3. Prebuilt startup time & RSS
        prebuilt_metrics = await measure_startup_and_run(
            args.server_cmd,
            cache_dir=None,
            prebuilt_path=prebuilt_target,
            schema_path=args.schema_path,
            iterations=args.iterations,
        )

        report: dict[str, Any] = {
            "server_cmd": args.server_cmd,
            "packages_per_distro": args.packages_per_distro,
            "distros": cold_metrics["distros"],
            "cold_startup_s": cold_metrics["startup_to_readyz_s"],
            "cold_rss_steady_mib": cold_metrics["rss_steady_mib"],
            "prebuild_s": prebuild_s,
            "prebuilt_size_bytes": prebuilt_bytes,
            "prebuilt_size_mib": round(prebuilt_bytes / (1024.0 * 1024.0), 3),
            "prebuilt_startup_s": prebuilt_metrics["startup_to_readyz_s"],
            "prebuilt_rss_steady_mib": prebuilt_metrics["rss_steady_mib"],
            "latencies_cold_server": cold_metrics["latencies"],
            "latencies_prebuilt_server": prebuilt_metrics["latencies"],
            "canonical_top5": cold_metrics["canonical_top5"],
        }
        return report


def print_summary(report: dict[str, Any]) -> None:
    print(f"=== Benchmark Summary: {report['server_cmd']} ===")
    print(f"Distros: {', '.join(report['distros'])} ({report['packages_per_distro']} pkgs/distro)")
    print(f"Cold startup (/readyz):     {report['cold_startup_s']:.3f}s | RSS: {report['cold_rss_steady_mib']} MiB")
    print(f"Prebuild time & size:       {report['prebuild_s']:.3f}s | {report['prebuilt_size_mib']} MiB ({report['prebuilt_size_bytes']} B)")
    print(f"Prebuilt startup (/readyz): {report['prebuilt_startup_s']:.3f}s | RSS: {report['prebuilt_rss_steady_mib']} MiB")
    print("\nQuery Latency (prebuilt server, ms):")
    for tool_name, stats in report["latencies_prebuilt_server"].items():
        print(
            f"  {tool_name:28s} p50={stats['p50_ms']:7.2f}  p95={stats['p95_ms']:7.2f}  mean={stats['mean_ms']:7.2f}"
        )
    print("\nTop-5 Canonical Search Results:")
    for q, hits in report["canonical_top5"].items():
        names = ", ".join(h["name"] for h in hits)
        print(f"  {q:30s} -> [{names}]")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Benchmark startup, memory, prebuild size, query latency, and search relevance."
    )
    parser.add_argument(
        "--server-cmd",
        required=True,
        help="Server binary/command (supports placeholders or standard contract CLI flags).",
    )
    parser.add_argument(
        "--fixtures-dir",
        type=Path,
        default=DEFAULT_FIXTURES_DIR,
        help=f"Optional small fixtures directory reference (default: {DEFAULT_FIXTURES_DIR}).",
    )
    parser.add_argument(
        "--scaled-dir",
        type=Path,
        default=None,
        help="Optional pre-generated scaled fixtures dir (auto-generated in temp dir if omitted).",
    )
    parser.add_argument(
        "--packages-per-distro",
        type=int,
        default=1000,
        help="Packages per distro when auto-generating scaled dataset (default: 1000).",
    )
    parser.add_argument(
        "--schema-path",
        type=Path,
        default=DEFAULT_SCHEMA_PATH,
        help=f"Path to rosdistro_cache_3.schema.json (default: {DEFAULT_SCHEMA_PATH}).",
    )
    parser.add_argument(
        "--iterations",
        type=int,
        default=50,
        help="Number of timed calls per query benchmark (default: 50).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path to write full JSON benchmark report.",
    )
    args = parser.parse_args()

    report = asyncio.run(run_benchmark(args))
    print_summary(report)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"\nSaved JSON report to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
