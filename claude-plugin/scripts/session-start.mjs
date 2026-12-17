#!/usr/bin/env node
// Copyright 2026 Intrinsic Innovation LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

/**
 * Claude Code `SessionStart` hook for the ROS Distro plugin.
 *
 * Injects concise ROS discovery routing guidance via `hookSpecificOutput.additionalContext`
 * so Claude checks the live `ros` MCP catalog before inventing custom nodes, message
 * definitions, launch arguments, or dependencies—including after `/compact` or resume.
 */

const ADDITIONAL_CONTEXT = `# ROS Distro Discovery Routing

This plugin provides the local \`ros\` MCP server backed by ROS Distro Format 3 extended caches (upstream ROS or a user-configured custom \`rosdistro\` fork).

When the user asks to design, build, integrate, migrate, or debug a ROS or ROS 2 robotics system, follow these rules:

1. **Discover before inventing**: Before writing custom ROS nodes, \`.msg\`/\`.srv\`/\`.action\` definitions, launch files, \`pluginlib\` plugins, or \`package.xml\` dependencies, query the \`ros\` MCP server to check what maintained packages, interfaces, and plugins already exist in the target ROS distribution.
2. **Confirm the target ROS distribution**: Call \`list_distros\` (and check workspace cues like \`ROS_DISTRO\`, devcontainer/Dockerfiles, or existing \`package.xml\` files) so lookups match the user's actual distro (e.g., \`humble\`, \`jazzy\`, \`kilted\`, \`rolling\`, or a custom fork distro).
3. **Verify exact contracts instead of relying on training memory**:
   - Use \`get_interface_details\` to read exact \`.msg\`, \`.srv\`, \`.action\` field definitions and static \`launch_summaries\` before generating publisher/subscriber/action/launch code.
   - Use \`search_plugins\` to find exact \`pluginlib\` class names and \`base_class_type\` contracts.
   - Use \`get_system_dependency\` to resolve exact \`rosdep\` keys for the target OS/version.
4. **Prefer healthy ecosystem packages**: Check \`released\`, \`is_deprecated\`, \`dependants_count\`, \`stars\`, \`last_commit_time\`, and \`licenses\` via \`get_package\` / \`compare_package_distros\` before recommending or pulling a package.
5. **Use the matching skill or subagent for multi-step workflows**:
   - \`ros-discover\` (\`/ros-distro:ros-discover\`) — searching and vetting packages, repos, interfaces, plugins, or system dependencies.
   - \`ros-compose\` (\`/ros-distro:ros-compose\`) — architecting a multi-package ROS robotics application with verified topic/action/launch/plugin contracts.
   - \`ros-pull-module\` (\`/ros-distro:ros-pull-module\`) — pulling chosen packages into a workspace via binary deps (\`package.xml\` + \`rosdep\`/\`apt\`) or source overlays (\`.repos\` + \`vcs import\`).
   - \`ros-configure-fork\` (\`/ros-distro:ros-configure-fork\`) — configuring, validating, or switching custom \`rosdistro\` forks, local cache directories, or named fork profiles.
   - \`ros-architect\` subagent — deep multi-query ROS ecosystem surveys and robotics system blueprints.`;

const payload = {
  hookSpecificOutput: {
    hookEventName: "SessionStart",
    additionalContext: ADDITIONAL_CONTEXT,
  },
};

process.stdout.write(JSON.stringify(payload) + "\n");
