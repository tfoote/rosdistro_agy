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

"""Format 3 extended cache ingestion: source/release merge, package.xml, plugins, launch, rosdep, graph."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import logging
from typing import Any
import xml.etree.ElementTree as ET

from catkin_pkg.package import InvalidPackage, parse_package_string

from rosdistro_mcp.config import DistroMetadata, infer_distribution_type, infer_python_version
from rosdistro_mcp.urls import (
    infer_doc_filename,
    make_file_urls,
    short_iface_name,
    synthesize_urls,
)

logger = logging.getLogger(__name__)

DEP_ROLES: tuple[str, ...] = (
    "build_depend",
    "build_export_depend",
    "buildtool_depend",
    "buildtool_export_depend",
    "exec_depend",
    "doc_depend",
    "test_depend",
)

CORE_TIERS: tuple[str, ...] = (
    "ros_core",
    "ros_base",
    "desktop",
    "desktop_full",
)


@dataclass
class InterfaceRecord:
    kind: str  # msg | srv | action | launch
    name: str
    path: str
    browse_uri: str
    raw_uri: str | None
    definition: str | None = None
    launch_summary: dict[str, Any] | None = None
    has_definition: bool = False
    has_summary: bool = False
    launch_format: str | None = None
    arg_count: int = 0
    node_count: int = 0
    include_count: int = 0


@dataclass
class PluginClassRecord:
    xml_path: str
    library_path: str | None
    name: str
    plugin_type: str
    base_class_type: str
    description: str
    browse_uri: str
    raw_uri: str | None


@dataclass
class RosdepRecord:
    distro: str
    key: str
    description: str | None
    platforms: list[str]
    installers: list[str]
    raw: dict[str, Any] | None
    resolved: dict[str, Any]
    dependants: list[str]
    dependants_count: int
    resolved_package_names: list[str] = field(default_factory=list)


@dataclass
class PackageRecord:
    distro: str
    name: str
    version: str
    repo: str
    package_path: str
    description: str
    build_type: str
    licenses: list[str]
    maintainers: list[dict[str, str | None]]
    authors: list[dict[str, str | None]]
    urls: list[dict[str, str]]
    deprecated: str | None
    is_deprecated: bool
    released: bool
    release_version: str | None
    release_failure: dict[str, Any] | None
    core_tier: str | None
    plugins: list[dict[str, str]]
    plugin_classes: list[PluginClassRecord]
    deps_ros: list[str]
    deps_system: list[str]
    deps_by_tag: dict[str, list[str]]
    dependants: list[str]
    dependants_count: int
    interfaces: dict[str, list[InterfaceRecord]]
    readme: str | None
    readme_source: str | None
    readme_truncated: bool
    readme_kept_lines: int | None
    readme_total_lines: int | None
    readme_browse_uri: str | None
    readme_raw_uri: str | None
    changelog: str | None
    changelog_source: str | None
    changelog_truncated: bool
    changelog_kept_lines: int | None
    changelog_total_lines: int | None
    changelog_browse_uri: str | None
    changelog_raw_uri: str | None
    contributing: str | None
    contributing_truncated: bool
    contributing_kept_lines: int | None
    contributing_total_lines: int | None
    contributing_browse_uri: str | None
    contributing_raw_uri: str | None
    docs_uri: str
    browse_uri: str
    raw_uri: str | None
    # Repo-joined convenience fields for indexing and search responses
    repo_uri: str
    repo_vcs_type: str
    repo_version: str
    repo_ref: str | None
    repo_stars: int | None
    repo_tags: list[str]
    repo_description: str | None
    repo_status: str | None
    repo_last_commit_time: str | None
    package_status: str | None = None
    package_status_description: str | None = None


@dataclass
class RepoRecord:
    distro: str
    name: str
    uri: str
    vcs_type: str
    version: str
    ref: str | None
    released: bool
    status: str | None
    status_description: str | None
    stars: int | None
    tags: list[str]
    description: str | None
    last_commit_time: str | None
    last_update_time: str | None
    packages: list[str]
    has_readme: bool
    has_contributing: bool
    failed_info: dict[str, Any] | None
    release_failures: dict[str, dict[str, Any]]
    browse_uri: str
    raw_uri: str | None


@dataclass
class DistroData:
    name: str
    distribution_type: str
    distribution_status: str | None
    python_version: int
    release_platforms: dict[str, list[str]]
    config_summary: dict[str, Any]
    last_updated: str
    packages: dict[str, PackageRecord] = field(default_factory=dict)
    repos: dict[str, RepoRecord] = field(default_factory=dict)
    failed_repo_count: int = 0
    release_failure_count: int = 0
    has_rosdep: bool = False
    rosdeps: dict[str, RosdepRecord] = field(default_factory=dict)
    plugin_count: int = 0
    interface_definition_count: int = 0
    launch_summary_count: int = 0


def _as_nonempty_str(val: Any) -> str | None:
    return val if isinstance(val, str) and val else None


def _as_str_list(val: Any) -> list[str]:
    if not isinstance(val, list):
        return []
    return [item for item in val if isinstance(item, str)]


def _as_str_dict(val: Any) -> dict[str, str]:
    if not isinstance(val, dict):
        return {}
    return {str(k): v for k, v in val.items() if isinstance(v, str)}


def _as_dict(val: Any) -> dict[str, Any]:
    return dict(val) if isinstance(val, dict) else {}


def _extract_truncation(entry: Any) -> tuple[bool, int | None, int | None]:
    if isinstance(entry, dict) and "kept_lines" in entry and "total_lines" in entry:
        return True, int(entry["kept_lines"]), int(entry["total_lines"])
    return False, None, None


def _normalize_failed_repo(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    return {
        "url": str(raw.get("url", "")),
        "version": str(raw["version"]) if raw.get("version") is not None else None,
        "failed_at": str(raw.get("failed_at", "")),
        "permanent": bool(raw["permanent"]) if raw.get("permanent") is not None else None,
        "error": str(raw["error"]) if raw.get("error") is not None else None,
    }


def _normalize_failed_release(raw: Any) -> dict[str, Any]:
    return {
        "url": str(raw.get("url", "")),
        "version": str(raw["version"]) if raw.get("version") is not None else None,
        "tag": str(raw["tag"]) if raw.get("tag") is not None else None,
        "failed_at": str(raw.get("failed_at", "")),
        "permanent": bool(raw["permanent"]) if raw.get("permanent") is not None else None,
        "error": str(raw["error"]) if raw.get("error") is not None else None,
    }


def _normalize_release_platforms(raw_plats: Any) -> dict[str, list[str]]:
    """Normalize top-level Format 3 `release_platforms` mapping into `{os_name: [codename, ...]}`."""
    release_platforms: dict[str, list[str]] = {}
    if not isinstance(raw_plats, dict):
        return release_platforms
    for os_name, codenames in raw_plats.items():
        if not isinstance(codenames, list):
            continue
        existing = release_platforms.setdefault(str(os_name), [])
        for code in codenames:
            c_str = str(code)
            if c_str not in existing:
                existing.append(c_str)
    return release_platforms


def _build_config_summary(config: dict[str, Any]) -> dict[str, Any]:
    def enabled_keys(section: Any) -> list[str]:
        if not isinstance(section, dict):
            return []
        return [
            str(k)
            for k, v in section.items()
            if isinstance(v, dict) and bool(v.get("enabled"))
        ]

    rosdep_cfg = config.get("rosdep")
    if isinstance(rosdep_cfg, bool):
        rosdep_enabled = rosdep_cfg
    elif isinstance(rosdep_cfg, dict):
        rosdep_enabled = bool(rosdep_cfg.get("enabled", False))
    else:
        rosdep_enabled = False

    return {
        "fallback_src_to_doc": bool(config.get("fallback_src_to_doc", False)),
        "rosdep_enabled": rosdep_enabled,
        "enabled_release_resources": enabled_keys(config.get("release_package_resources")),
        "enabled_source_resources": enabled_keys(config.get("source_package_resources")),
        "enabled_source_metadata": enabled_keys(config.get("source_repo_metadata")),
    }


def _expand_release_tag(
    tag_template: str | None,
    pkg_name: str,
    release_version: str | None,
    fallback: str,
) -> str:
    if tag_template and release_version:
        return (
            tag_template.replace("{package}", pkg_name)
            .replace("{version}", release_version)
            .replace("{upstream_version}", release_version.split("-")[0])
        )
    return str(release_version or fallback)


def parse_plugin_definitions(
    plugin_defs_map: dict[str, Any],
    *,
    pkg_browse_uri: str,
    pkg_raw_uri: str | None,
    is_standard_host: bool,
    distro: str = "",
    pkg_name: str = "",
) -> list[PluginClassRecord]:
    """Parse pluginlib XML definitions per contract §3.4."""
    if not isinstance(plugin_defs_map, dict):
        return []
    classes: list[PluginClassRecord] = []
    for xml_path, xml_str in sorted(plugin_defs_map.items()):
        if not isinstance(xml_str, str) or not xml_str.strip():
            continue
        try:
            root = ET.fromstring(xml_str)
        except ET.ParseError as exc:
            logger.warning(
                "Skipping malformed plugin XML %s for %s in %s: %s",
                xml_path,
                pkg_name,
                distro,
                exc,
            )
            continue

        b_uri, r_uri = make_file_urls(pkg_browse_uri, pkg_raw_uri, is_standard_host, xml_path)
        libraries = [root] if root.tag == "library" else root.findall("library")
        for lib in libraries:
            raw_lib_path = lib.attrib.get("path")
            lib_path = (
                raw_lib_path.strip()
                if isinstance(raw_lib_path, str) and raw_lib_path.strip()
                else None
            )
            for cls in lib.findall("class"):
                cls_type = (cls.attrib.get("type") or "").strip()
                base_type = (cls.attrib.get("base_class_type") or "").strip()
                cls_name = (cls.attrib.get("name") or "").strip() or cls_type
                desc_elem = cls.find("description")
                desc = " ".join((desc_elem.text or "").split()) if desc_elem is not None else ""
                classes.append(
                    PluginClassRecord(
                        xml_path=str(xml_path),
                        library_path=lib_path,
                        name=cls_name,
                        plugin_type=cls_type,
                        base_class_type=base_type,
                        description=desc,
                        browse_uri=b_uri,
                        raw_uri=r_uri,
                    )
                )

    classes.sort(key=lambda c: (c.xml_path, c.base_class_type, c.name, c.plugin_type))
    return classes


def extract_rosdep_summary(resolved: Any) -> tuple[list[str], list[str], str | None, list[str]]:
    """Extract (platforms, installers, description, resolved_package_names) per contract §3.6."""
    if not isinstance(resolved, dict):
        return [], [], None, []

    platforms = sorted(str(k) for k in resolved.keys())
    installers_set: set[str] = set()
    pkg_names_set: set[str] = set()
    for vers in resolved.values():
        if not isinstance(vers, dict):
            continue
        for insts in vers.values():
            if not isinstance(insts, dict):
                continue
            for inst_k, spec in insts.items():
                installers_set.add(str(inst_k))
                if isinstance(spec, dict) and isinstance(spec.get("packages"), dict):
                    pkg_names_set.update(str(pk) for pk in spec["packages"].keys())
    installers = sorted(installers_set)

    description: str | None = None
    ordered_os = [p for p in ("debian", "ubuntu") if p in resolved] + sorted(
        p for p in resolved if p not in ("debian", "ubuntu")
    )
    for os_n in ordered_os:
        vers = resolved.get(os_n)
        if not isinstance(vers, dict):
            continue
        for ver_k in sorted(vers.keys()):
            insts = vers.get(ver_k)
            if not isinstance(insts, dict):
                continue
            for inst_k in sorted(insts.keys()):
                spec = insts.get(inst_k)
                pkgs = spec.get("packages") if isinstance(spec, dict) else None
                if not isinstance(pkgs, dict):
                    continue
                for pkg_k in sorted(pkgs.keys()):
                    meta = pkgs.get(pkg_k)
                    desc = meta.get("description") if isinstance(meta, dict) else None
                    if isinstance(desc, str) and desc.strip():
                        description = desc.strip()
                        break
                if description is not None:
                    break
            if description is not None:
                break
        if description is not None:
            break

    return platforms, installers, description, sorted(pkg_names_set)


def filter_rosdep_resolved(
    resolved: dict[str, Any],
    os_name: str | None = None,
    os_version: str | None = None,
) -> dict[str, Any]:
    """Filter a rosdep `resolved` mapping per contract §3.6 exact `*` wildcard fallback rule."""
    if os_name is None and os_version is None:
        return resolved

    if os_name is not None:
        os_entry = resolved[os_name] if os_name in resolved else resolved.get("*")
        if os_version is None:
            return {os_name: os_entry} if os_entry is not None else {}

        if isinstance(os_entry, dict) and (os_version in os_entry or "*" in os_entry):
            ver_val = os_entry[os_version] if os_version in os_entry else os_entry["*"]
            return {os_name: {os_version: ver_val}}

        if os_name != "*" and isinstance(resolved.get("*"), dict):
            wild = resolved["*"]
            if os_version in wild or "*" in wild:
                ver_val = wild[os_version] if os_version in wild else wild["*"]
                return {os_name: {os_version: ver_val}}

        return {}

    # os_name is None and os_version is not None
    assert os_version is not None
    out: dict[str, Any] = {}
    for os_k, vers in resolved.items():
        if isinstance(vers, dict) and (os_version in vers or "*" in vers):
            ver_val = vers[os_version] if os_version in vers else vers["*"]
            out[os_k] = {os_version: ver_val}
    return out


def matches_rosdep_os_filter(
    resolved: dict[str, Any],
    os_name: str | None = None,
    os_version: str | None = None,
) -> bool:
    """Return True iff `resolved` has a non-null rule matching (os_name, os_version) per §4.12."""
    if os_name is None and os_version is None:
        return True

    if os_name is not None and os_version is not None:
        filtered = filter_rosdep_resolved(resolved, os_name, os_version)
        entry = filtered.get(os_name)
        return isinstance(entry, dict) and entry.get(os_version) is not None

    if os_name is not None:
        # Check exact os_name entry first; if absent or all-null, also allow wildcard '*' fallback.
        os_entry = resolved[os_name] if os_name in resolved else resolved.get("*")
        if isinstance(os_entry, dict) and any(v is not None for v in os_entry.values()):
            return True
        if os_name != "*" and os_name not in resolved:
            wild = resolved.get("*")
            if isinstance(wild, dict) and any(v is not None for v in wild.values()):
                return True
        return False

    # os_name is None, os_version is not None
    assert os_version is not None
    for vers in resolved.values():
        if isinstance(vers, dict):
            if os_version in vers:
                if vers[os_version] is not None:
                    return True
            elif "*" in vers and vers["*"] is not None:
                return True
    return False


def ingest_distro_cache(
    distro_name: str,
    cache_data: dict[str, Any],
    *,
    meta: DistroMetadata | None = None,
) -> DistroData:
    """Ingest a schema-validated Format 3 extended cache dict into structured DistroData."""
    effective_name = distro_name or str(cache_data.get("name", ""))

    # Self-describing metadata priority (§3.1): cache JSON -> index-v4.yaml -> heuristic
    raw_dist_type = cache_data.get("distribution_type") or (meta.distribution_type if meta is not None else None)
    dist_type = infer_distribution_type(effective_name, raw_dist_type)

    raw_dist_status = cache_data.get("distribution_status")
    if raw_dist_status is None and meta is not None:
        raw_dist_status = meta.distribution_status
    dist_status = raw_dist_status if raw_dist_status is not None else (
        "rolling" if effective_name == "rolling" else None
    )

    raw_py_ver = cache_data.get("python_version")
    if raw_py_ver is None and meta is not None:
        raw_py_ver = meta.python_version
    py_ver = infer_python_version(effective_name, raw_py_ver, distribution_type=dist_type)

    config = cache_data.get("config") or {}
    config_summary = _build_config_summary(config)
    release_platforms = _normalize_release_platforms(cache_data.get("release_platforms"))
    repositories: dict[str, Any] = cache_data.get("repositories") or {}
    rosdep_res = cache_data.get("rosdep_resources")

    raw_generated_at = cache_data.get("generated_at")
    if not isinstance(raw_generated_at, str) or not raw_generated_at.strip():
        raise ValueError("Validated Format 3 cache missing non-empty 'generated_at'")
    last_updated = raw_generated_at.strip()

    cond_ctx = {
        "ROS_DISTRO": effective_name,
        "ROS_VERSION": "1" if dist_type == "ros1" else "2",
        "ROS_PYTHON_VERSION": str(py_ver),
    }

    # Pre-scan colocated repositories to handle cross-repo moved/split packages deterministically:
    # if repo_a holds `packages[pkg].release` and repo_b holds `packages[pkg].source`,
    # repo_b stays the canonical source owner while still merging release fallback data.
    source_pkg_owners: dict[str, str] = {}
    cross_repo_release: dict[str, tuple[dict[str, Any], str | None]] = {}
    for r_name in sorted(repositories.keys()):
        r_entry = repositories[r_name]
        if not isinstance(r_entry, dict):
            continue
        r_meta_pre = r_entry.get("metadata") if isinstance(r_entry.get("metadata"), dict) else {}
        if bool(r_meta_pre.get("ignored") or r_meta_pre.get("rosindex_ignore")):
            continue
        r_dist_pre = r_entry.get("distribution") if isinstance(r_entry.get("distribution"), dict) else {}
        r_rel_spec_pre = r_dist_pre.get("release") if isinstance(r_dist_pre.get("release"), dict) else None
        r_rel_ver_pre = (
            str(r_rel_spec_pre["version"])
            if (r_rel_spec_pre and r_rel_spec_pre.get("version") is not None)
            else None
        )
        pkgs_pre = r_entry.get("packages") if isinstance(r_entry.get("packages"), dict) else {}
        for p_name, p_entry in sorted(pkgs_pre.items()):
            if not isinstance(p_entry, dict):
                continue
            if isinstance(p_entry.get("source"), dict):
                source_pkg_owners.setdefault(p_name, r_name)
            if isinstance(p_entry.get("release"), dict):
                cross_repo_release.setdefault(p_name, (p_entry["release"], r_rel_ver_pre))

    raw_pkg_items: list[dict[str, Any]] = []
    repo_records: dict[str, RepoRecord] = {}
    repo_to_pkg_names: dict[str, list[str]] = {}
    failed_repo_count = 0
    release_failure_count = 0
    all_release_failures_by_pkg: dict[str, dict[str, Any]] = {}

    for repo_name in sorted(repositories.keys()):
        repo_entry = repositories[repo_name]
        if not isinstance(repo_entry, dict):
            continue

        r_spec = repo_entry.get("distribution") if isinstance(repo_entry.get("distribution"), dict) else None
        r_meta = repo_entry.get("metadata") if isinstance(repo_entry.get("metadata"), dict) else {}
        pkgs_entry = repo_entry.get("packages") if isinstance(repo_entry.get("packages"), dict) else {}
        failed_info = _normalize_failed_repo(repo_entry.get("source_failure"))
        if failed_info is not None:
            failed_repo_count += 1

        rel_failures_raw = repo_entry.get("release_failures")
        release_failures: dict[str, dict[str, Any]] = {}
        if isinstance(rel_failures_raw, dict):
            for fp_name in sorted(rel_failures_raw.keys()):
                fp_entry = rel_failures_raw[fp_name]
                if isinstance(fp_entry, dict):
                    norm_rf = _normalize_failed_release(fp_entry)
                    release_failures[str(fp_name)] = norm_rf
                    all_release_failures_by_pkg.setdefault(str(fp_name), norm_rf)
        release_failure_count += len(release_failures)

        src_spec = r_spec.get("source") if (r_spec and isinstance(r_spec.get("source"), dict)) else None
        doc_spec = r_spec.get("doc") if (r_spec and isinstance(r_spec.get("doc"), dict)) else None
        rel_spec = r_spec.get("release") if (r_spec and isinstance(r_spec.get("release"), dict)) else None

        released = rel_spec is not None
        release_version: str | None = (
            str(rel_spec["version"]) if (rel_spec and rel_spec.get("version") is not None) else None
        )

        # Priority: source -> doc (when fallback_src_to_doc or no release) -> release -> doc (§3.2)
        if src_spec is not None:
            active_spec: dict[str, Any] | None = src_spec
            is_src_or_doc = True
        elif doc_spec is not None and (config_summary["fallback_src_to_doc"] or rel_spec is None):
            active_spec = doc_spec
            is_src_or_doc = True
        elif rel_spec is not None:
            active_spec = rel_spec
            is_src_or_doc = False
        elif doc_spec is not None:
            active_spec = doc_spec
            is_src_or_doc = True
        else:
            active_spec = None
            is_src_or_doc = False

        if active_spec is not None:
            uri = str(active_spec.get("url", ""))
            vcs_type = str(active_spec.get("type", "git"))
        elif failed_info is not None:
            uri = str(failed_info.get("url", ""))
            vcs_type = "git"
        elif release_failures:
            first_rf = next(iter(release_failures.values()))
            uri = str(first_rf.get("url", ""))
            vcs_type = "git"
        else:
            uri = ""
            vcs_type = "git"

        ref: str | None = str(r_meta["ref"]) if r_meta.get("ref") is not None else None

        if is_src_or_doc:
            spec_ver = active_spec.get("version") if active_spec else None
            if spec_ver in (None, "HEAD", "REMOTE_HEAD") and ref:
                version = ref
            else:
                version = str(spec_ver or "HEAD")
        elif rel_spec is not None:
            rel_pkgs_list = rel_spec.get("packages") or [repo_name]
            tag_tpl = (rel_spec.get("tags") or {}).get("release")
            version = _expand_release_tag(tag_tpl, str(rel_pkgs_list[0]), release_version, "HEAD")
        elif failed_info is not None:
            version = str(failed_info.get("version") or "HEAD")
        elif release_failures:
            first_rf = next(iter(release_failures.values()))
            version = str(first_rf.get("tag") or first_rf.get("version") or "HEAD")
        else:
            version = str(ref or "HEAD")

        repo_urls = synthesize_urls(
            uri, vcs_type, version, ref or version, "", effective_name, "", dist_type
        )
        status_per_pkg = (
            r_spec.get("status_per_package")
            if (r_spec and isinstance(r_spec.get("status_per_package"), dict))
            else {}
        )
        repo_trunc = r_meta.get("truncation") if isinstance(r_meta.get("truncation"), dict) else {}
        contrib_content = _as_nonempty_str(r_meta.get("contributing"))
        contrib_filename = _as_nonempty_str(r_meta.get("contributing_filename"))
        contrib_trunc = repo_trunc.get("contributing") if contrib_content else None
        repo_readme = _as_nonempty_str(r_meta.get("readme"))
        repo_readme_filename = _as_nonempty_str(r_meta.get("readme_filename"))

        repo_to_pkg_names[repo_name] = []
        is_ignored = bool(r_meta.get("ignored") or r_meta.get("rosindex_ignore"))

        rel_pkgs_spec = [str(p) for p in (rel_spec.get("packages") or [])] if rel_spec else []
        rel_pkgs_for_count = rel_pkgs_spec or ([repo_name] if rel_spec else [])
        tag_tpl = (rel_spec.get("tags") or {}).get("release") if rel_spec else None

        if not is_ignored:
            for p_name, p_entry in sorted(pkgs_entry.items()):
                if not isinstance(p_entry, dict):
                    continue
                p_data = p_entry.get("source") if isinstance(p_entry.get("source"), dict) else None
                local_rel = p_entry.get("release") if isinstance(p_entry.get("release"), dict) else None

                if p_data is not None:
                    if local_rel is not None:
                        r_p: dict[str, Any] = local_rel
                        pkg_released = True
                        pkg_release_version = (
                            release_version
                            if release_version is not None
                            else (str(local_rel["version"]) if local_rel.get("version") is not None else None)
                        )
                    elif p_name in cross_repo_release:
                        other_rel, other_rel_ver = cross_repo_release[p_name]
                        r_p = other_rel
                        pkg_released = True
                        pkg_release_version = (
                            other_rel_ver
                            if other_rel_ver is not None
                            else (str(other_rel["version"]) if other_rel.get("version") is not None else None)
                        )
                    else:
                        r_p = {}
                        pkg_released = rel_spec is not None and (
                            not rel_pkgs_spec or p_name in rel_pkgs_spec
                        )
                        pkg_release_version = release_version if pkg_released else None

                    pkg_xml = p_data.get("package.xml") or r_p.get("package.xml")
                    if not pkg_xml:
                        continue
                    if ":{version}" in pkg_xml:
                        replacement = pkg_release_version.split("-")[0] if pkg_release_version else "0.0.0"
                        pkg_xml = pkg_xml.replace(":{version}", replacement)
                    try:
                        cp = parse_package_string(pkg_xml)
                    except (InvalidPackage, Exception) as exc:
                        logger.warning(
                            "Skipping invalid package.xml for %s/%s in %s: %s",
                            repo_name,
                            p_name,
                            effective_name,
                            exc,
                        )
                        continue

                    pkg_path = str(p_data["package_path"])
                    p_trunc = p_data.get("truncation") if isinstance(p_data.get("truncation"), dict) else {}
                    r_trunc = r_p.get("truncation") if isinstance(r_p.get("truncation"), dict) else {}

                    readme = _as_nonempty_str(p_data.get("README.md"))
                    readme_source: str | None = "package" if readme else None
                    readme_trunc = p_trunc.get("README.md") if readme else None
                    readme_fname: str | None = None
                    if not readme:
                        rel_readme = _as_nonempty_str(r_p.get("README.md"))
                        if rel_readme:
                            readme = rel_readme
                            readme_source = "release"
                            readme_trunc = r_trunc.get("README.md")
                    if not readme and pkg_path in ("", ".") and repo_readme:
                        readme = repo_readme
                        readme_source = "repo_root"
                        readme_trunc = repo_trunc.get("readme")
                        readme_fname = repo_readme_filename

                    changelog = _as_nonempty_str(p_data.get("CHANGELOG.rst"))
                    changelog_source: str | None = "package" if changelog else None
                    changelog_trunc = p_trunc.get("CHANGELOG.rst") if changelog else None
                    if not changelog:
                        rel_changelog = _as_nonempty_str(r_p.get("CHANGELOG.rst"))
                        if rel_changelog:
                            changelog = rel_changelog
                            changelog_source = "release"
                            changelog_trunc = r_trunc.get("CHANGELOG.rst")

                    pkg_status_ov = status_per_pkg.get(cp.name) if isinstance(status_per_pkg.get(cp.name), dict) else {}

                    raw_pkg_items.append(
                        {
                            "cp": cp,
                            "repo_name": repo_name,
                            "pkg_path": pkg_path,
                            "readme": readme or None,
                            "readme_source": readme_source,
                            "readme_filename": readme_fname,
                            "readme_trunc": readme_trunc,
                            "changelog": changelog or None,
                            "changelog_source": changelog_source,
                            "changelog_trunc": changelog_trunc,
                            "contributing": contrib_content,
                            "contributing_filename": contrib_filename,
                            "contributing_trunc": contrib_trunc,
                            "launch_files": _as_str_list(p_data.get("launch_files")),
                            "msg_files": _as_str_list(p_data.get("msg_files")),
                            "srv_files": _as_str_list(p_data.get("srv_files")),
                            "action_files": _as_str_list(p_data.get("action_files")),
                            "msg_definitions": _as_str_dict(p_data.get("msg_definitions")),
                            "srv_definitions": _as_str_dict(p_data.get("srv_definitions")),
                            "action_definitions": _as_str_dict(p_data.get("action_definitions")),
                            "plugin_definitions": _as_str_dict(p_data.get("plugin_definitions")),
                            "launch_summaries": _as_dict(p_data.get("launch_summaries")),
                            "uri": uri,
                            "vcs_type": vcs_type,
                            "browse_ref": version,
                            "raw_ref": ref or version,
                            "released": pkg_released,
                            "release_version": pkg_release_version,
                            "repo_ref": ref,
                            "repo_status": r_spec.get("status") if r_spec else None,
                            "stars": r_meta.get("stars"),
                            "tags": list(r_meta.get("tags") or []),
                            "repo_desc": r_meta.get("description"),
                            "last_commit_time": r_meta.get("last_commit_time"),
                            "package_status": pkg_status_ov.get("status"),
                            "package_status_description": pkg_status_ov.get("status_description"),
                        }
                    )
                    repo_to_pkg_names[repo_name].append(cp.name)
                elif local_rel is not None:
                    # Skip release-only entry if another repo owns `source` for this moved package
                    if p_name in source_pkg_owners:
                        continue
                    if not local_rel.get("package.xml"):
                        continue
                    pkg_release_version = (
                        release_version
                        if release_version is not None
                        else (str(local_rel["version"]) if local_rel.get("version") is not None else None)
                    )
                    pkg_xml = str(local_rel["package.xml"])
                    if ":{version}" in pkg_xml:
                        replacement = pkg_release_version.split("-")[0] if pkg_release_version else "0.0.0"
                        pkg_xml = pkg_xml.replace(":{version}", replacement)
                    try:
                        cp = parse_package_string(pkg_xml)
                    except (InvalidPackage, Exception) as exc:
                        logger.warning(
                            "Skipping invalid release package.xml for %s in %s: %s",
                            p_name,
                            effective_name,
                            exc,
                        )
                        continue

                    pkg_path = "" if len(rel_pkgs_for_count) <= 1 else p_name
                    rel_uri = str(rel_spec.get("url", uri)) if rel_spec else uri
                    rel_vcs = str(rel_spec.get("type", vcs_type)) if rel_spec else vcs_type
                    b_ref = _expand_release_tag(tag_tpl, p_name, pkg_release_version, version)
                    r_trunc = local_rel.get("truncation") if isinstance(local_rel.get("truncation"), dict) else {}
                    readme = _as_nonempty_str(local_rel.get("README.md"))
                    changelog = _as_nonempty_str(local_rel.get("CHANGELOG.rst"))
                    pkg_status_ov = status_per_pkg.get(cp.name) if isinstance(status_per_pkg.get(cp.name), dict) else {}

                    raw_pkg_items.append(
                        {
                            "cp": cp,
                            "repo_name": repo_name,
                            "pkg_path": pkg_path,
                            "readme": readme,
                            "readme_source": "release" if readme else None,
                            "readme_filename": None,
                            "readme_trunc": r_trunc.get("README.md") if readme else None,
                            "changelog": changelog,
                            "changelog_source": "release" if changelog else None,
                            "changelog_trunc": r_trunc.get("CHANGELOG.rst") if changelog else None,
                            "contributing": None,
                            "contributing_filename": None,
                            "contributing_trunc": None,
                            "launch_files": [],
                            "msg_files": [],
                            "srv_files": [],
                            "action_files": [],
                            "msg_definitions": {},
                            "srv_definitions": {},
                            "action_definitions": {},
                            "plugin_definitions": {},
                            "launch_summaries": {},
                            "uri": rel_uri,
                            "vcs_type": rel_vcs,
                            "browse_ref": b_ref,
                            "raw_ref": b_ref,
                            "released": True,
                            "release_version": pkg_release_version,
                            "repo_ref": None,
                            "repo_status": r_spec.get("status") if r_spec else None,
                            "stars": r_meta.get("stars"),
                            "tags": list(r_meta.get("tags") or []),
                            "repo_desc": r_meta.get("description"),
                            "last_commit_time": r_meta.get("last_commit_time"),
                            "package_status": pkg_status_ov.get("status"),
                            "package_status_description": pkg_status_ov.get("status_description"),
                        }
                    )
                    repo_to_pkg_names[repo_name].append(cp.name)

        repo_records[repo_name] = RepoRecord(
            distro=effective_name,
            name=repo_name,
            uri=uri,
            vcs_type=vcs_type,
            version=version,
            ref=ref,
            released=released,
            status=r_spec.get("status") if r_spec else None,
            status_description=r_spec.get("status_description") if r_spec else None,
            stars=r_meta.get("stars"),
            tags=list(r_meta.get("tags") or []),
            description=r_meta.get("description"),
            last_commit_time=r_meta.get("last_commit_time"),
            last_update_time=r_meta.get("last_update_time"),
            packages=sorted(set(repo_to_pkg_names[repo_name])),
            has_readme=repo_readme is not None,
            has_contributing=contrib_content is not None,
            failed_info=failed_info,
            release_failures=release_failures,
            browse_uri=repo_urls.repo_browse_uri,
            raw_uri=repo_urls.repo_raw_uri,
        )

    all_pkg_names: set[str] = {item["cp"].name for item in raw_pkg_items}
    parsed_packages: dict[str, PackageRecord] = {}
    sys_dep_dependants: dict[str, list[str]] = {}
    total_plugins = 0
    total_iface_defs = 0
    total_launch_summaries = 0

    for item in raw_pkg_items:
        cp = item["cp"]
        cp.evaluate_conditions(cond_ctx)
        p_name = cp.name

        def _active(dep_list: list[Any]) -> list[str]:
            return sorted({d.name for d in dep_list if getattr(d, "evaluated_condition", True)})

        by_tag = {
            "build_depend": _active(cp.build_depends),
            "build_export_depend": _active(cp.build_export_depends),
            "buildtool_depend": _active(cp.buildtool_depends),
            "buildtool_export_depend": _active(cp.buildtool_export_depends),
            "exec_depend": _active(cp.exec_depends),
            "doc_depend": _active(cp.doc_depends),
            "test_depend": _active(cp.test_depends),
        }
        all_deps = sorted({d for lst in by_tag.values() for d in lst})
        ros_deps = [d for d in all_deps if d in all_pkg_names]
        sys_deps = [d for d in all_deps if d not in all_pkg_names]
        for sdep in sys_deps:
            sys_dep_dependants.setdefault(sdep, []).append(p_name)

        deprecated_exports = [e for e in cp.exports if e.tagname == "deprecated"]
        is_deprecated = len(deprecated_exports) > 0
        deprecated_text = (deprecated_exports[0].content or "").strip() if is_deprecated else None

        plugins = [
            {"tag": str(e.tagname), "plugin": str(e.attributes["plugin"])}
            for e in cp.exports
            if "plugin" in e.attributes
        ]

        urls = synthesize_urls(
            item["uri"],
            item["vcs_type"],
            item["browse_ref"],
            item["raw_ref"],
            item["pkg_path"],
            effective_name,
            p_name,
            dist_type,
        )

        plugin_classes = parse_plugin_definitions(
            item["plugin_definitions"],
            pkg_browse_uri=urls.pkg_browse_uri,
            pkg_raw_uri=urls.pkg_raw_uri,
            is_standard_host=urls.is_standard_host,
            distro=effective_name,
            pkg_name=p_name,
        )
        total_plugins += len(plugin_classes)

        def _build_def_ifaces(kind: str, paths: list[str], defs_map: dict[str, Any]) -> list[InterfaceRecord]:
            nonlocal total_iface_defs
            entries: list[InterfaceRecord] = []
            for rel_p in paths:
                b_uri, r_uri = make_file_urls(
                    urls.pkg_browse_uri, urls.pkg_raw_uri, urls.is_standard_host, rel_p
                )
                defn = defs_map.get(rel_p)
                has_def = isinstance(defn, str)
                if has_def:
                    total_iface_defs += 1
                entries.append(
                    InterfaceRecord(
                        kind=kind,
                        name=short_iface_name(kind, rel_p),
                        path=rel_p,
                        browse_uri=b_uri,
                        raw_uri=r_uri,
                        definition=defn if has_def else None,
                        launch_summary=None,
                        has_definition=has_def,
                        has_summary=False,
                    )
                )
            return entries

        def _build_launch_ifaces(paths: list[str], summaries_map: dict[str, Any]) -> list[InterfaceRecord]:
            nonlocal total_launch_summaries
            entries: list[InterfaceRecord] = []
            for rel_p in paths:
                b_uri, r_uri = make_file_urls(
                    urls.pkg_browse_uri, urls.pkg_raw_uri, urls.is_standard_host, rel_p
                )
                summary = summaries_map.get(rel_p)
                has_sum = isinstance(summary, dict)
                if has_sum:
                    total_launch_summaries += 1
                raw_fmt = summary.get("format") if has_sum else None
                raw_args = summary.get("args") if has_sum else None
                raw_nodes = summary.get("nodes") if has_sum else None
                raw_includes = summary.get("includes") if has_sum else None
                entries.append(
                    InterfaceRecord(
                        kind="launch",
                        name=short_iface_name("launch", rel_p),
                        path=rel_p,
                        browse_uri=b_uri,
                        raw_uri=r_uri,
                        definition=None,
                        launch_summary=summary if has_sum else None,
                        has_definition=False,
                        has_summary=has_sum,
                        launch_format=raw_fmt if isinstance(raw_fmt, str) else None,
                        arg_count=len(raw_args) if isinstance(raw_args, list) else 0,
                        node_count=len(raw_nodes) if isinstance(raw_nodes, list) else 0,
                        include_count=len(raw_includes) if isinstance(raw_includes, list) else 0,
                    )
                )
            return entries

        interfaces = {
            "msg_files": _build_def_ifaces("msg", item["msg_files"], item["msg_definitions"]),
            "srv_files": _build_def_ifaces("srv", item["srv_files"], item["srv_definitions"]),
            "action_files": _build_def_ifaces("action", item["action_files"], item["action_definitions"]),
            "launch_files": _build_launch_ifaces(item["launch_files"], item["launch_summaries"]),
        }

        readme = item["readme"]
        readme_source = item["readme_source"]
        if readme:
            rm_fname = infer_doc_filename("readme", readme, readme_source, item["readme_filename"])
            rm_base_b = urls.repo_browse_uri if readme_source == "repo_root" else urls.pkg_browse_uri
            rm_base_r = urls.repo_raw_uri if readme_source == "repo_root" else urls.pkg_raw_uri
            readme_browse, readme_raw = make_file_urls(rm_base_b, rm_base_r, urls.is_standard_host, rm_fname)
        else:
            readme_browse, readme_raw = None, None
        rm_trunc, rm_kept, rm_total = _extract_truncation(item["readme_trunc"])

        changelog = item["changelog"]
        if changelog:
            chg_fname = infer_doc_filename("changelog", changelog, item["changelog_source"])
            changelog_browse, changelog_raw = make_file_urls(
                urls.pkg_browse_uri, urls.pkg_raw_uri, urls.is_standard_host, chg_fname
            )
        else:
            changelog_browse, changelog_raw = None, None
        chg_trunc, chg_kept, chg_total = _extract_truncation(item["changelog_trunc"])

        contributing = item["contributing"]
        if contributing:
            ctb_fname = infer_doc_filename("contributing", contributing, "repo_root", item["contributing_filename"])
            contrib_browse, contrib_raw = make_file_urls(
                urls.repo_browse_uri, urls.repo_raw_uri, urls.is_standard_host, ctb_fname
            )
        else:
            contrib_browse, contrib_raw = None, None
        ctb_trunc, ctb_kept, ctb_total = _extract_truncation(item["contributing_trunc"])

        parsed_packages[p_name] = PackageRecord(
            distro=effective_name,
            name=p_name,
            version=str(cp.version or ""),
            repo=item["repo_name"],
            package_path=item["pkg_path"],
            description=" ".join((cp.description or "").split()),
            build_type=str(cp.get_build_type() or "catkin"),
            licenses=[str(lic).strip() for lic in cp.licenses],
            maintainers=[
                {"name": str(m.name).strip(), "email": (str(m.email).strip() if m.email else None)}
                for m in cp.maintainers
            ],
            authors=[
                {"name": str(a.name).strip(), "email": (str(a.email).strip() if a.email else None)}
                for a in cp.authors
            ],
            urls=[
                {"type": str(u.type or "website").strip(), "url": str(u.url).strip()}
                for u in cp.urls
            ],
            deprecated=deprecated_text,
            is_deprecated=is_deprecated,
            released=bool(item["released"]),
            release_version=item["release_version"],
            release_failure=(
                repo_records[item["repo_name"]].release_failures.get(p_name)
                or all_release_failures_by_pkg.get(p_name)
            ),
            core_tier=None,
            plugins=plugins,
            plugin_classes=plugin_classes,
            deps_ros=ros_deps,
            deps_system=sys_deps,
            deps_by_tag=by_tag,
            dependants=[],
            dependants_count=0,
            interfaces=interfaces,
            readme=readme,
            readme_source=readme_source,
            readme_truncated=rm_trunc,
            readme_kept_lines=rm_kept,
            readme_total_lines=rm_total,
            readme_browse_uri=readme_browse,
            readme_raw_uri=readme_raw,
            changelog=changelog,
            changelog_source=item["changelog_source"],
            changelog_truncated=chg_trunc,
            changelog_kept_lines=chg_kept,
            changelog_total_lines=chg_total,
            changelog_browse_uri=changelog_browse,
            changelog_raw_uri=changelog_raw,
            contributing=contributing,
            contributing_truncated=ctb_trunc,
            contributing_kept_lines=ctb_kept,
            contributing_total_lines=ctb_total,
            contributing_browse_uri=contrib_browse,
            contributing_raw_uri=contrib_raw,
            docs_uri=urls.docs_uri,
            browse_uri=urls.pkg_browse_uri,
            raw_uri=urls.pkg_raw_uri,
            repo_uri=item["uri"],
            repo_vcs_type=item["vcs_type"],
            repo_version=item["browse_ref"],
            repo_ref=item["repo_ref"],
            repo_stars=item["stars"],
            repo_tags=item["tags"],
            repo_description=item["repo_desc"],
            repo_status=item["repo_status"],
            repo_last_commit_time=item["last_commit_time"],
            package_status=item["package_status"],
            package_status_description=item["package_status_description"],
        )

    # Reverse dependencies
    for p_name, pkg in parsed_packages.items():
        for dep in pkg.deps_ros:
            target = parsed_packages.get(dep)
            if target is not None:
                target.dependants.append(p_name)
    for pkg in parsed_packages.values():
        pkg.dependants.sort()
        pkg.dependants_count = len(pkg.dependants)

    # Core tier BFS in exact priority order (contract §3.7)
    for tier in CORE_TIERS:
        if tier not in parsed_packages:
            continue
        seen: set[str] = set()
        queue: deque[str] = deque([tier])
        while queue:
            cur = queue.popleft()
            if cur in seen or cur not in parsed_packages:
                continue
            seen.add(cur)
            if parsed_packages[cur].core_tier is None:
                parsed_packages[cur].core_tier = tier
            queue.extend(parsed_packages[cur].deps_ros)

    # Rosdep extraction (contract §3.6)
    has_rosdep = False
    rosdeps: dict[str, RosdepRecord] = {}
    if isinstance(rosdep_res, dict) and isinstance(rosdep_res.get("keys"), dict):
        has_rosdep = True
        for k, entry in sorted(rosdep_res["keys"].items()):
            if not isinstance(entry, dict):
                continue
            resolved_map = entry.get("resolved") if isinstance(entry.get("resolved"), dict) else {}
            raw_map = entry.get("raw") if isinstance(entry.get("raw"), dict) else None
            platforms, installers, desc, res_pkg_names = extract_rosdep_summary(resolved_map)
            deps_for_k = sorted(set(sys_dep_dependants.get(k, [])))
            rosdeps[str(k)] = RosdepRecord(
                distro=effective_name,
                key=str(k),
                description=desc,
                platforms=platforms,
                installers=installers,
                raw=raw_map,
                resolved=resolved_map,
                dependants=deps_for_k,
                dependants_count=len(deps_for_k),
                resolved_package_names=res_pkg_names,
            )

    return DistroData(
        name=effective_name,
        distribution_type=dist_type,
        distribution_status=dist_status,
        python_version=py_ver,
        release_platforms=release_platforms,
        config_summary=config_summary,
        last_updated=last_updated,
        packages=parsed_packages,
        repos=repo_records,
        failed_repo_count=failed_repo_count,
        release_failure_count=release_failure_count,
        has_rosdep=has_rosdep,
        rosdeps=rosdeps,
        plugin_count=total_plugins,
        interface_definition_count=total_iface_defs,
        launch_summary_count=total_launch_summaries,
    )
