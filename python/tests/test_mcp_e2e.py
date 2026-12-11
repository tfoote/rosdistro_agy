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

"""End-to-end MCP surface tests (13 tools, 7 resources, 3 prompts, /healthz, /readyz, error semantics)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mcp.server.mcpserver.exceptions import ResourceNotFoundError, ToolError
import pytest

from rosdistro_mcp.config import ServerConfig
from rosdistro_mcp.server import create_mcp_server, create_starlette_app
from rosdistro_mcp.state import AppState


@pytest.fixture()
def app_state(fixtures_dir: Path) -> AppState:
    state = AppState(ServerConfig(cache_dir=fixtures_dir, refresh_interval=0))
    state.load_initial()
    yield state
    state.close()


async def test_mcp_surface_13_tools_7_resources_3_prompts(app_state: AppState) -> None:
    mcp = create_mcp_server(app_state)

    tools = await mcp.list_tools()
    assert {t.name for t in tools} == {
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

    resources = await mcp.list_resources()
    assert {str(r.uri) for r in resources} == {"ros://distros"}

    templates = await mcp.list_resource_templates()
    assert {t.uri_template for t in templates} == {
        "ros://distro/{distro}/package/{pkg}",
        "ros://distro/{distro}/package/{pkg}/readme",
        "ros://distro/{distro}/package/{pkg}/changelog",
        "ros://distro/{distro}/repo/{repo}",
        "ros://distro/{distro}/package/{pkg}/interface/{kind}/{name}",
        "ros://distro/{distro}/system_dep/{key}",
    }

    prompts = await mcp.list_prompts()
    assert {p.name for p in prompts} == {
        "find_existing_ros_packages",
        "assess_package_suitability",
        "compose_ros_application",
    }

    # Verify tool execution and JSON text output
    res = await mcp.call_tool("get_package", {"package": "nav2_planner"})
    assert not res.is_error
    payload = json.loads(res.content[0].text)
    assert payload["name"] == "nav2_planner"
    assert payload["distro"] == "rolling"
    assert len(payload["plugin_classes"]) == 1

    # New tools
    iface_det = json.loads(
        (await mcp.call_tool("get_interface_details", {"package": "sensor_msgs", "path": "msg/LaserScan.msg"})).content[0].text
    )
    assert "angle_increment" in (iface_det["definition"] or "")

    plugs = json.loads((await mcp.call_tool("search_plugins", {"base_class_type": "nav2_core"})).content[0].text)
    assert {r["package"] for r in plugs["results"]} == {"mppi_experimental_controller", "nav2_planner"}

    sdeps = json.loads((await mcp.call_tool("search_system_dependencies", {"query": "opencv"})).content[0].text)
    assert sdeps["has_rosdep"] is True and sdeps["results"][0]["key"] == "libopencv-dev"

    sdep_det = json.loads((await mcp.call_tool("get_system_dependency", {"key": "eigen"})).content[0].text)
    assert sdep_det["key"] == "eigen" and sdep_det["dependants"]["packages"] == ["slam_toolbox"]

    # Tool error semantics
    for bad_tool, bad_args in (
        ("get_package", {"package": "nonexistent_pkg"}),
        ("get_interface_details", {"package": "sensor_msgs", "path": "msg/Missing.msg"}),
        ("get_system_dependency", {"key": "eigen", "distro": "iron"}),
        ("get_system_dependency", {"key": "eigen", "dependants_limit": 0}),
        ("search_packages", {"offset": -1}),
        ("search_repos", {"offset": -1}),
        ("search_interfaces", {"offset": -1}),
        ("search_plugins", {"offset": -1}),
        ("search_system_dependencies", {"limit": 101}),
        ("get_package_dependencies", {"package": "rclcpp", "limit": 501}),
    ):
        with pytest.raises(ToolError):
            await mcp.call_tool(bad_tool, bad_args)

    # All 7 resources
    r1 = list(await mcp.read_resource("ros://distros"))
    assert json.loads(r1[0].content)["default_distro"] == "rolling"

    r2 = list(await mcp.read_resource("ros://distro/rolling/package/nav2_planner"))
    assert json.loads(r2[0].content)["name"] == "nav2_planner"

    r3 = list(await mcp.read_resource("ros://distro/rolling/package/slam_toolbox/readme"))
    assert "slam_toolbox" in r3[0].content and "Truncated content" not in r3[0].content

    r4 = list(await mcp.read_resource("ros://distro/rolling/package/slam_toolbox/changelog"))
    assert "2.9.0" in r4[0].content

    r5 = list(await mcp.read_resource("ros://distro/rolling/repo/navigation2"))
    assert json.loads(r5[0].content)["name"] == "navigation2"

    r6a = list(await mcp.read_resource("ros://distro/rolling/package/sensor_msgs/interface/msg/LaserScan"))
    assert "angle_increment" in r6a[0].content

    r6b = list(await mcp.read_resource("ros://distro/rolling/package/nav2_bringup/interface/launch/navigation_launch"))
    assert json.loads(r6b[0].content)["format"] == "python"

    r7 = list(await mcp.read_resource("ros://distro/rolling/system_dep/eigen"))
    assert json.loads(r7[0].content)["key"] == "eigen"

    # Missing resources raise ResourceNotFoundError
    for missing_uri in (
        "ros://distro/rolling/package/sensor_msgs/readme",
        "ros://distro/rolling/package/sensor_msgs/changelog",
        "ros://distro/rolling/package/nav_msgs/interface/srv/GetPlan",
        "ros://distro/rolling/package/camera_calibration/interface/launch/cameracalibrator",
        "ros://distro/rolling/system_dep/nonexistent",
        "ros://distro/iron/system_dep/eigen",
    ):
        with pytest.raises(ResourceNotFoundError):
            await mcp.read_resource(missing_uri)

    # All 3 prompts
    p1 = await mcp.get_prompt("find_existing_ros_packages", {"task_description": "2D SLAM", "distro": "jazzy"})
    assert "2D SLAM" in p1.messages[0].content.text and "search_plugins" in p1.messages[0].content.text

    p2 = await mcp.get_prompt("assess_package_suitability", {"package": "slam_toolbox", "distro": "rolling"})
    assert "slam_toolbox" in p2.messages[0].content.text and "rolling" in p2.messages[0].content.text

    p3 = await mcp.get_prompt("compose_ros_application", {"goal": "Warehouse navigation", "distro": "rolling"})
    assert "Warehouse navigation" in p3.messages[0].content.text and "get_interface_details" in p3.messages[0].content.text


async def _asgi_get_json(app: Any, path: str) -> tuple[int, dict[str, Any]]:
    status_code = 0
    chunks: list[bytes] = []
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": [(b"host", b"127.0.0.1")],
        "server": ("127.0.0.1", 80),
        "client": ("127.0.0.1", 0),
    }

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = message["status"]
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    return status_code, json.loads(b"".join(chunks).decode("utf-8"))


async def test_http_ops_routes_healthz_and_readyz(app_state: AppState) -> None:
    app = create_starlette_app(app_state)
    hz_status, hz_body = await _asgi_get_json(app, "/healthz")
    assert hz_status == 200
    assert hz_body == {"status": "ok"}

    rz_status, body = await _asgi_get_json(app, "/readyz")
    assert rz_status == 200
    assert body["status"] == "ready"
    assert body["distros"] == ["humble", "iron", "jazzy", "noetic", "rolling"]
    assert body["snapshot_generation"] == 1
    assert body["last_refresh_status"] == "ok"
    assert body["last_refresh_error"] is None
