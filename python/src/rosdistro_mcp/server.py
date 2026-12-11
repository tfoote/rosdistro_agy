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

"""MCP Server definition: 13 Tools, 7 Resources, 3 Prompts, and /healthz + /readyz HTTP routes."""

from __future__ import annotations

from contextlib import asynccontextmanager
import json
import logging
import sys
from typing import Any, AsyncIterator

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceNotFoundError, ToolError
from mcp.server.mcpserver.prompts.base import UserMessage
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from rosdistro_mcp import __version__
from rosdistro_mcp.config import configure_stderr_logging
from rosdistro_mcp.state import AppState
from rosdistro_mcp.storage import QueryError

logger = logging.getLogger(__name__)


def _json_text(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _tool_error(exc: QueryError) -> ToolError:
    return ToolError(json.dumps({"error": str(exc), "code": exc.code}, ensure_ascii=False))


def create_mcp_server(state: AppState) -> MCPServer[Any]:
    """Create and configure the MCPServer with all 13 tools, 7 resources, 3 prompts, and ops routes."""
    mcp = MCPServer(
        name="rosdistro-mcp",
        title="ROS Distro Format 3 Extended Cache MCP Server",
        description=(
            "Offline-capable MCP server for searching and inspecting ROS distributions, packages, "
            "repositories, dependencies, interface definitions, launch summaries, pluginlib classes, "
            "rosdep system dependencies, and documentation from Format 3 JSON+gzip extended caches."
        ),
        version=__version__,
        log_level="WARNING",
    )
    # Re-assert stderr-only logging after MCPServer.__init__ runs configure_logging
    configure_stderr_logging(logging.WARNING if state.config.transport == "stdio" else logging.INFO)

    # ------------------------------------------------------------------
    # Ops HTTP Routes (§2.2)
    # ------------------------------------------------------------------

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"}, status_code=200)

    @mcp.custom_route("/readyz", methods=["GET"])
    async def readyz(_request: Request) -> JSONResponse:
        status_code, payload = state.readyz_payload()
        return JSONResponse(payload, status_code=status_code)

    # ------------------------------------------------------------------
    # 13 MCP Tools (§4)
    # ------------------------------------------------------------------

    @mcp.tool(
        description="List loaded ROS distributions, their status, package/repo/plugin/interface/rosdep counts, platforms, and cache configuration summary.",
        structured_output=False,
    )
    def list_distros() -> str:
        try:
            return _json_text(state.get_store().list_distros())
        except QueryError as exc:
            raise _tool_error(exc) from exc

    @mcp.tool(
        description="Search ROS packages in a distribution using full-text BM25 (including interface defs, launch summaries, and plugin classes) + ROS-aware quality ranking and structured filters (supports stateless offset/limit pagination).",
        structured_output=False,
    )
    def search_packages(
        query: str = "",
        distro: str | None = None,
        released_only: bool = False,
        build_type: str | None = None,
        license: str | None = None,  # noqa: A002
        maintainer: str | None = None,
        tag: str | None = None,
        core_tier: str | None = None,
        has_msgs: bool | None = None,
        has_srvs: bool | None = None,
        has_actions: bool | None = None,
        has_launch: bool | None = None,
        has_plugins: bool | None = None,
        exclude_deprecated: bool = False,
        limit: int = 10,
        offset: int = 0,
    ) -> str:
        try:
            result = state.get_store().search_packages(
                query=query,
                distro=distro,
                released_only=released_only,
                build_type=build_type,
                license_filter=license,
                maintainer=maintainer,
                tag=tag,
                core_tier=core_tier,
                has_msgs=has_msgs,
                has_srvs=has_srvs,
                has_actions=has_actions,
                has_launch=has_launch,
                has_plugins=has_plugins,
                exclude_deprecated=exclude_deprecated,
                limit=limit,
                offset=offset,
            )
            return _json_text(result)
        except QueryError as exc:
            raise _tool_error(exc) from exc

    @mcp.tool(
        description="Get full structured metadata for a ROS package including dependencies, parsed plugin_classes, interfaces with definition/launch summary flags, repo metadata, structured truncation docs flags, and deterministic VCS/docs links.",
        structured_output=False,
    )
    def get_package(package: str, distro: str | None = None) -> str:
        try:
            return _json_text(state.get_store().get_package(package, distro))
        except QueryError as exc:
            raise _tool_error(exc) from exc

    @mcp.tool(
        description="Fetch cached documentation (README, CHANGELOG, CONTRIBUTING), structured truncation line counts, and deterministic source URLs for a ROS package.",
        structured_output=False,
    )
    def get_package_docs(
        package: str,
        distro: str | None = None,
        include_readme: bool = True,
        include_changelog: bool = False,
        include_contributing: bool = False,
    ) -> str:
        try:
            return _json_text(
                state.get_store().get_package_docs(
                    package,
                    distro,
                    include_readme=include_readme,
                    include_changelog=include_changelog,
                    include_contributing=include_contributing,
                )
            )
        except QueryError as exc:
            raise _tool_error(exc) from exc

    @mcp.tool(
        description="Inspect forward and/or reverse ROS package dependencies up to depth 1..3 (supports stateless offset/limit pagination on forward.ros and reverse.dependants).",
        structured_output=False,
    )
    def get_package_dependencies(
        package: str,
        distro: str | None = None,
        direction: str = "both",
        depth: int = 1,
        limit: int = 100,
        offset: int = 0,
    ) -> str:
        try:
            return _json_text(
                state.get_store().get_package_dependencies(
                    package,
                    distro,
                    direction=direction,
                    depth=depth,
                    limit=limit,
                    offset=offset,
                )
            )
        except QueryError as exc:
            raise _tool_error(exc) from exc

    @mcp.tool(
        description="Search or enumerate ROS message (.msg), service (.srv), action (.action), and launch files (indexing definition contents & launch summaries; supports include_content and stateless offset/limit pagination).",
        structured_output=False,
    )
    def search_interfaces(
        query: str = "",
        distro: str | None = None,
        kind: str | None = None,
        include_content: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> str:
        try:
            return _json_text(
                state.get_store().search_interfaces(
                    query,
                    distro,
                    kind=kind,
                    include_content=include_content,
                    limit=limit,
                    offset=offset,
                )
            )
        except QueryError as exc:
            raise _tool_error(exc) from exc

    @mcp.tool(
        description="Search ROS source/release repositories by text query, tag, maintenance status, or release state (supports stateless offset/limit pagination).",
        structured_output=False,
    )
    def search_repos(
        query: str = "",
        distro: str | None = None,
        tag: str | None = None,
        status: str | None = None,
        released_only: bool = False,
        limit: int = 10,
        offset: int = 0,
    ) -> str:
        try:
            return _json_text(
                state.get_store().search_repos(
                    query=query,
                    distro=distro,
                    tag=tag,
                    status=status,
                    released_only=released_only,
                    limit=limit,
                    offset=offset,
                )
            )
        except QueryError as exc:
            raise _tool_error(exc) from exc

    @mcp.tool(
        description="Get detailed metadata for a ROS repository (including packages, stars, tags, links, and failed crawl info if any).",
        structured_output=False,
    )
    def get_repo(repo: str, distro: str | None = None) -> str:
        try:
            return _json_text(state.get_store().get_repo(repo, distro))
        except QueryError as exc:
            raise _tool_error(exc) from exc

    @mcp.tool(
        description="Compare a ROS package's presence, version, release status, deprecation, and commit metadata across all loaded distributions.",
        structured_output=False,
    )
    def compare_package_distros(package: str) -> str:
        try:
            return _json_text(state.get_store().compare_package_distros(package))
        except QueryError as exc:
            raise _tool_error(exc) from exc

    @mcp.tool(
        description="Fetch full cached interface definition (.msg/.srv/.action text) or parsed launch_summary for a specific package interface path.",
        structured_output=False,
    )
    def get_interface_details(
        package: str,
        path: str,
        distro: str | None = None,
    ) -> str:
        try:
            return _json_text(state.get_store().get_interface_details(package, path, distro))
        except QueryError as exc:
            raise _tool_error(exc) from exc

    @mcp.tool(
        description="Search parsed pluginlib plugin classes by text query, base_class_type substring, or package name (supports stateless offset/limit pagination).",
        structured_output=False,
    )
    def search_plugins(
        query: str = "",
        base_class_type: str | None = None,
        package: str | None = None,
        distro: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> str:
        try:
            return _json_text(
                state.get_store().search_plugins(
                    query=query,
                    base_class_type=base_class_type,
                    package=package,
                    distro=distro,
                    limit=limit,
                    offset=offset,
                )
            )
        except QueryError as exc:
            raise _tool_error(exc) from exc

    @mcp.tool(
        description="Search cached rosdep system dependencies by key/description/OS package name with optional os_name, os_version, installer, and used_only filters (supports stateless offset/limit pagination).",
        structured_output=False,
    )
    def search_system_dependencies(
        query: str = "",
        os_name: str | None = None,
        os_version: str | None = None,
        installer: str | None = None,
        used_only: bool = False,
        distro: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> str:
        try:
            return _json_text(
                state.get_store().search_system_dependencies(
                    query=query,
                    os_name=os_name,
                    os_version=os_version,
                    installer=installer,
                    used_only=used_only,
                    distro=distro,
                    limit=limit,
                    offset=offset,
                )
            )
        except QueryError as exc:
            raise _tool_error(exc) from exc

    @mcp.tool(
        description="Get full rosdep resolution details (OS/version wildcard filtered), raw rules, and paginated ROS package dependants for a system dependency key.",
        structured_output=False,
    )
    def get_system_dependency(
        key: str,
        os_name: str | None = None,
        os_version: str | None = None,
        distro: str | None = None,
        dependants_limit: int = 100,
        dependants_offset: int = 0,
    ) -> str:
        try:
            return _json_text(
                state.get_store().get_system_dependency(
                    key,
                    os_name=os_name,
                    os_version=os_version,
                    distro=distro,
                    dependants_limit=dependants_limit,
                    dependants_offset=dependants_offset,
                )
            )
        except QueryError as exc:
            raise _tool_error(exc) from exc

    # ------------------------------------------------------------------
    # 7 MCP Resources (§5)
    # ------------------------------------------------------------------

    @mcp.resource(
        "ros://distros",
        name="ros_distros",
        description="Loaded ROS distributions summary JSON.",
        mime_type="application/json",
    )
    def resource_distros() -> str:
        return _json_text(state.get_store().list_distros())

    @mcp.resource(
        "ros://distro/{distro}/package/{pkg}",
        name="ros_package",
        description="Full package metadata JSON for a package in a distribution.",
        mime_type="application/json",
    )
    def resource_package(distro: str, pkg: str) -> str:
        try:
            return _json_text(state.get_store().get_package(pkg, distro))
        except QueryError as exc:
            raise ResourceNotFoundError(str(exc)) from exc

    @mcp.resource(
        "ros://distro/{distro}/package/{pkg}/readme",
        name="ros_package_readme",
        description="Cached README markdown for a package (with release and repo-root fallback).",
        mime_type="text/markdown",
    )
    def resource_package_readme(distro: str, pkg: str) -> str:
        try:
            docs = state.get_store().get_package_docs(
                pkg,
                distro,
                include_readme=True,
                include_changelog=False,
                include_contributing=False,
            )
        except QueryError as exc:
            raise ResourceNotFoundError(str(exc)) from exc
        readme = docs.get("readme")
        if not readme or not readme.get("present") or readme.get("content") is None:
            raise ResourceNotFoundError(f"No README cached for package '{pkg}' in distro '{distro}'")
        return str(readme["content"])

    @mcp.resource(
        "ros://distro/{distro}/package/{pkg}/changelog",
        name="ros_package_changelog",
        description="Cached CHANGELOG text for a package.",
        mime_type="text/plain",
    )
    def resource_package_changelog(distro: str, pkg: str) -> str:
        try:
            docs = state.get_store().get_package_docs(
                pkg,
                distro,
                include_readme=False,
                include_changelog=True,
                include_contributing=False,
            )
        except QueryError as exc:
            raise ResourceNotFoundError(str(exc)) from exc
        changelog = docs.get("changelog")
        if not changelog or not changelog.get("present") or changelog.get("content") is None:
            raise ResourceNotFoundError(f"No CHANGELOG cached for package '{pkg}' in distro '{distro}'")
        return str(changelog["content"])

    @mcp.resource(
        "ros://distro/{distro}/repo/{repo}",
        name="ros_repo",
        description="Full repository metadata JSON in a distribution.",
        mime_type="application/json",
    )
    def resource_repo(distro: str, repo: str) -> str:
        try:
            return _json_text(state.get_store().get_repo(repo, distro))
        except QueryError as exc:
            raise ResourceNotFoundError(str(exc)) from exc

    @mcp.resource(
        "ros://distro/{distro}/package/{pkg}/interface/{kind}/{name}",
        name="ros_package_interface",
        description="Cached interface definition text (.msg/.srv/.action) or launch_summary JSON (launch).",
        mime_type="text/plain",
    )
    def resource_package_interface(distro: str, pkg: str, kind: str, name: str) -> str:
        try:
            content, _mime = state.get_store().get_interface_resource(distro, pkg, kind, name)
            return content
        except QueryError as exc:
            raise ResourceNotFoundError(str(exc)) from exc

    @mcp.resource(
        "ros://distro/{distro}/system_dep/{key}",
        name="ros_system_dep",
        description="Cached rosdep system dependency resolution and dependants JSON.",
        mime_type="application/json",
    )
    def resource_system_dep(distro: str, key: str) -> str:
        try:
            return _json_text(state.get_store().get_system_dependency(key, distro=distro))
        except QueryError as exc:
            raise ResourceNotFoundError(str(exc)) from exc

    # ------------------------------------------------------------------
    # 3 MCP Prompts (§6)
    # ------------------------------------------------------------------

    @mcp.prompt(
        name="find_existing_ros_packages",
        description="Structured workflow to discover and evaluate existing ROS packages, interfaces, plugins, and system dependencies before writing custom code.",
    )
    def find_existing_ros_packages(
        task_description: str,
        distro: str = "rolling",
    ) -> list[UserMessage]:
        text = (
            f"Before writing custom ROS code for the task below, systematically search the ROS '{distro}' "
            f"distribution for existing packages, standard interfaces, pluginlib extensions, and system dependencies:\n\n"
            f"Task: {task_description}\n"
            f"Target ROS distribution: {distro}\n\n"
            f"Follow these steps:\n"
            f"1. Call `search_packages(query=..., distro=\"{distro}\", exclude_deprecated=True)` using key domain terms "
            f"to find candidate packages.\n"
            f"2. Call `search_interfaces(query=..., distro=\"{distro}\")` and `get_interface_details(package=..., path=..., distro=\"{distro}\")` "
            f"to inspect exact `.msg`, `.srv`, `.action` definitions and launch file summaries relevant to the task.\n"
            f"3. Call `search_plugins(query=..., distro=\"{distro}\")` to discover existing pluginlib extensions "
            f"(e.g., Nav2 planners/controllers, ros2_control controllers, composable nodes).\n"
            f"4. For the top 2-4 candidate packages, call `get_package(package=..., distro=\"{distro}\")` and "
            f"`get_package_docs(package=..., distro=\"{distro}\", include_readme=True)` to verify capabilities, "
            f"licenses, release status, deprecation state, and plugin/launch interfaces.\n"
            f"5. Call `get_package_dependencies(package=..., distro=\"{distro}\", direction=\"both\", depth=1)` and "
            f"`search_system_dependencies` / `get_system_dependency` to check ecosystem adoption and OS/Python system package availability.\n"
            f"6. Recommend the best existing packages, interfaces, and plugins to reuse (citing their docs and source links) "
            f"and clearly note any gaps that genuinely require custom code."
        )
        return [UserMessage(text)]

    @mcp.prompt(
        name="assess_package_suitability",
        description="Structured suitability and health evaluation for a specific ROS package in a target distribution.",
    )
    def assess_package_suitability(
        package: str,
        distro: str = "rolling",
    ) -> list[UserMessage]:
        text = (
            f"Perform a thorough suitability and maintenance health assessment of ROS package '{package}' "
            f"in distribution '{distro}':\n\n"
            f"1. Call `get_package(package=\"{package}\", distro=\"{distro}\")` to inspect version, build_type, "
            f"licenses, maintainers, release status, deprecation flags, plugin_classes, and interfaces.\n"
            f"2. Call `compare_package_distros(package=\"{package}\")` to check cross-distro availability, "
            f"version progression, and whether the package is newly added or deprecated across ROS distros.\n"
            f"3. Call `get_repo(repo=<package.repo>, distro=\"{distro}\")` to inspect repository maintenance status, "
            f"stars, tags, commit recency (`last_commit_time`), sibling packages, and any crawl errors.\n"
            f"4. Call `get_package_dependencies(package=\"{package}\", distro=\"{distro}\", direction=\"both\", depth=2)` "
            f"to evaluate ecosystem adoption (`dependants`) and transitive ROS + system dependency footprint.\n"
            f"5. Call `get_package_docs(package=\"{package}\", distro=\"{distro}\", include_readme=True, include_changelog=True)` "
            f"to review usage documentation and recent changelog activity.\n"
            f"6. Summarize suitability across release readiness, deprecation risk, license compatibility, "
            f"maintainer health, adoption/stars, commit recency, and recommended adoption decision."
        )
        return [UserMessage(text)]

    @mcp.prompt(
        name="compose_ros_application",
        description="Plan and compose an end-to-end ROS application by discovering packages, exact interface contracts, launch summaries, plugins, and OS/Python dependencies.",
    )
    def compose_ros_application(
        goal: str,
        distro: str = "rolling",
    ) -> list[UserMessage]:
        text = (
            f"Plan and compose a ROS application for the following goal in ROS '{distro}' using cached Format 3 metadata:\n\n"
            f"Goal: {goal}\n"
            f"Target ROS distribution: {distro}\n\n"
            f"Follow these steps:\n"
            f"1. Call `search_packages(query=..., distro=\"{distro}\", exclude_deprecated=True)` to identify the core ROS packages "
            f"and stacks needed for each subsystem.\n"
            f"2. Call `search_interfaces(query=..., distro=\"{distro}\")` and `get_interface_details(package=..., path=..., distro=\"{distro}\")` "
            f"to verify the exact `.msg`, `.srv`, and `.action` field schemas for all inter-node contracts.\n"
            f"3. Inspect existing launch files via `get_package(package=..., distro=\"{distro}\")` and "
            f"`get_interface_details(package=..., path=\"launch/...\", distro=\"{distro}\")` to review `launch_summary` "
            f"arguments (`args`), launched `nodes`, and `includes` so you can compose existing launch files with valid parameters.\n"
            f"4. Call `search_plugins(query=..., base_class_type=..., distro=\"{distro}\")` to select compatible pluginlib "
            f"implementations (e.g., planners, controllers, perception components).\n"
            f"5. Call `get_package_dependencies(package=..., distro=\"{distro}\", direction=\"forward\", depth=2)` and "
            f"`search_system_dependencies` / `get_system_dependency(key=..., os_name=\"ubuntu\", distro=\"{distro}\")` "
            f"to confirm all apt/pip system dependencies resolve cleanly for the target platform.\n"
            f"6. Produce a concrete architecture plan specifying packages, exact topic/service/action types, launch composition "
            f"and arguments, plugin configurations, and system dependency installation requirements."
        )
        return [UserMessage(text)]

    return mcp


def create_starlette_app(state: AppState) -> Starlette:
    """Create the stateless Streamable HTTP Starlette app with ops routes and background refresh lifespan."""
    mcp = create_mcp_server(state)
    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        host=state.config.host,
    )

    orig_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def combined_lifespan(a: Starlette) -> AsyncIterator[Any]:
        async with orig_lifespan(a):
            await state.start_background_refresh()
            try:
                yield
            finally:
                await state.stop_background_refresh()
                state.close()

    app.router.lifespan_context = combined_lifespan
    return app
