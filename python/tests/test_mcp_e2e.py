"""End-to-end MCP surface tests (9 tools, 5 resources, 2 prompts, /healthz, /readyz, error semantics)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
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


async def test_mcp_surface_tools_resources_prompts(app_state: AppState) -> None:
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
    }

    resources = await mcp.list_resources()
    assert {str(r.uri) for r in resources} == {"ros://distros"}

    templates = await mcp.list_resource_templates()
    assert {t.uri_template for t in templates} == {
        "ros://distro/{distro}/package/{pkg}",
        "ros://distro/{distro}/package/{pkg}/readme",
        "ros://distro/{distro}/package/{pkg}/changelog",
        "ros://distro/{distro}/repo/{repo}",
    }

    prompts = await mcp.list_prompts()
    assert {p.name for p in prompts} == {
        "find_existing_ros_packages",
        "assess_package_suitability",
    }

    # Verify tool execution and JSON text output
    res = await mcp.call_tool("get_package", {"package": "nav2_planner"})
    assert not res.is_error
    payload = json.loads(res.content[0].text)
    assert payload["name"] == "nav2_planner"
    assert payload["distro"] == "rolling"

    # Verify tool error raises ToolError (converted to isError=True by MCP protocol handler)
    with pytest.raises(ToolError):
        await mcp.call_tool("get_package", {"package": "nonexistent_pkg"})
    for bad_tool, bad_args in (
        ("search_packages", {"offset": -1}),
        ("search_repos", {"offset": -1}),
        ("search_interfaces", {"offset": -1}),
        ("get_package_dependencies", {"package": "rclcpp", "limit": 0}),
        ("get_package_dependencies", {"package": "rclcpp", "limit": 501}),
        ("get_package_dependencies", {"package": "rclcpp", "offset": -1}),
    ):
        with pytest.raises(ToolError):
            await mcp.call_tool(bad_tool, bad_args)

    # Verify MCP tool pagination across search_packages, search_repos, search_interfaces (omitted query), get_package_dependencies
    sp_p1 = json.loads((await mcp.call_tool("search_packages", {"distro": "rolling", "limit": 5, "offset": 0})).content[0].text)
    assert sp_p1["offset"] == 0 and sp_p1["limit"] == 5 and sp_p1["has_more"] is True and sp_p1["next_offset"] == 5
    sp_p2 = json.loads((await mcp.call_tool("search_packages", {"distro": "rolling", "limit": 5, "offset": 5})).content[0].text)
    assert sp_p2["offset"] == 5 and set(r["name"] for r in sp_p1["results"]).isdisjoint(r["name"] for r in sp_p2["results"])

    si_empty = json.loads((await mcp.call_tool("search_interfaces", {"distro": "rolling", "limit": 4, "offset": 0})).content[0].text)
    assert si_empty["query"] == "" and si_empty["total_matches"] > 4 and si_empty["has_more"] is True and si_empty["next_offset"] == 4

    sr_p1 = json.loads((await mcp.call_tool("search_repos", {"distro": "rolling", "limit": 5, "offset": 0})).content[0].text)
    assert sr_p1["offset"] == 0 and sr_p1["limit"] == 5 and sr_p1["has_more"] is True and sr_p1["next_offset"] == 5

    dep_p1 = json.loads(
        (await mcp.call_tool("get_package_dependencies", {"package": "std_msgs", "distro": "rolling", "direction": "reverse", "depth": 2, "limit": 3, "offset": 0})).content[0].text
    )
    assert dep_p1["offset"] == 0 and dep_p1["limit"] == 3 and dep_p1["reverse"]["has_more"] is True and dep_p1["reverse"]["next_offset"] == 3

    # Verify all 5 resources
    r1 = list(await mcp.read_resource("ros://distros"))
    assert json.loads(r1[0].content)["default_distro"] == "rolling"

    r2 = list(await mcp.read_resource("ros://distro/rolling/package/nav2_planner"))
    assert json.loads(r2[0].content)["name"] == "nav2_planner"

    r3 = list(await mcp.read_resource("ros://distro/rolling/package/slam_toolbox/readme"))
    assert "slam_toolbox" in r3[0].content

    r4 = list(await mcp.read_resource("ros://distro/rolling/package/slam_toolbox/changelog"))
    assert "2.9.0" in r4[0].content

    r5 = list(await mcp.read_resource("ros://distro/rolling/repo/navigation2"))
    assert json.loads(r5[0].content)["name"] == "navigation2"

    # Missing resource raises ResourceNotFoundError
    with pytest.raises(ResourceNotFoundError):
        await mcp.read_resource("ros://distro/rolling/package/sensor_msgs/readme")
    with pytest.raises(ResourceNotFoundError):
        await mcp.read_resource("ros://distro/rolling/package/sensor_msgs/changelog")

    # Verify both prompts
    p1 = await mcp.get_prompt("find_existing_ros_packages", {"task_description": "2D SLAM", "distro": "jazzy"})
    assert "2D SLAM" in p1.messages[0].content.text and "jazzy" in p1.messages[0].content.text

    p2 = await mcp.get_prompt("assess_package_suitability", {"package": "slam_toolbox", "distro": "rolling"})
    assert "slam_toolbox" in p2.messages[0].content.text and "rolling" in p2.messages[0].content.text


async def test_http_ops_routes_healthz_and_readyz(app_state: AppState) -> None:
    app = create_starlette_app(app_state)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        hz = await client.get("/healthz")
        assert hz.status_code == 200
        assert hz.json() == {"status": "ok"}

        rz = await client.get("/readyz")
        assert rz.status_code == 200
        body = rz.json()
        assert body["status"] == "ready"
        assert body["distros"] == ["humble", "iron", "jazzy", "noetic", "rolling"]
        assert body["snapshot_generation"] == 1
        assert body["last_refresh_status"] == "ok"
        assert body["last_refresh_error"] is None
