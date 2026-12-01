"""V3 extended cache ingestion, source/release merging, package.xml parsing, and graph computation."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import logging
import re
from typing import Any

from catkin_pkg.package import InvalidPackage, parse_package_string

from rosdistro_mcp.config import infer_distribution_type, infer_python_version
from rosdistro_mcp.urls import (
    infer_doc_filename,
    make_file_urls,
    short_iface_name,
    synthesize_urls,
)

logger = logging.getLogger(__name__)

_TRUNCATED_RE = re.compile(r"^Truncated content at \d+ of \d+ lines$")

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


@dataclass(frozen=True)
class DistroMetadata:
    name: str
    distribution_type: str
    distribution_status: str | None = None
    python_version: int = 3


@dataclass
class InterfaceRecord:
    kind: str  # msg | srv | action | launch
    name: str
    path: str
    browse_uri: str
    raw_uri: str | None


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
    core_tier: str | None
    plugins: list[dict[str, str]]
    deps_ros: list[str]
    deps_system: list[str]
    deps_by_tag: dict[str, list[str]]
    dependants: list[str]
    dependants_count: int
    interfaces: dict[str, list[InterfaceRecord]]
    readme: str | None
    readme_source: str | None
    readme_truncated: bool
    readme_browse_uri: str | None
    readme_raw_uri: str | None
    changelog: str | None
    changelog_source: str | None
    changelog_truncated: bool
    changelog_browse_uri: str | None
    changelog_raw_uri: str | None
    contributing: str | None
    contributing_truncated: bool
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


def _is_truncated(text: str | None) -> bool:
    if not text:
        return False
    lines = text.rstrip().splitlines()
    if not lines:
        return False
    return bool(_TRUNCATED_RE.match(lines[-1]))


def _merge_distribution_file(dist_file: dict[str, Any] | list[Any]) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Merge repositories and release_platforms from object or array distribution_file."""
    entries = dist_file if isinstance(dist_file, list) else [dist_file]
    repositories: dict[str, Any] = {}
    release_platforms: dict[str, list[str]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        repos = entry.get("repositories")
        if isinstance(repos, dict):
            repositories.update(repos)
        plats = entry.get("release_platforms")
        if isinstance(plats, dict):
            for os_name, codenames in plats.items():
                if not isinstance(codenames, list):
                    continue
                existing = release_platforms.setdefault(str(os_name), [])
                for code in codenames:
                    c_str = str(code)
                    if c_str not in existing:
                        existing.append(c_str)
    return repositories, release_platforms


def _build_config_summary(config: dict[str, Any]) -> dict[str, Any]:
    def enabled_keys(section: Any) -> list[str]:
        if not isinstance(section, dict):
            return []
        return [
            str(k)
            for k, v in section.items()
            if isinstance(v, dict) and bool(v.get("enabled"))
        ]

    return {
        "fallback_src_to_doc": bool(config.get("fallback_src_to_doc", False)),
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


def ingest_distro_cache(
    distro_name: str,
    cache_data: dict[str, Any],
    *,
    meta: DistroMetadata | None = None,
    loaded_at: str,
) -> DistroData:
    """Ingest a schema-validated V3 extended cache dict into structured DistroData."""
    effective_name = distro_name or str(cache_data.get("name", ""))
    dist_type = infer_distribution_type(
        effective_name, meta.distribution_type if meta is not None else None
    )
    dist_status = meta.distribution_status if meta is not None else (
        "rolling" if effective_name == "rolling" else None
    )
    py_ver = infer_python_version(
        effective_name, meta.python_version if meta is not None else None
    )

    config = cache_data.get("config") or {}
    config_summary = _build_config_summary(config)
    repositories, release_platforms = _merge_distribution_file(cache_data["distribution_file"])
    rel_res: dict[str, Any] = cache_data.get("release_resources") or {}
    src_repos: dict[str, Any] = cache_data.get("source_repo_resources") or {}
    failed_repos: dict[str, Any] = cache_data.get("failed_source_repos") or {}

    # Compute distro last_updated = max _last_update_time across source_repo_resources
    update_times = [
        str(r_data["_last_update_time"])
        for r_data in src_repos.values()
        if isinstance(r_data, dict) and r_data.get("_last_update_time")
    ]
    last_updated = max(update_times) if update_times else loaded_at

    cond_ctx = {
        "ROS_DISTRO": effective_name,
        "ROS_VERSION": "1" if dist_type == "ros1" else "2",
        "ROS_PYTHON_VERSION": str(py_ver),
    }

    # First pass: collect raw package specs & parse package.xml so we know every package's
    # true <name> (even when source_repo_resources uses "" as dict key!) before partitioning deps.
    raw_pkg_items: list[dict[str, Any]] = []
    repo_records: dict[str, RepoRecord] = {}
    repo_to_pkg_names: dict[str, list[str]] = {}

    for repo_name in sorted(repositories.keys()):
        r_spec = repositories[repo_name]
        if not isinstance(r_spec, dict):
            continue
        src_spec = r_spec.get("source") if isinstance(r_spec.get("source"), dict) else None
        doc_spec = r_spec.get("doc") if isinstance(r_spec.get("doc"), dict) else None
        rel_spec = r_spec.get("release") if isinstance(r_spec.get("release"), dict) else None

        released = rel_spec is not None
        release_version: str | None = (
            str(rel_spec["version"]) if (rel_spec and rel_spec.get("version") is not None) else None
        )

        active_spec = src_spec or doc_spec or rel_spec
        uri = str(active_spec.get("url", "")) if active_spec else ""
        vcs_type = str(active_spec.get("type", "git")) if active_spec else "git"

        r_cache_raw = src_repos.get(repo_name)
        r_cache: dict[str, Any] = r_cache_raw if isinstance(r_cache_raw, dict) else {}
        ref: str | None = str(r_cache["_ref"]) if r_cache.get("_ref") is not None else None

        if src_spec or doc_spec:
            spec_ver = active_spec.get("version") if active_spec else None
            if spec_ver in (None, "HEAD", "REMOTE_HEAD") and ref:
                version = ref
            else:
                version = str(spec_ver or "HEAD")
        elif rel_spec:
            rel_pkgs_list = rel_spec.get("packages") or [repo_name]
            tag_tpl = (rel_spec.get("tags") or {}).get("release")
            version = _expand_release_tag(tag_tpl, str(rel_pkgs_list[0]), release_version, "HEAD")
        else:
            version = str(ref or "HEAD")

        repo_urls = synthesize_urls(
            uri, vcs_type, version, ref or version, "", effective_name, "", dist_type
        )
        status_per_pkg = r_spec.get("status_per_package") if isinstance(r_spec.get("status_per_package"), dict) else {}

        repo_to_pkg_names[repo_name] = []
        is_ignored = bool(r_cache.get("_ignored") or r_cache.get("_rosindex_ignore"))

        raw_src_pkgs = (
            {}
            if is_ignored
            else {
                k: v
                for k, v in r_cache.items()
                if not str(k).startswith("_") and isinstance(v, dict)
            }
        )

        if raw_src_pkgs:
            for p_key, p_data in sorted(raw_src_pkgs.items()):
                r_p = rel_res.get(p_key) if isinstance(rel_res.get(p_key), dict) else {}
                pkg_xml = p_data.get("package.xml") or r_p.get("package.xml")
                if not pkg_xml:
                    continue
                if ":{version}" in pkg_xml:
                    replacement = release_version.split("-")[0] if release_version else "0.0.0"
                    pkg_xml = pkg_xml.replace(":{version}", replacement)
                try:
                    cp = parse_package_string(pkg_xml)
                except (InvalidPackage, Exception) as exc:
                    logger.warning("Skipping invalid package.xml for %s/%s in %s: %s", repo_name, p_key, effective_name, exc)
                    continue

                p_name = cp.name
                # If source dict key differed from <name> (e.g. key == ""), also check release_resources[p_name]
                if not r_p and p_name != p_key and isinstance(rel_res.get(p_name), dict):
                    r_p = rel_res[p_name]

                pkg_path = str(p_data.get("package_path") or "")

                readme = p_data.get("README.md")
                readme_source: str | None = "package" if readme else None
                if not readme and r_p.get("README.md"):
                    readme = r_p["README.md"]
                    readme_source = "release"
                if not readme and pkg_path in ("", ".") and r_cache.get("_readme"):
                    readme = r_cache["_readme"]
                    readme_source = "repo_root"

                changelog = p_data.get("CHANGELOG.rst")
                changelog_source: str | None = "package" if changelog else None
                if not changelog and r_p.get("CHANGELOG.rst"):
                    changelog = r_p["CHANGELOG.rst"]
                    changelog_source = "release"

                contributing = r_cache.get("_contributing") or None
                pkg_status_ov = status_per_pkg.get(p_name) if isinstance(status_per_pkg.get(p_name), dict) else {}

                raw_pkg_items.append(
                    {
                        "cp": cp,
                        "repo_name": repo_name,
                        "pkg_path": pkg_path,
                        "readme": readme or None,
                        "readme_source": readme_source,
                        "changelog": changelog or None,
                        "changelog_source": changelog_source,
                        "contributing": contributing,
                        "launch_files": list(p_data.get("launch_files") or r_p.get("launch_files") or []),
                        "msg_files": list(p_data.get("msg_files") or r_p.get("msg_files") or []),
                        "srv_files": list(p_data.get("srv_files") or r_p.get("srv_files") or []),
                        "action_files": list(p_data.get("action_files") or r_p.get("action_files") or []),
                        "uri": uri,
                        "vcs_type": vcs_type,
                        "browse_ref": version,
                        "raw_ref": ref or version,
                        "released": released,
                        "release_version": release_version,
                        "repo_ref": ref,
                        "repo_status": r_spec.get("status"),
                        "stars": r_cache.get("_stars"),
                        "tags": list(r_cache.get("_tags") or []),
                        "repo_desc": r_cache.get("_description"),
                        "last_commit_time": r_cache.get("_last_commit_time"),
                        "package_status": pkg_status_ov.get("status"),
                        "package_status_description": pkg_status_ov.get("status_description"),
                    }
                )
                repo_to_pkg_names[repo_name].append(p_name)
        elif rel_spec is not None and not is_ignored:
            rel_pkgs = [str(p) for p in (rel_spec.get("packages") or [repo_name])]
            tag_tpl = (rel_spec.get("tags") or {}).get("release")
            for p_name in sorted(rel_pkgs):
                r_p = rel_res.get(p_name)
                if not isinstance(r_p, dict) or not r_p.get("package.xml"):
                    continue
                pkg_xml = str(r_p["package.xml"])
                if ":{version}" in pkg_xml:
                    replacement = release_version.split("-")[0] if release_version else "0.0.0"
                    pkg_xml = pkg_xml.replace(":{version}", replacement)
                try:
                    cp = parse_package_string(pkg_xml)
                except (InvalidPackage, Exception) as exc:
                    logger.warning("Skipping invalid release package.xml for %s in %s: %s", p_name, effective_name, exc)
                    continue

                pkg_path = "" if len(rel_pkgs) == 1 else p_name
                b_ref = _expand_release_tag(tag_tpl, p_name, release_version, version)
                readme = r_p.get("README.md") or None
                changelog = r_p.get("CHANGELOG.rst") or None
                pkg_status_ov = status_per_pkg.get(cp.name) if isinstance(status_per_pkg.get(cp.name), dict) else {}

                raw_pkg_items.append(
                    {
                        "cp": cp,
                        "repo_name": repo_name,
                        "pkg_path": pkg_path,
                        "readme": readme,
                        "readme_source": "release" if readme else None,
                        "changelog": changelog,
                        "changelog_source": "release" if changelog else None,
                        "contributing": None,
                        "launch_files": list(r_p.get("launch_files") or []),
                        "msg_files": list(r_p.get("msg_files") or []),
                        "srv_files": list(r_p.get("srv_files") or []),
                        "action_files": list(r_p.get("action_files") or []),
                        "uri": uri,
                        "vcs_type": vcs_type,
                        "browse_ref": b_ref,
                        "raw_ref": b_ref,
                        "released": True,
                        "release_version": release_version,
                        "repo_ref": None,
                        "repo_status": r_spec.get("status"),
                        "stars": r_cache.get("_stars"),
                        "tags": list(r_cache.get("_tags") or []),
                        "repo_desc": r_cache.get("_description"),
                        "last_commit_time": r_cache.get("_last_commit_time"),
                        "package_status": pkg_status_ov.get("status"),
                        "package_status_description": pkg_status_ov.get("status_description"),
                    }
                )
                repo_to_pkg_names[repo_name].append(cp.name)

        failed_info_raw = failed_repos.get(repo_name)
        failed_info = dict(failed_info_raw) if isinstance(failed_info_raw, dict) else None

        repo_records[repo_name] = RepoRecord(
            distro=effective_name,
            name=repo_name,
            uri=uri,
            vcs_type=vcs_type,
            version=version,
            ref=ref,
            released=released,
            status=r_spec.get("status"),
            status_description=r_spec.get("status_description"),
            stars=r_cache.get("_stars"),
            tags=list(r_cache.get("_tags") or []),
            description=r_cache.get("_description"),
            last_commit_time=r_cache.get("_last_commit_time"),
            last_update_time=r_cache.get("_last_update_time"),
            packages=sorted(set(repo_to_pkg_names[repo_name])),
            has_readme=bool(r_cache.get("_readme")),
            has_contributing=bool(r_cache.get("_contributing")),
            failed_info=failed_info,
            browse_uri=repo_urls.repo_browse_uri,
            raw_uri=repo_urls.repo_raw_uri,
        )

    # Also include any repos present ONLY in failed_source_repos (contract §4.8)
    for repo_name, fail_entry in sorted(failed_repos.items()):
        if repo_name in repo_records or not isinstance(fail_entry, dict):
            continue
        f_uri = str(fail_entry.get("url", ""))
        f_ver = str(fail_entry.get("version") or "HEAD")
        f_urls = synthesize_urls(f_uri, "git", f_ver, f_ver, "", effective_name, "", dist_type)
        repo_records[repo_name] = RepoRecord(
            distro=effective_name,
            name=repo_name,
            uri=f_uri,
            vcs_type="git",
            version=f_ver,
            ref=None,
            released=False,
            status=None,
            status_description=None,
            stars=None,
            tags=[],
            description=None,
            last_commit_time=None,
            last_update_time=None,
            packages=[],
            has_readme=False,
            has_contributing=False,
            failed_info=dict(fail_entry),
            browse_uri=f_urls.repo_browse_uri,
            raw_uri=f_urls.repo_raw_uri,
        )

    # Second pass: evaluate conditions, partition ROS vs system deps, synthesize URLs
    all_pkg_names: set[str] = {item["cp"].name for item in raw_pkg_items}
    parsed_packages: dict[str, PackageRecord] = {}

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

        def _build_ifaces(kind: str, paths: list[str]) -> list[InterfaceRecord]:
            entries: list[InterfaceRecord] = []
            for rel_p in paths:
                b_uri, r_uri = make_file_urls(
                    urls.pkg_browse_uri, urls.pkg_raw_uri, urls.is_standard_host, rel_p
                )
                entries.append(
                    InterfaceRecord(
                        kind=kind,
                        name=short_iface_name(kind, rel_p),
                        path=rel_p,
                        browse_uri=b_uri,
                        raw_uri=r_uri,
                    )
                )
            return entries

        interfaces = {
            "msg_files": _build_ifaces("msg", item["msg_files"]),
            "srv_files": _build_ifaces("srv", item["srv_files"]),
            "action_files": _build_ifaces("action", item["action_files"]),
            "launch_files": _build_ifaces("launch", item["launch_files"]),
        }

        # Synthesize doc URLs (contract §3.4)
        readme = item["readme"]
        readme_source = item["readme_source"]
        if readme:
            rm_fname = infer_doc_filename("readme", readme, readme_source)
            rm_base_b = urls.repo_browse_uri if readme_source == "repo_root" else urls.pkg_browse_uri
            rm_base_r = urls.repo_raw_uri if readme_source == "repo_root" else urls.pkg_raw_uri
            readme_browse, readme_raw = make_file_urls(rm_base_b, rm_base_r, urls.is_standard_host, rm_fname)
        else:
            readme_browse, readme_raw = None, None

        changelog = item["changelog"]
        if changelog:
            chg_fname = infer_doc_filename("changelog", changelog, item["changelog_source"])
            changelog_browse, changelog_raw = make_file_urls(
                urls.pkg_browse_uri, urls.pkg_raw_uri, urls.is_standard_host, chg_fname
            )
        else:
            changelog_browse, changelog_raw = None, None

        contributing = item["contributing"]
        if contributing:
            ctb_fname = infer_doc_filename("contributing", contributing, "repo_root")
            contrib_browse, contrib_raw = make_file_urls(
                urls.repo_browse_uri, urls.repo_raw_uri, urls.is_standard_host, ctb_fname
            )
        else:
            contrib_browse, contrib_raw = None, None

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
            core_tier=None,
            plugins=plugins,
            deps_ros=ros_deps,
            deps_system=sys_deps,
            deps_by_tag=by_tag,
            dependants=[],
            dependants_count=0,
            interfaces=interfaces,
            readme=readme,
            readme_source=readme_source,
            readme_truncated=_is_truncated(readme),
            readme_browse_uri=readme_browse,
            readme_raw_uri=readme_raw,
            changelog=changelog,
            changelog_source=item["changelog_source"],
            changelog_truncated=_is_truncated(changelog),
            changelog_browse_uri=changelog_browse,
            changelog_raw_uri=changelog_raw,
            contributing=contributing,
            contributing_truncated=_is_truncated(contributing),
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

    # Third pass: reverse dependencies
    for p_name, pkg in parsed_packages.items():
        for dep in pkg.deps_ros:
            target = parsed_packages.get(dep)
            if target is not None:
                target.dependants.append(p_name)
    for pkg in parsed_packages.values():
        pkg.dependants.sort()
        pkg.dependants_count = len(pkg.dependants)

    # Fourth pass: core_tier BFS in exact priority order (contract §3.3)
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
        failed_repo_count=len(failed_repos),
    )
