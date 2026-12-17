---
name: ros-pull-module
description: >-
  Pull discovered ROS or ROS 2 modules into a robotics workspace by deciding between
  binary installation (package.xml + rosdep/apt) and source overlays (.repos + vcs import),
  wiring CMake/Python dependencies, and fetching untruncated upstream docs or source
  files using verified URLs from the ros MCP server. Use when adding ROS packages to
  an existing or new colcon workspace.
---

# Pull ROS Ecosystem Modules Into a Workspace

Bridge ROS discovery into a working `colcon` workspace by cleanly separating binary-installable packages from source-overlay repositories, using exact metadata from the `ros` MCP server.

## Step 1: Inspect the Target Packages and Workspace

1. Inspect the user's workspace first:
   - Locate existing `package.xml`, `src/`, `*.repos`, `CMakeLists.txt`, `setup.py` / `pyproject.toml`, or devcontainer/Dockerfile files.
   - Confirm target `distro` and OS (`os_name`, `os_version`) using `list_distros`.
2. For each ROS package being pulled, call:
   - `get_package(package, distro)` → read `released`, `release_version`, `build_type`, `package_path`, `dependencies`, `repo`, `repo_metadata` (`uri`, `vcs_type`, `version`, `ref`), and `links` (`browse_uri`, `raw_uri`, `docs_uri`).
   - `get_repo(repo, distro)` → confirm repository-level checkout details and whether the repo is a multi-package monorepo (`packages`).
   - `get_package_dependencies(package, distro, direction="forward", depth=1)` → check transitive ROS and system (`rosdep`) dependencies.

## Step 2: Decide Binary Install vs. Source Overlay

Apply this decision rule for each package (and explain the choice to the user):

| Condition | Integration Strategy |
| :--- | :--- |
| `released == true` AND user only consumes the package as-is | **Binary dependency** — declare in `package.xml`, install via `rosdep` / `apt` (`ros-<distro>-<pkg-with-hyphens>`). Fastest builds, minimal workspace bloat. |
| `released == false` OR user needs to patch/customize the package OR target platform lacks binaries | **Source overlay** — add the upstream repo to a `.repos` file for `vcs import` (`vcs2l` / `vcstool`) pinned to `repo_metadata.version` (or exact commit `repo_metadata.ref` for reproducibility). |

> **Monorepo caution**: When `get_repo` shows many packages in one repository (e.g., `navigation2`), warn the user before cloning the entire repo into `src/`; prefer binary install for untouched sibling packages or use `COLCON_IGNORE` / `--packages-up-to` for selective builds.

## Step 3: Wire Workspace Files

1. **Update `package.xml`**:
   - Add `<depend>` (or split `<build_depend>`, `<build_export_depend>`, `<exec_depend>`, `<test_depend>` matching the package's role).
   - For interface-only packages (`*_msgs`) used in C++ / Python code, add `<depend><iface_pkg></depend>` (and verify exact header/import paths from `get_interface_details`).
   - Verify any required non-ROS system keys exist for the target OS via `get_system_dependency(key, os_name, os_version, distro)`.
2. **Update build configuration**:
   - `ament_cmake`: add `find_package(<pkg> REQUIRED)` and wire `ament_target_dependencies` / `target_link_libraries` in `CMakeLists.txt`.
   - `ament_python`: ensure runtime imports match `package.xml` `<exec_depend>`.
3. **Generate or update `dependencies.repos` (for source overlays)**:
   Use exact fields from `get_package` / `get_repo`:
   ```yaml
   repositories:
     <repo_name>:
       type: <vcs_type>      # e.g. git
       url: <repo_metadata.uri>
       version: <repo_metadata.version>  # or exact <repo_metadata.ref> for pinned builds
   ```
4. **Pull dependencies (when running in a ROS environment)**:
   - Source overlays: `vcs import src < dependencies.repos` (confirm `vcs` is installed first).
   - System & released ROS deps:
     ```bash
     rosdep update
     rosdep install --from-paths src --ignore-src -r -y --rosdistro <distro>
     ```
   - Verify build: `colcon build --packages-up-to <your_pkg>` (only if the user has ROS sourced in the workspace).

## Step 4: Handling Truncated Docs or Specific Upstream Files

- If `get_package_docs` returns `truncated: true` (`kept_lines < total_lines`) or you need an example config/YAML not cached in Format 3, surface the exact deterministic `links.browse_uri` / `links.raw_uri` returned by `get_package` so the user or an approved fetch can retrieve the exact file at the exact repo `ref`.
- Never invent Git URLs, branch names, or `apt` package names—always derive them from `get_package`, `get_repo`, and `get_system_dependency`.
