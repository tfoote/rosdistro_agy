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

"""SQLite + FTS5 index compiler and thread-safe read-only query store (Format 3 / 13-tool contract)."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any, Sequence

from rosdistro_mcp.config import resolve_default_distro
from rosdistro_mcp.ingestion import (
    DEP_ROLES,
    DistroData,
    filter_rosdep_resolved,
    matches_rosdep_os_filter,
)
from rosdistro_mcp.scoring import (
    InterfaceScoreFeatures,
    PackageScoreFeatures,
    PluginScoreFeatures,
    RepoScoreFeatures,
    RosQualityScorer,
    RosdepScoreFeatures,
    SearchScorer,
    parse_iso_timestamp,
)
from rosdistro_mcp.tokenizer import build_fts_queries, tokenize_for_index

INDEX_SCHEMA_VERSION = "3"
README_INDEX_MAX_CHARS = 8000
IFACE_PKG_INDEX_MAX_CHARS = 16000
IFACE_DEF_INDEX_MAX_CHARS = 8000

VALID_DIRECTIONS = frozenset({"forward", "reverse", "both"})
VALID_INTERFACE_KINDS = frozenset({"msg", "srv", "action", "launch"})


class QueryError(Exception):
    """Base domain error raised by SQLiteQueryStore."""

    code: str = "ERROR"


class NotFoundError(QueryError):
    code = "NOT_FOUND"


class InvalidArgumentError(QueryError):
    code = "INVALID_ARGUMENT"


def _launch_summary_to_search_text(summary: dict[str, Any] | None) -> str:
    if not isinstance(summary, dict):
        return ""
    parts: list[str] = []
    desc = summary.get("description")
    if isinstance(desc, str) and desc:
        parts.append(desc)
    raw_args = summary.get("args")
    if isinstance(raw_args, list):
        for arg in raw_args:
            if not isinstance(arg, dict):
                continue
            for k in ("name", "default", "description"):
                v = arg.get(k)
                if isinstance(v, str) and v:
                    parts.append(v)
            raw_choices = arg.get("choices")
            if isinstance(raw_choices, list):
                for ch in raw_choices:
                    if isinstance(ch, str) and ch:
                        parts.append(ch)
    raw_nodes = summary.get("nodes")
    if isinstance(raw_nodes, list):
        for node in raw_nodes:
            if not isinstance(node, dict):
                continue
            for k in ("package", "executable", "plugin", "name"):
                v = node.get(k)
                if isinstance(v, str) and v:
                    parts.append(v)
    raw_includes = summary.get("includes")
    if isinstance(raw_includes, list):
        for inc in raw_includes:
            if isinstance(inc, str) and inc:
                parts.append(inc)
    return " ".join(parts)


_DDL = """
CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE distros (
    name TEXT PRIMARY KEY,
    distribution_type TEXT NOT NULL,
    distribution_status TEXT,
    python_version INTEGER NOT NULL,
    package_count INTEGER NOT NULL,
    repo_count INTEGER NOT NULL,
    failed_repo_count INTEGER NOT NULL,
    release_failure_count INTEGER NOT NULL,
    has_rosdep INTEGER NOT NULL,
    rosdep_key_count INTEGER NOT NULL,
    plugin_count INTEGER NOT NULL,
    interface_definition_count INTEGER NOT NULL,
    launch_summary_count INTEGER NOT NULL,
    release_platforms_json TEXT NOT NULL,
    config_summary_json TEXT NOT NULL,
    last_updated TEXT NOT NULL
);

CREATE TABLE repos (
    id INTEGER PRIMARY KEY,
    distro TEXT NOT NULL,
    name TEXT NOT NULL,
    uri TEXT NOT NULL,
    vcs_type TEXT NOT NULL,
    version TEXT NOT NULL,
    ref TEXT,
    released INTEGER NOT NULL,
    status TEXT,
    status_description TEXT,
    stars INTEGER,
    tags_json TEXT NOT NULL,
    description TEXT,
    last_commit_time TEXT,
    last_update_time TEXT,
    packages_json TEXT NOT NULL,
    packages_count INTEGER NOT NULL,
    has_readme INTEGER NOT NULL,
    has_contributing INTEGER NOT NULL,
    failed INTEGER NOT NULL,
    failed_info_json TEXT,
    release_failure_count INTEGER NOT NULL,
    release_failures_json TEXT NOT NULL,
    browse_uri TEXT NOT NULL,
    raw_uri TEXT,
    UNIQUE(distro, name)
);

CREATE INDEX idx_repos_distro_name ON repos(distro, name);
CREATE INDEX idx_repos_distro_released ON repos(distro, released);

CREATE TABLE repo_tags (
    repo_id INTEGER NOT NULL,
    tag_lower TEXT NOT NULL
);
CREATE INDEX idx_repo_tags_lookup ON repo_tags(tag_lower, repo_id);

CREATE TABLE packages (
    id INTEGER PRIMARY KEY,
    distro TEXT NOT NULL,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    repo TEXT NOT NULL,
    package_path TEXT NOT NULL,
    description TEXT NOT NULL,
    build_type TEXT NOT NULL,
    licenses_json TEXT NOT NULL,
    maintainers_json TEXT NOT NULL,
    authors_json TEXT NOT NULL,
    urls_json TEXT NOT NULL,
    deprecated TEXT,
    is_deprecated INTEGER NOT NULL,
    released INTEGER NOT NULL,
    release_version TEXT,
    release_failure_json TEXT,
    core_tier TEXT,
    plugins_json TEXT NOT NULL,
    plugin_classes_json TEXT NOT NULL,
    plugin_count INTEGER NOT NULL,
    deps_ros_json TEXT NOT NULL,
    deps_system_json TEXT NOT NULL,
    deps_by_tag_json TEXT NOT NULL,
    dependants_json TEXT NOT NULL,
    dependants_count INTEGER NOT NULL,
    interfaces_json TEXT NOT NULL,
    msg_count INTEGER NOT NULL,
    srv_count INTEGER NOT NULL,
    action_count INTEGER NOT NULL,
    launch_count INTEGER NOT NULL,
    has_readme INTEGER NOT NULL,
    readme_source TEXT,
    readme_truncated INTEGER NOT NULL,
    readme_kept_lines INTEGER,
    readme_total_lines INTEGER,
    readme_browse_uri TEXT,
    readme_raw_uri TEXT,
    has_changelog INTEGER NOT NULL,
    changelog_source TEXT,
    changelog_truncated INTEGER NOT NULL,
    changelog_kept_lines INTEGER,
    changelog_total_lines INTEGER,
    changelog_browse_uri TEXT,
    changelog_raw_uri TEXT,
    has_contributing INTEGER NOT NULL,
    contributing_truncated INTEGER NOT NULL,
    contributing_kept_lines INTEGER,
    contributing_total_lines INTEGER,
    contributing_browse_uri TEXT,
    contributing_raw_uri TEXT,
    docs_uri TEXT NOT NULL,
    browse_uri TEXT NOT NULL,
    raw_uri TEXT,
    repo_uri TEXT NOT NULL,
    repo_vcs_type TEXT NOT NULL,
    repo_version TEXT NOT NULL,
    repo_ref TEXT,
    repo_stars INTEGER,
    repo_tags_json TEXT NOT NULL,
    repo_description TEXT,
    repo_status TEXT,
    repo_last_commit_time TEXT,
    UNIQUE(distro, name)
);

CREATE INDEX idx_packages_distro_name ON packages(distro, name);
CREATE INDEX idx_packages_name ON packages(name);
CREATE INDEX idx_packages_distro_repo ON packages(distro, repo);
CREATE INDEX idx_packages_distro_build_type ON packages(distro, build_type COLLATE NOCASE);
CREATE INDEX idx_packages_distro_core_tier ON packages(distro, core_tier COLLATE NOCASE);

CREATE TABLE package_docs (
    pkg_id INTEGER PRIMARY KEY,
    readme TEXT,
    changelog TEXT,
    contributing TEXT
);

CREATE TABLE package_tags (
    pkg_id INTEGER NOT NULL,
    tag_lower TEXT NOT NULL
);
CREATE INDEX idx_package_tags_lookup ON package_tags(tag_lower, pkg_id);

CREATE TABLE interfaces (
    id INTEGER PRIMARY KEY,
    distro TEXT NOT NULL,
    pkg_id INTEGER NOT NULL,
    package TEXT NOT NULL,
    repo TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    browse_uri TEXT NOT NULL,
    raw_uri TEXT,
    has_definition INTEGER NOT NULL,
    has_summary INTEGER NOT NULL,
    launch_format TEXT,
    arg_count INTEGER NOT NULL,
    node_count INTEGER NOT NULL,
    include_count INTEGER NOT NULL,
    UNIQUE(distro, package, path)
);
CREATE INDEX idx_interfaces_distro_kind ON interfaces(distro, kind);
CREATE INDEX idx_interfaces_pkg_id ON interfaces(pkg_id);
CREATE INDEX idx_interfaces_resource_lookup ON interfaces(distro, package, kind, name);

CREATE TABLE interface_contents (
    iface_id INTEGER PRIMARY KEY,
    definition TEXT,
    launch_summary_json TEXT
);

CREATE TABLE plugin_classes (
    id INTEGER PRIMARY KEY,
    distro TEXT NOT NULL,
    pkg_id INTEGER NOT NULL,
    package TEXT NOT NULL,
    repo TEXT NOT NULL,
    xml_path TEXT NOT NULL,
    library_path TEXT,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    base_class_type TEXT NOT NULL,
    description TEXT NOT NULL,
    browse_uri TEXT NOT NULL,
    raw_uri TEXT
);
CREATE INDEX idx_plugin_classes_distro_pkg ON plugin_classes(distro, package);
CREATE INDEX idx_plugin_classes_distro_base ON plugin_classes(distro, base_class_type COLLATE NOCASE);

CREATE TABLE rosdeps (
    id INTEGER PRIMARY KEY,
    distro TEXT NOT NULL,
    key TEXT NOT NULL,
    description TEXT,
    platforms_json TEXT NOT NULL,
    installers_json TEXT NOT NULL,
    dependants_json TEXT NOT NULL,
    dependants_count INTEGER NOT NULL,
    resolved_json TEXT NOT NULL,
    UNIQUE(distro, key)
);
CREATE INDEX idx_rosdeps_distro_key ON rosdeps(distro, key);
CREATE INDEX idx_rosdeps_distro_depcount ON rosdeps(distro, dependants_count);

CREATE TABLE rosdep_raw (
    rosdep_id INTEGER PRIMARY KEY,
    raw_json TEXT
);

CREATE TABLE rosdep_installers (
    rosdep_id INTEGER NOT NULL,
    installer_lower TEXT NOT NULL
);
CREATE INDEX idx_rosdep_installers_lookup ON rosdep_installers(installer_lower, rosdep_id);

CREATE VIRTUAL TABLE packages_fts USING fts5(
    distro UNINDEXED,
    name_tokens,
    repo_tokens,
    tags_tokens,
    interfaces_tokens,
    description_tokens,
    readme_tokens,
    people_tokens,
    plugins_tokens,
    tokenize='porter unicode61'
);

CREATE VIRTUAL TABLE repos_fts USING fts5(
    distro UNINDEXED,
    name_tokens,
    tags_tokens,
    description_tokens,
    packages_tokens,
    tokenize='porter unicode61'
);

CREATE VIRTUAL TABLE interfaces_fts USING fts5(
    distro UNINDEXED,
    kind UNINDEXED,
    name_tokens,
    path_tokens,
    package_tokens,
    content_tokens,
    tokenize='porter unicode61'
);

CREATE VIRTUAL TABLE plugins_fts USING fts5(
    distro UNINDEXED,
    name_tokens,
    type_tokens,
    base_class_tokens,
    description_tokens,
    package_tokens,
    path_tokens,
    tokenize='porter unicode61'
);

CREATE VIRTUAL TABLE rosdeps_fts USING fts5(
    distro UNINDEXED,
    key_tokens,
    description_tokens,
    packages_tokens,
    dependants_tokens,
    tokenize='porter unicode61'
);
"""


def resolve_prebuilt_db_path(target: Path, *, for_write: bool = False) -> Path:
    """Resolve --prebuilt-path whether it points to a single file or a directory containing index.db."""
    if for_write:
        if target.exists() and target.is_dir():
            return target / "index.db"
        return target
    if target.is_dir():
        return target / "index.db"
    return target


def compile_sqlite_index(
    distros: Sequence[DistroData],
    output_path: Path,
    *,
    built_at: str,
) -> Path:
    """Compile ingested DistroData records into a single self-contained SQLite + FTS5 DB atomically."""
    db_path = resolve_prebuilt_db_path(output_path, for_write=True)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = db_path.with_name(f".{db_path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    if tmp_path.exists():
        tmp_path.unlink()

    conn = sqlite3.connect(str(tmp_path))
    try:
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA journal_mode = MEMORY")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.executescript(_DDL)

        ordered_distros = sorted(distros, key=lambda d: d.name)
        distro_names = [d.name for d in ordered_distros]
        default_distro = resolve_default_distro(distro_names) or ""

        commit_times: list[str] = []
        for d in ordered_distros:
            for r in d.repos.values():
                if r.last_commit_time:
                    commit_times.append(r.last_commit_time)
        reference_time = max(commit_times) if commit_times else built_at

        conn.executemany(
            "INSERT INTO meta (key, value) VALUES (?, ?)",
            [
                ("schema_version", INDEX_SCHEMA_VERSION),
                ("built_at", built_at),
                ("default_distro", default_distro),
                ("reference_time", reference_time),
            ],
        )

        distro_rows: list[tuple[Any, ...]] = []
        repo_rows: list[tuple[Any, ...]] = []
        repo_tag_rows: list[tuple[int, str]] = []
        repo_fts_rows: list[tuple[Any, ...]] = []

        pkg_rows: list[tuple[Any, ...]] = []
        pkg_doc_rows: list[tuple[Any, ...]] = []
        pkg_tag_rows: list[tuple[int, str]] = []
        pkg_fts_rows: list[tuple[Any, ...]] = []

        iface_rows: list[tuple[Any, ...]] = []
        iface_content_rows: list[tuple[Any, ...]] = []
        iface_fts_rows: list[tuple[Any, ...]] = []

        plugin_rows: list[tuple[Any, ...]] = []
        plugin_fts_rows: list[tuple[Any, ...]] = []

        rosdep_rows: list[tuple[Any, ...]] = []
        rosdep_raw_rows: list[tuple[Any, ...]] = []
        rosdep_inst_rows: list[tuple[int, str]] = []
        rosdep_fts_rows: list[tuple[Any, ...]] = []

        repo_id = 0
        pkg_id = 0
        iface_id = 0
        plugin_id = 0
        rosdep_id = 0

        for d in ordered_distros:
            distro_rows.append(
                (
                    d.name,
                    d.distribution_type,
                    d.distribution_status,
                    d.python_version,
                    len(d.packages),
                    len(d.repos),
                    d.failed_repo_count,
                    d.release_failure_count,
                    1 if d.has_rosdep else 0,
                    len(d.rosdeps),
                    d.plugin_count,
                    d.interface_definition_count,
                    d.launch_summary_count,
                    json.dumps(d.release_platforms, separators=(",", ":")),
                    json.dumps(d.config_summary, separators=(",", ":")),
                    d.last_updated,
                )
            )

            for r in sorted(d.repos.values(), key=lambda x: x.name):
                repo_id += 1
                repo_rows.append(
                    (
                        repo_id,
                        d.name,
                        r.name,
                        r.uri,
                        r.vcs_type,
                        r.version,
                        r.ref,
                        1 if r.released else 0,
                        r.status,
                        r.status_description,
                        r.stars,
                        json.dumps(r.tags, separators=(",", ":")),
                        r.description,
                        r.last_commit_time,
                        r.last_update_time,
                        json.dumps(r.packages, separators=(",", ":")),
                        len(r.packages),
                        1 if r.has_readme else 0,
                        1 if r.has_contributing else 0,
                        1 if r.failed_info is not None else 0,
                        json.dumps(r.failed_info, separators=(",", ":")) if r.failed_info is not None else None,
                        len(r.release_failures),
                        json.dumps(r.release_failures, separators=(",", ":")),
                        r.browse_uri,
                        r.raw_uri,
                    )
                )
                for tag in r.tags:
                    repo_tag_rows.append((repo_id, tag.lower()))
                repo_fts_rows.append(
                    (
                        repo_id,
                        d.name,
                        tokenize_for_index(r.name),
                        tokenize_for_index(" ".join(r.tags)),
                        tokenize_for_index(r.description),
                        tokenize_for_index(" ".join(r.packages)),
                    )
                )

            for p in sorted(d.packages.values(), key=lambda x: x.name):
                pkg_id += 1
                ifaces_serialized = {
                    "msg_files": [
                        {
                            "path": i.path,
                            "name": i.name,
                            "browse_uri": i.browse_uri,
                            "raw_uri": i.raw_uri,
                            "has_definition": i.has_definition,
                        }
                        for i in p.interfaces["msg_files"]
                    ],
                    "srv_files": [
                        {
                            "path": i.path,
                            "name": i.name,
                            "browse_uri": i.browse_uri,
                            "raw_uri": i.raw_uri,
                            "has_definition": i.has_definition,
                        }
                        for i in p.interfaces["srv_files"]
                    ],
                    "action_files": [
                        {
                            "path": i.path,
                            "name": i.name,
                            "browse_uri": i.browse_uri,
                            "raw_uri": i.raw_uri,
                            "has_definition": i.has_definition,
                        }
                        for i in p.interfaces["action_files"]
                    ],
                    "launch_files": [
                        {
                            "path": i.path,
                            "name": i.name,
                            "browse_uri": i.browse_uri,
                            "raw_uri": i.raw_uri,
                            "has_summary": i.has_summary,
                            "format": i.launch_format,
                            "arg_count": i.arg_count,
                            "node_count": i.node_count,
                            "include_count": i.include_count,
                        }
                        for i in p.interfaces["launch_files"]
                    ],
                }
                plugin_classes_serialized = [
                    {
                        "xml_path": pc.xml_path,
                        "library_path": pc.library_path,
                        "name": pc.name,
                        "type": pc.plugin_type,
                        "base_class_type": pc.base_class_type,
                        "description": pc.description,
                    }
                    for pc in p.plugin_classes
                ]

                msg_count = len(p.interfaces["msg_files"])
                srv_count = len(p.interfaces["srv_files"])
                action_count = len(p.interfaces["action_files"])
                launch_count = len(p.interfaces["launch_files"])
                pkg_plugin_count = len(p.plugin_classes)

                pkg_rows.append(
                    (
                        pkg_id,
                        d.name,
                        p.name,
                        p.version,
                        p.repo,
                        p.package_path,
                        p.description,
                        p.build_type,
                        json.dumps(p.licenses, separators=(",", ":")),
                        json.dumps(p.maintainers, separators=(",", ":")),
                        json.dumps(p.authors, separators=(",", ":")),
                        json.dumps(p.urls, separators=(",", ":")),
                        p.deprecated,
                        1 if p.is_deprecated else 0,
                        1 if p.released else 0,
                        p.release_version,
                        json.dumps(p.release_failure, separators=(",", ":")) if p.release_failure is not None else None,
                        p.core_tier,
                        json.dumps(p.plugins, separators=(",", ":")),
                        json.dumps(plugin_classes_serialized, separators=(",", ":")),
                        pkg_plugin_count,
                        json.dumps(p.deps_ros, separators=(",", ":")),
                        json.dumps(p.deps_system, separators=(",", ":")),
                        json.dumps(p.deps_by_tag, separators=(",", ":")),
                        json.dumps(p.dependants, separators=(",", ":")),
                        p.dependants_count,
                        json.dumps(ifaces_serialized, separators=(",", ":")),
                        msg_count,
                        srv_count,
                        action_count,
                        launch_count,
                        1 if p.readme else 0,
                        p.readme_source,
                        1 if p.readme_truncated else 0,
                        p.readme_kept_lines,
                        p.readme_total_lines,
                        p.readme_browse_uri,
                        p.readme_raw_uri,
                        1 if p.changelog else 0,
                        p.changelog_source,
                        1 if p.changelog_truncated else 0,
                        p.changelog_kept_lines,
                        p.changelog_total_lines,
                        p.changelog_browse_uri,
                        p.changelog_raw_uri,
                        1 if p.contributing else 0,
                        1 if p.contributing_truncated else 0,
                        p.contributing_kept_lines,
                        p.contributing_total_lines,
                        p.contributing_browse_uri,
                        p.contributing_raw_uri,
                        p.docs_uri,
                        p.browse_uri,
                        p.raw_uri,
                        p.repo_uri,
                        p.repo_vcs_type,
                        p.repo_version,
                        p.repo_ref,
                        p.repo_stars,
                        json.dumps(p.repo_tags, separators=(",", ":")),
                        p.repo_description,
                        p.repo_status,
                        p.repo_last_commit_time,
                    )
                )

                if p.readme or p.changelog or p.contributing:
                    pkg_doc_rows.append((pkg_id, p.readme, p.changelog, p.contributing))

                for tag in p.repo_tags:
                    pkg_tag_rows.append((pkg_id, tag.lower()))

                pkg_iface_text_parts: list[str] = []
                for field_key in ("msg_files", "srv_files", "action_files", "launch_files"):
                    for iface in p.interfaces[field_key]:
                        iface_id += 1
                        pkg_iface_text_parts.append(iface.name)

                        content_text = ""
                        if iface.definition is not None:
                            content_text = iface.definition
                            pkg_iface_text_parts.append(iface.definition[:2000])
                        elif iface.launch_summary is not None:
                            content_text = _launch_summary_to_search_text(iface.launch_summary)
                            if content_text:
                                pkg_iface_text_parts.append(content_text[:2000])

                        iface_rows.append(
                            (
                                iface_id,
                                d.name,
                                pkg_id,
                                p.name,
                                p.repo,
                                iface.kind,
                                iface.name,
                                iface.path,
                                iface.browse_uri,
                                iface.raw_uri,
                                1 if iface.has_definition else 0,
                                1 if iface.has_summary else 0,
                                iface.launch_format,
                                iface.arg_count,
                                iface.node_count,
                                iface.include_count,
                            )
                        )
                        if iface.has_definition or iface.has_summary:
                            iface_content_rows.append(
                                (
                                    iface_id,
                                    iface.definition,
                                    json.dumps(iface.launch_summary, separators=(",", ":"))
                                    if iface.launch_summary is not None
                                    else None,
                                )
                            )
                        iface_fts_rows.append(
                            (
                                iface_id,
                                d.name,
                                iface.kind,
                                tokenize_for_index(iface.name),
                                tokenize_for_index(iface.path),
                                tokenize_for_index(p.name),
                                tokenize_for_index(content_text, max_chars=IFACE_DEF_INDEX_MAX_CHARS),
                            )
                        )

                plugin_text_parts = [
                    f"{pl.get('tag', '')} {pl.get('plugin', '')}" for pl in p.plugins
                ]
                for pc in p.plugin_classes:
                    plugin_id += 1
                    plugin_rows.append(
                        (
                            plugin_id,
                            d.name,
                            pkg_id,
                            p.name,
                            p.repo,
                            pc.xml_path,
                            pc.library_path,
                            pc.name,
                            pc.plugin_type,
                            pc.base_class_type,
                            pc.description,
                            pc.browse_uri,
                            pc.raw_uri,
                        )
                    )
                    plugin_fts_rows.append(
                        (
                            plugin_id,
                            d.name,
                            tokenize_for_index(pc.name),
                            tokenize_for_index(pc.plugin_type),
                            tokenize_for_index(pc.base_class_type),
                            tokenize_for_index(pc.description),
                            tokenize_for_index(p.name),
                            tokenize_for_index(f"{pc.xml_path} {pc.library_path or ''}"),
                        )
                    )
                    plugin_text_parts.append(
                        f"{pc.name} {pc.plugin_type} {pc.base_class_type} {pc.description}"
                    )

                people_text = " ".join(
                    [m["name"] for m in p.maintainers if m.get("name")]
                    + [a["name"] for a in p.authors if a.get("name")]
                )
                desc_combined = p.description
                if p.repo_description:
                    desc_combined = f"{desc_combined} {p.repo_description}"

                pkg_fts_rows.append(
                    (
                        pkg_id,
                        d.name,
                        tokenize_for_index(p.name),
                        tokenize_for_index(p.repo),
                        tokenize_for_index(" ".join(p.repo_tags)),
                        tokenize_for_index(" ".join(pkg_iface_text_parts), max_chars=IFACE_PKG_INDEX_MAX_CHARS),
                        tokenize_for_index(desc_combined),
                        tokenize_for_index(p.readme, max_chars=README_INDEX_MAX_CHARS),
                        tokenize_for_index(people_text),
                        tokenize_for_index(" ".join(plugin_text_parts)),
                    )
                )

            for rd in sorted(d.rosdeps.values(), key=lambda x: x.key):
                rosdep_id += 1
                rosdep_rows.append(
                    (
                        rosdep_id,
                        d.name,
                        rd.key,
                        rd.description,
                        json.dumps(rd.platforms, separators=(",", ":")),
                        json.dumps(rd.installers, separators=(",", ":")),
                        json.dumps(rd.dependants, separators=(",", ":")),
                        rd.dependants_count,
                        json.dumps(rd.resolved, separators=(",", ":")),
                    )
                )
                if rd.raw is not None:
                    rosdep_raw_rows.append((rosdep_id, json.dumps(rd.raw, separators=(",", ":"))))
                for inst in rd.installers:
                    rosdep_inst_rows.append((rosdep_id, inst.lower()))
                rosdep_fts_rows.append(
                    (
                        rosdep_id,
                        d.name,
                        tokenize_for_index(rd.key),
                        tokenize_for_index(rd.description),
                        tokenize_for_index(" ".join(rd.resolved_package_names)),
                        tokenize_for_index(" ".join(rd.dependants[:25])),
                    )
                )

        conn.executemany(
            "INSERT INTO distros VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", distro_rows
        )
        conn.executemany(
            "INSERT INTO repos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            repo_rows,
        )
        conn.executemany("INSERT INTO repo_tags VALUES (?,?)", repo_tag_rows)
        conn.executemany(
            "INSERT INTO repos_fts(rowid, distro, name_tokens, tags_tokens, description_tokens, packages_tokens) VALUES (?,?,?,?,?,?)",
            repo_fts_rows,
        )
        conn.executemany(
            "INSERT INTO packages VALUES (" + ",".join(["?"] * 63) + ")",
            pkg_rows,
        )
        conn.executemany("INSERT INTO package_docs VALUES (?,?,?,?)", pkg_doc_rows)
        conn.executemany("INSERT INTO package_tags VALUES (?,?)", pkg_tag_rows)
        conn.executemany(
            "INSERT INTO packages_fts(rowid, distro, name_tokens, repo_tokens, tags_tokens, interfaces_tokens, description_tokens, readme_tokens, people_tokens, plugins_tokens) VALUES (?,?,?,?,?,?,?,?,?,?)",
            pkg_fts_rows,
        )
        conn.executemany(
            "INSERT INTO interfaces VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            iface_rows,
        )
        conn.executemany("INSERT INTO interface_contents VALUES (?,?,?)", iface_content_rows)
        conn.executemany(
            "INSERT INTO interfaces_fts(rowid, distro, kind, name_tokens, path_tokens, package_tokens, content_tokens) VALUES (?,?,?,?,?,?,?)",
            iface_fts_rows,
        )
        conn.executemany(
            "INSERT INTO plugin_classes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            plugin_rows,
        )
        conn.executemany(
            "INSERT INTO plugins_fts(rowid, distro, name_tokens, type_tokens, base_class_tokens, description_tokens, package_tokens, path_tokens) VALUES (?,?,?,?,?,?,?,?)",
            plugin_fts_rows,
        )
        conn.executemany(
            "INSERT INTO rosdeps VALUES (?,?,?,?,?,?,?,?,?)",
            rosdep_rows,
        )
        conn.executemany("INSERT INTO rosdep_raw VALUES (?,?)", rosdep_raw_rows)
        conn.executemany("INSERT INTO rosdep_installers VALUES (?,?)", rosdep_inst_rows)
        conn.executemany(
            "INSERT INTO rosdeps_fts(rowid, distro, key_tokens, description_tokens, packages_tokens, dependants_tokens) VALUES (?,?,?,?,?,?)",
            rosdep_fts_rows,
        )

        conn.commit()
        conn.execute("PRAGMA optimize")
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.close()
        conn = None
        os.replace(tmp_path, db_path)
        return db_path
    finally:
        if conn is not None:
            conn.close()
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


class SQLiteQueryStore:
    """Thread-safe read-only SQLite + FTS5 query backend over an immutable index DB."""

    def __init__(
        self,
        db_path: Path,
        *,
        scorer: SearchScorer | None = None,
        owned_file: bool = False,
    ) -> None:
        self.db_path = resolve_prebuilt_db_path(db_path, for_write=False)
        if not self.db_path.is_file():
            raise FileNotFoundError(f"Index database not found at {self.db_path}")
        self.scorer: SearchScorer = scorer or RosQualityScorer()
        self.owned_file = owned_file
        self._local = threading.local()
        self._conns: list[sqlite3.Connection] = []
        self._conns_lock = threading.Lock()
        self._closed = False

        conn = self._get_conn()
        meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
        if meta.get("schema_version") != INDEX_SCHEMA_VERSION:
            raise ValueError(
                f"Incompatible prebuilt index schema_version={meta.get('schema_version')!r}, expected {INDEX_SCHEMA_VERSION!r}"
            )
        self.built_at: str = meta.get("built_at") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.reference_dt: datetime = (
            parse_iso_timestamp(meta.get("reference_time"))
            or parse_iso_timestamp(self.built_at)
            or datetime.now(timezone.utc)
        )
        distro_meta_rows = conn.execute("SELECT name, has_rosdep FROM distros ORDER BY name").fetchall()
        self.distros: list[str] = [row["name"] for row in distro_meta_rows]
        self._distro_set: frozenset[str] = frozenset(self.distros)
        self._distro_has_rosdep: dict[str, bool] = {
            row["name"]: bool(row["has_rosdep"]) for row in distro_meta_rows
        }
        self.default_distro: str | None = (
            meta.get("default_distro") or resolve_default_distro(self.distros)
        )

    def _get_conn(self) -> sqlite3.Connection:
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        uri = f"file:{self.db_path}?mode=ro&immutable=1"
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("PRAGMA mmap_size = 67108864")
        self._local.conn = conn
        with self._conns_lock:
            self._conns.append(conn)
        return conn

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with self._conns_lock:
            for c in self._conns:
                try:
                    c.close()
                except Exception:
                    pass
            self._conns.clear()
        if self.owned_file and self.db_path.exists():
            try:
                self.db_path.unlink()
            except OSError:
                pass

    def resolve_distro(self, distro: str | None) -> str:
        if distro is None:
            if not self.default_distro:
                raise NotFoundError("No distributions loaded")
            return self.default_distro
        if distro not in self._distro_set:
            raise NotFoundError(
                f"Distro '{distro}' is not loaded. Loaded distros: {', '.join(self.distros)}"
            )
        return distro

    @staticmethod
    def _validate_pagination(
        limit: int,
        offset: int,
        *,
        max_limit: int,
        limit_name: str = "limit",
        offset_name: str = "offset",
    ) -> None:
        if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0 or limit > max_limit:
            raise InvalidArgumentError(
                f"{limit_name} must be an integer between 1 and {max_limit}, got {limit!r}"
            )
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise InvalidArgumentError(
                f"{offset_name} must be an integer >= 0, got {offset!r}"
            )

    @staticmethod
    def _paginate_slice(items: list[Any], offset: int, limit: int) -> tuple[list[Any], bool, int | None]:
        total = len(items)
        page = items[offset : offset + limit]
        has_more = (offset + len(page)) < total
        next_offset = (offset + len(page)) if has_more else None
        return page, has_more, next_offset

    # ------------------------------------------------------------------
    # Tool 1: list_distros
    # ------------------------------------------------------------------

    def list_distros(self) -> dict[str, Any]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM distros ORDER BY name").fetchall()
        out = []
        for r in rows:
            out.append(
                {
                    "name": r["name"],
                    "distribution_type": r["distribution_type"],
                    "distribution_status": r["distribution_status"],
                    "python_version": r["python_version"],
                    "package_count": r["package_count"],
                    "repo_count": r["repo_count"],
                    "failed_repo_count": r["failed_repo_count"],
                    "release_failure_count": r["release_failure_count"],
                    "has_rosdep": bool(r["has_rosdep"]),
                    "rosdep_key_count": r["rosdep_key_count"],
                    "plugin_count": r["plugin_count"],
                    "interface_definition_count": r["interface_definition_count"],
                    "launch_summary_count": r["launch_summary_count"],
                    "release_platforms": json.loads(r["release_platforms_json"]),
                    "config_summary": json.loads(r["config_summary_json"]),
                    "last_updated": r["last_updated"],
                }
            )
        return {
            "default_distro": self.default_distro,
            "distros": out,
        }

    # ------------------------------------------------------------------
    # Tool 2: search_packages
    # ------------------------------------------------------------------

    def search_packages(
        self,
        *,
        query: str = "",
        distro: str | None = None,
        released_only: bool = False,
        build_type: str | None = None,
        license_filter: str | None = None,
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
    ) -> dict[str, Any]:
        self._validate_pagination(limit, offset, max_limit=100)
        resolved_distro = self.resolve_distro(distro)
        conn = self._get_conn()

        where_clauses = ["p.distro = ?"]
        params: list[Any] = [resolved_distro]

        if released_only:
            where_clauses.append("p.released = 1")
        if exclude_deprecated:
            where_clauses.append("p.is_deprecated = 0")
        if build_type is not None and build_type.strip():
            where_clauses.append("LOWER(p.build_type) = LOWER(?)")
            params.append(build_type.strip())
        if core_tier is not None and core_tier.strip():
            where_clauses.append("LOWER(p.core_tier) = LOWER(?)")
            params.append(core_tier.strip())
        if has_msgs is True:
            where_clauses.append("p.msg_count > 0")
        elif has_msgs is False:
            where_clauses.append("p.msg_count = 0")
        if has_srvs is True:
            where_clauses.append("p.srv_count > 0")
        elif has_srvs is False:
            where_clauses.append("p.srv_count = 0")
        if has_actions is True:
            where_clauses.append("p.action_count > 0")
        elif has_actions is False:
            where_clauses.append("p.action_count = 0")
        if has_launch is True:
            where_clauses.append("p.launch_count > 0")
        elif has_launch is False:
            where_clauses.append("p.launch_count = 0")
        if has_plugins is True:
            where_clauses.append("p.plugin_count > 0")
        elif has_plugins is False:
            where_clauses.append("p.plugin_count = 0")
        if tag is not None and tag.strip():
            where_clauses.append(
                "EXISTS (SELECT 1 FROM package_tags pt WHERE pt.pkg_id = p.id AND pt.tag_lower = LOWER(?))"
            )
            params.append(tag.strip())

        select_cols = (
            "p.name, p.version, p.repo, p.description, p.build_type, p.licenses_json, "
            "p.maintainers_json, p.released, p.is_deprecated, p.core_tier, p.repo_stars, "
            "p.repo_tags_json, p.dependants_count, p.repo_last_commit_time, "
            "p.msg_count, p.srv_count, p.action_count, p.launch_count, p.plugin_count"
        )

        and_q, or_q = build_fts_queries(query)

        def _fetch_fts(fts_expr: str) -> list[sqlite3.Row]:
            sql = (
                f"SELECT {select_cols}, "
                "bm25(packages_fts, 0.0, 10.0, 4.0, 6.0, 5.0, 5.0, 2.0, 1.5, 3.0) AS raw_bm25 "
                "FROM packages_fts "
                "JOIN packages p ON p.id = packages_fts.rowid "
                f"WHERE packages_fts MATCH ? AND {' AND '.join(where_clauses)}"
            )
            return conn.execute(sql, [fts_expr, *params]).fetchall()

        if and_q is None:
            sql = f"SELECT {select_cols}, 0.0 AS raw_bm25 FROM packages p WHERE {' AND '.join(where_clauses)}"
            rows = conn.execute(sql, params).fetchall()
        else:
            rows = _fetch_fts(and_q)
            if not rows and or_q and or_q != and_q:
                rows = _fetch_fts(or_q)

        lic_sub = license_filter.strip().lower() if (license_filter and license_filter.strip()) else None
        maint_sub = maintainer.strip().lower() if (maintainer and maintainer.strip()) else None

        scored: list[tuple[float, str, sqlite3.Row, list[str] | None, list[str]]] = []
        for r in rows:
            licenses: list[str] | None = None
            if lic_sub is not None:
                licenses = json.loads(r["licenses_json"])
                if not any(lic_sub in lic.lower() for lic in licenses):
                    continue
            if maint_sub is not None:
                maintainers: list[dict[str, Any]] = json.loads(r["maintainers_json"])
                if not any(
                    maint_sub in (m.get("name") or "").lower()
                    or maint_sub in (m.get("email") or "").lower()
                    for m in maintainers
                ):
                    continue

            tags: list[str] = json.loads(r["repo_tags_json"])
            features = PackageScoreFeatures(
                name=r["name"],
                repo=r["repo"],
                released=bool(r["released"]),
                is_deprecated=bool(r["is_deprecated"]),
                dependants_count=r["dependants_count"],
                stars=r["repo_stars"],
                core_tier=r["core_tier"],
                last_commit_time=r["repo_last_commit_time"],
                tags=tuple(tags),
                raw_bm25=float(r["raw_bm25"]),
            )
            score = self.scorer.score_package(features, query, self.reference_dt)
            scored.append((score, r["name"], r, licenses, tags))

        scored.sort(key=lambda x: (-x[0], x[1]))
        page_rows, has_more, next_offset = self._paginate_slice(scored, offset, limit)
        top_results = []
        for score, _name, r, licenses, tags in page_rows:
            top_results.append(
                {
                    "name": r["name"],
                    "version": r["version"],
                    "repo": r["repo"],
                    "description": r["description"],
                    "build_type": r["build_type"],
                    "licenses": licenses if licenses is not None else json.loads(r["licenses_json"]),
                    "released": bool(r["released"]),
                    "deprecated": bool(r["is_deprecated"]),
                    "core_tier": r["core_tier"],
                    "stars": r["repo_stars"],
                    "tags": tags,
                    "dependants_count": r["dependants_count"],
                    "last_commit_time": r["repo_last_commit_time"],
                    "msg_count": r["msg_count"],
                    "srv_count": r["srv_count"],
                    "action_count": r["action_count"],
                    "launch_count": r["launch_count"],
                    "plugin_count": r["plugin_count"],
                    "score": score,
                }
            )
        return {
            "distro": resolved_distro,
            "query": query,
            "total_matches": len(scored),
            "offset": offset,
            "limit": limit,
            "has_more": has_more,
            "next_offset": next_offset,
            "results": top_results,
        }

    # ------------------------------------------------------------------
    # Tool 3: get_package
    # ------------------------------------------------------------------

    def get_package(self, package: str, distro: str | None = None) -> dict[str, Any]:
        resolved_distro = self.resolve_distro(distro)
        conn = self._get_conn()
        r = conn.execute(
            "SELECT * FROM packages WHERE distro = ? AND name = ?",
            (resolved_distro, package),
        ).fetchone()
        if r is None:
            raise NotFoundError(f"Package '{package}' not found in distro '{resolved_distro}'")

        return {
            "distro": resolved_distro,
            "name": r["name"],
            "version": r["version"],
            "repo": r["repo"],
            "package_path": r["package_path"],
            "description": r["description"],
            "build_type": r["build_type"],
            "licenses": json.loads(r["licenses_json"]),
            "maintainers": json.loads(r["maintainers_json"]),
            "authors": json.loads(r["authors_json"]),
            "urls": json.loads(r["urls_json"]),
            "deprecated": r["deprecated"],
            "is_deprecated": bool(r["is_deprecated"]),
            "released": bool(r["released"]),
            "release_version": r["release_version"],
            "release_failure": json.loads(r["release_failure_json"]) if r["release_failure_json"] else None,
            "core_tier": r["core_tier"],
            "plugins": json.loads(r["plugins_json"]),
            "plugin_classes": json.loads(r["plugin_classes_json"]),
            "dependencies": {
                "ros": json.loads(r["deps_ros_json"]),
                "system": json.loads(r["deps_system_json"]),
                "by_tag": json.loads(r["deps_by_tag_json"]),
            },
            "dependants_count": r["dependants_count"],
            "repo_metadata": {
                "uri": r["repo_uri"],
                "vcs_type": r["repo_vcs_type"],
                "version": r["repo_version"],
                "ref": r["repo_ref"],
                "stars": r["repo_stars"],
                "tags": json.loads(r["repo_tags_json"]),
                "description": r["repo_description"],
                "status": r["repo_status"],
                "last_commit_time": r["repo_last_commit_time"],
            },
            "interfaces": json.loads(r["interfaces_json"]),
            "docs": {
                "has_readme": bool(r["has_readme"]),
                "readme_truncated": bool(r["readme_truncated"]),
                "readme_kept_lines": r["readme_kept_lines"],
                "readme_total_lines": r["readme_total_lines"],
                "readme_source": r["readme_source"],
                "has_changelog": bool(r["has_changelog"]),
                "changelog_truncated": bool(r["changelog_truncated"]),
                "changelog_kept_lines": r["changelog_kept_lines"],
                "changelog_total_lines": r["changelog_total_lines"],
                "has_contributing": bool(r["has_contributing"]),
                "contributing_truncated": bool(r["contributing_truncated"]),
                "contributing_kept_lines": r["contributing_kept_lines"],
                "contributing_total_lines": r["contributing_total_lines"],
            },
            "links": {
                "docs_uri": r["docs_uri"],
                "browse_uri": r["browse_uri"],
                "raw_uri": r["raw_uri"],
            },
        }

    # ------------------------------------------------------------------
    # Tool 4: get_package_docs
    # ------------------------------------------------------------------

    def get_package_docs(
        self,
        package: str,
        distro: str | None = None,
        *,
        include_readme: bool = True,
        include_changelog: bool = False,
        include_contributing: bool = False,
    ) -> dict[str, Any]:
        resolved_distro = self.resolve_distro(distro)
        conn = self._get_conn()
        r = conn.execute(
            "SELECT p.id, p.repo, "
            "p.has_readme, p.readme_source, p.readme_truncated, p.readme_kept_lines, p.readme_total_lines, p.readme_browse_uri, p.readme_raw_uri, "
            "p.has_changelog, p.changelog_source, p.changelog_truncated, p.changelog_kept_lines, p.changelog_total_lines, p.changelog_browse_uri, p.changelog_raw_uri, "
            "p.has_contributing, p.contributing_truncated, p.contributing_kept_lines, p.contributing_total_lines, p.contributing_browse_uri, p.contributing_raw_uri, "
            "d.readme, d.changelog, d.contributing "
            "FROM packages p LEFT JOIN package_docs d ON d.pkg_id = p.id "
            "WHERE p.distro = ? AND p.name = ?",
            (resolved_distro, package),
        ).fetchone()
        if r is None:
            raise NotFoundError(f"Package '{package}' not found in distro '{resolved_distro}'")

        def _doc_block(
            include: bool,
            present: bool,
            source: str | None,
            truncated: bool,
            kept_lines: int | None,
            total_lines: int | None,
            content: str | None,
            browse_uri: str | None,
            raw_uri: str | None,
        ) -> dict[str, Any] | None:
            if not include:
                return None
            if not present or content is None:
                return {
                    "present": False,
                    "source": None,
                    "truncated": False,
                    "kept_lines": None,
                    "total_lines": None,
                    "content": None,
                    "browse_uri": None,
                    "raw_uri": None,
                }
            return {
                "present": True,
                "source": source,
                "truncated": truncated,
                "kept_lines": kept_lines if truncated else None,
                "total_lines": total_lines if truncated else None,
                "content": content,
                "browse_uri": browse_uri,
                "raw_uri": raw_uri,
            }

        return {
            "distro": resolved_distro,
            "package": package,
            "repo": r["repo"],
            "readme": _doc_block(
                include_readme,
                bool(r["has_readme"]),
                r["readme_source"],
                bool(r["readme_truncated"]),
                r["readme_kept_lines"],
                r["readme_total_lines"],
                r["readme"],
                r["readme_browse_uri"],
                r["readme_raw_uri"],
            ),
            "changelog": _doc_block(
                include_changelog,
                bool(r["has_changelog"]),
                r["changelog_source"],
                bool(r["changelog_truncated"]),
                r["changelog_kept_lines"],
                r["changelog_total_lines"],
                r["changelog"],
                r["changelog_browse_uri"],
                r["changelog_raw_uri"],
            ),
            "contributing": _doc_block(
                include_contributing,
                bool(r["has_contributing"]),
                "repo_root" if r["has_contributing"] else None,
                bool(r["contributing_truncated"]),
                r["contributing_kept_lines"],
                r["contributing_total_lines"],
                r["contributing"],
                r["contributing_browse_uri"],
                r["contributing_raw_uri"],
            ),
        }

    # ------------------------------------------------------------------
    # Tool 5: get_package_dependencies
    # ------------------------------------------------------------------

    def get_package_dependencies(
        self,
        package: str,
        distro: str | None = None,
        *,
        direction: str = "both",
        depth: int = 1,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        if direction not in VALID_DIRECTIONS:
            raise InvalidArgumentError(
                f"direction must be one of {sorted(VALID_DIRECTIONS)}, got {direction!r}"
            )
        if not isinstance(depth, int) or isinstance(depth, bool) or depth < 1 or depth > 3:
            raise InvalidArgumentError(f"depth must be an integer in 1..=3, got {depth!r}")
        self._validate_pagination(limit, offset, max_limit=500)

        resolved_distro = self.resolve_distro(distro)
        conn = self._get_conn()

        start_row = conn.execute(
            "SELECT name, deps_ros_json, deps_system_json, deps_by_tag_json, dependants_json "
            "FROM packages WHERE distro = ? AND name = ?",
            (resolved_distro, package),
        ).fetchone()
        if start_row is None:
            raise NotFoundError(f"Package '{package}' not found in distro '{resolved_distro}'")

        def _load_pkg_adj(names: list[str]) -> dict[str, sqlite3.Row]:
            if not names:
                return {}
            placeholders = ",".join("?" * len(names))
            rows = conn.execute(
                f"SELECT name, deps_ros_json, deps_system_json, deps_by_tag_json, dependants_json "
                f"FROM packages WHERE distro = ? AND name IN ({placeholders})",
                [resolved_distro, *names],
            ).fetchall()
            return {r["name"]: r for r in rows}

        def _edge_tags(by_tag: dict[str, list[str]], target_dep: str) -> list[str]:
            return [role for role in DEP_ROLES if target_dep in by_tag.get(role, ())]

        forward_block: dict[str, Any] | None = None
        if direction in ("forward", "both"):
            start_by_tag: dict[str, list[str]] = json.loads(start_row["deps_by_tag_json"])
            system_deps: set[str] = set(json.loads(start_row["deps_system_json"]))
            visited_depth: dict[str, int] = {}
            visited_tags: dict[str, set[str]] = {}
            seen: set[str] = {package}

            cache: dict[str, sqlite3.Row] = {package: start_row}
            q: deque[tuple[str, int]] = deque([(package, 0)])

            while q:
                cur, d = q.popleft()
                if d >= depth:
                    continue
                cur_row = cache.get(cur)
                if cur_row is None:
                    continue
                cur_ros: list[str] = json.loads(cur_row["deps_ros_json"])
                cur_by_tag: dict[str, list[str]] = json.loads(cur_row["deps_by_tag_json"])
                need_expand = (d + 1) < depth
                if need_expand:
                    missing = [nxt for nxt in cur_ros if nxt not in cache]
                    if missing:
                        cache.update(_load_pkg_adj(missing))

                for nxt in cur_ros:
                    if need_expand and nxt not in cache:
                        continue
                    edge_t = _edge_tags(cur_by_tag, nxt)
                    if nxt not in seen:
                        seen.add(nxt)
                        visited_depth[nxt] = d + 1
                        visited_tags[nxt] = set(edge_t)
                        if need_expand:
                            system_deps.update(json.loads(cache[nxt]["deps_system_json"]))
                            q.append((nxt, d + 1))
                    elif visited_depth.get(nxt) == d + 1:
                        visited_tags[nxt].update(edge_t)

            ros_list = [
                {
                    "name": name,
                    "depth": dep_d,
                    "tags": sorted(visited_tags.get(name, set())),
                }
                for name, dep_d in sorted(visited_depth.items(), key=lambda x: (x[1], x[0]))
            ]
            ros_page, fwd_has_more, fwd_next_offset = self._paginate_slice(ros_list, offset, limit)
            forward_block = {
                "total_ros": len(ros_list),
                "has_more": fwd_has_more,
                "next_offset": fwd_next_offset,
                "ros": ros_page,
                "system": sorted(system_deps),
                "by_tag": start_by_tag,
            }

        reverse_block: dict[str, Any] | None = None
        if direction in ("reverse", "both"):
            visited_rev: dict[str, int] = {}
            seen_rev: set[str] = {package}
            cache_rev: dict[str, sqlite3.Row] = {package: start_row}
            q_rev: deque[tuple[str, int]] = deque([(package, 0)])

            while q_rev:
                cur, d = q_rev.popleft()
                if d >= depth:
                    continue
                cur_row = cache_rev.get(cur)
                if cur_row is None:
                    continue
                cur_deps: list[str] = json.loads(cur_row["dependants_json"])
                need_expand = (d + 1) < depth
                if need_expand:
                    missing = [nxt for nxt in cur_deps if nxt not in cache_rev]
                    if missing:
                        cache_rev.update(_load_pkg_adj(missing))
                for nxt in cur_deps:
                    if need_expand and nxt not in cache_rev:
                        continue
                    if nxt not in seen_rev:
                        seen_rev.add(nxt)
                        visited_rev[nxt] = d + 1
                        if need_expand:
                            q_rev.append((nxt, d + 1))

            dependants_list = [
                {"name": name, "depth": dep_d}
                for name, dep_d in sorted(visited_rev.items(), key=lambda x: (x[1], x[0]))
            ]
            rev_page, rev_has_more, rev_next_offset = self._paginate_slice(dependants_list, offset, limit)
            reverse_block = {
                "total_dependants": len(dependants_list),
                "has_more": rev_has_more,
                "next_offset": rev_next_offset,
                "dependants": rev_page,
            }

        return {
            "distro": resolved_distro,
            "package": package,
            "direction": direction,
            "depth": depth,
            "offset": offset,
            "limit": limit,
            "forward": forward_block,
            "reverse": reverse_block,
        }

    # ------------------------------------------------------------------
    # Tool 6: search_interfaces
    # ------------------------------------------------------------------

    def search_interfaces(
        self,
        query: str = "",
        distro: str | None = None,
        *,
        kind: str | None = None,
        include_content: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        self._validate_pagination(limit, offset, max_limit=100)
        if kind is not None and kind not in VALID_INTERFACE_KINDS:
            raise InvalidArgumentError(
                f"kind must be one of {sorted(VALID_INTERFACE_KINDS)}, got {kind!r}"
            )
        resolved_distro = self.resolve_distro(distro)
        conn = self._get_conn()

        where_clauses = ["i.distro = ?"]
        params: list[Any] = [resolved_distro]
        if kind is not None:
            where_clauses.append("i.kind = ?")
            params.append(kind)

        select_cols = (
            "i.id, i.package, i.repo, i.kind, i.name, i.path, i.browse_uri, i.raw_uri, "
            "i.has_definition, i.has_summary, "
            "p.released, p.is_deprecated, p.dependants_count, p.repo_stars"
        )

        and_q, or_q = build_fts_queries(query)

        def _fetch_fts(fts_expr: str) -> list[sqlite3.Row]:
            sql = (
                f"SELECT {select_cols}, bm25(interfaces_fts, 0.0, 0.0, 10.0, 4.0, 3.0, 4.0) AS raw_bm25 "
                "FROM interfaces_fts "
                "JOIN interfaces i ON i.id = interfaces_fts.rowid "
                "JOIN packages p ON p.id = i.pkg_id "
                f"WHERE interfaces_fts MATCH ? AND {' AND '.join(where_clauses)}"
            )
            return conn.execute(sql, [fts_expr, *params]).fetchall()

        if and_q is None:
            sql = (
                f"SELECT {select_cols}, 0.0 AS raw_bm25 "
                "FROM interfaces i JOIN packages p ON p.id = i.pkg_id "
                f"WHERE {' AND '.join(where_clauses)}"
            )
            rows = conn.execute(sql, params).fetchall()
        else:
            rows = _fetch_fts(and_q)
            if not rows and or_q and or_q != and_q:
                rows = _fetch_fts(or_q)

        scored: list[tuple[float, str, str, str, sqlite3.Row]] = []
        for r in rows:
            feat = InterfaceScoreFeatures(
                name=r["name"],
                path=r["path"],
                package=r["package"],
                released=bool(r["released"]),
                is_deprecated=bool(r["is_deprecated"]),
                dependants_count=r["dependants_count"],
                stars=r["repo_stars"],
                raw_bm25=float(r["raw_bm25"]),
            )
            score = self.scorer.score_interface(feat, query)
            scored.append((score, r["package"], r["kind"], r["path"], r))

        # Deterministic ordering across pages: (score DESC, package ASC, kind ASC, path ASC)
        scored.sort(key=lambda x: (-x[0], x[1], x[2], x[3]))
        page_rows, has_more, next_offset = self._paginate_slice(scored, offset, limit)

        contents_by_id: dict[int, tuple[str | None, Any]] = {}
        if include_content and page_rows:
            ids = [x[4]["id"] for x in page_rows]
            placeholders = ",".join("?" * len(ids))
            c_rows = conn.execute(
                f"SELECT iface_id, definition, launch_summary_json FROM interface_contents WHERE iface_id IN ({placeholders})",
                ids,
            ).fetchall()
            for cr in c_rows:
                contents_by_id[cr["iface_id"]] = (
                    cr["definition"],
                    json.loads(cr["launch_summary_json"]) if cr["launch_summary_json"] else None,
                )

        results = []
        for score, _pkg, _kind, _path, r in page_rows:
            defn, lsum = contents_by_id.get(r["id"], (None, None)) if include_content else (None, None)
            results.append(
                {
                    "package": r["package"],
                    "repo": r["repo"],
                    "kind": r["kind"],
                    "name": r["name"],
                    "path": r["path"],
                    "browse_uri": r["browse_uri"],
                    "raw_uri": r["raw_uri"],
                    "has_definition": bool(r["has_definition"]),
                    "has_summary": bool(r["has_summary"]),
                    "definition": defn,
                    "launch_summary": lsum,
                    "score": score,
                }
            )
        return {
            "distro": resolved_distro,
            "query": query,
            "kind": kind,
            "total_matches": len(scored),
            "offset": offset,
            "limit": limit,
            "has_more": has_more,
            "next_offset": next_offset,
            "results": results,
        }

    # ------------------------------------------------------------------
    # Tool 7: search_repos
    # ------------------------------------------------------------------

    def search_repos(
        self,
        *,
        query: str = "",
        distro: str | None = None,
        tag: str | None = None,
        status: str | None = None,
        released_only: bool = False,
        limit: int = 10,
        offset: int = 0,
    ) -> dict[str, Any]:
        self._validate_pagination(limit, offset, max_limit=100)
        resolved_distro = self.resolve_distro(distro)
        conn = self._get_conn()

        where_clauses = ["r.distro = ?"]
        params: list[Any] = [resolved_distro]

        if released_only:
            where_clauses.append("r.released = 1")
        if status is not None and status.strip():
            where_clauses.append("LOWER(r.status) = LOWER(?)")
            params.append(status.strip())
        if tag is not None and tag.strip():
            where_clauses.append(
                "EXISTS (SELECT 1 FROM repo_tags rt WHERE rt.repo_id = r.id AND rt.tag_lower = LOWER(?))"
            )
            params.append(tag.strip())

        select_cols = (
            "r.name, r.uri, r.vcs_type, r.version, r.ref, r.released, r.status, r.stars, "
            "r.tags_json, r.description, r.last_commit_time, r.packages_count, r.packages_json, "
            "r.failed, r.release_failure_count"
        )

        and_q, or_q = build_fts_queries(query)

        def _fetch_fts(fts_expr: str) -> list[sqlite3.Row]:
            sql = (
                f"SELECT {select_cols}, bm25(repos_fts, 0.0, 10.0, 6.0, 5.0, 4.0) AS raw_bm25 "
                "FROM repos_fts "
                "JOIN repos r ON r.id = repos_fts.rowid "
                f"WHERE repos_fts MATCH ? AND {' AND '.join(where_clauses)}"
            )
            return conn.execute(sql, [fts_expr, *params]).fetchall()

        if and_q is None:
            sql = f"SELECT {select_cols}, 0.0 AS raw_bm25 FROM repos r WHERE {' AND '.join(where_clauses)}"
            rows = conn.execute(sql, params).fetchall()
        else:
            rows = _fetch_fts(and_q)
            if not rows and or_q and or_q != and_q:
                rows = _fetch_fts(or_q)

        scored: list[tuple[float, str, sqlite3.Row]] = []
        for r in rows:
            feat = RepoScoreFeatures(
                name=r["name"],
                released=bool(r["released"]),
                stars=r["stars"],
                packages_count=r["packages_count"],
                last_commit_time=r["last_commit_time"],
                failed=bool(r["failed"]),
                raw_bm25=float(r["raw_bm25"]),
            )
            score = self.scorer.score_repo(feat, query, self.reference_dt)
            scored.append((score, r["name"], r))

        scored.sort(key=lambda x: (-x[0], x[1]))
        page_rows, has_more, next_offset = self._paginate_slice(scored, offset, limit)
        results = [
            {
                "name": r["name"],
                "uri": r["uri"],
                "vcs_type": r["vcs_type"],
                "version": r["version"],
                "ref": r["ref"],
                "released": bool(r["released"]),
                "status": r["status"],
                "stars": r["stars"],
                "tags": json.loads(r["tags_json"]),
                "description": r["description"],
                "last_commit_time": r["last_commit_time"],
                "packages_count": r["packages_count"],
                "packages": json.loads(r["packages_json"]),
                "failed": bool(r["failed"]),
                "release_failure_count": r["release_failure_count"],
                "score": score,
            }
            for score, _name, r in page_rows
        ]
        return {
            "distro": resolved_distro,
            "query": query,
            "total_matches": len(scored),
            "offset": offset,
            "limit": limit,
            "has_more": has_more,
            "next_offset": next_offset,
            "results": results,
        }

    # ------------------------------------------------------------------
    # Tool 8: get_repo
    # ------------------------------------------------------------------

    def get_repo(self, repo: str, distro: str | None = None) -> dict[str, Any]:
        resolved_distro = self.resolve_distro(distro)
        conn = self._get_conn()
        r = conn.execute(
            "SELECT * FROM repos WHERE distro = ? AND name = ?",
            (resolved_distro, repo),
        ).fetchone()
        if r is None:
            raise NotFoundError(f"Repository '{repo}' not found in distro '{resolved_distro}'")

        pkg_rows = conn.execute(
            "SELECT name, version, package_path, build_type, is_deprecated "
            "FROM packages WHERE distro = ? AND repo = ? ORDER BY name",
            (resolved_distro, repo),
        ).fetchall()

        return {
            "distro": resolved_distro,
            "name": r["name"],
            "uri": r["uri"],
            "vcs_type": r["vcs_type"],
            "version": r["version"],
            "ref": r["ref"],
            "released": bool(r["released"]),
            "status": r["status"],
            "status_description": r["status_description"],
            "stars": r["stars"],
            "tags": json.loads(r["tags_json"]),
            "description": r["description"],
            "last_commit_time": r["last_commit_time"],
            "last_update_time": r["last_update_time"],
            "packages": [
                {
                    "name": pr["name"],
                    "version": pr["version"],
                    "package_path": pr["package_path"],
                    "build_type": pr["build_type"],
                    "is_deprecated": bool(pr["is_deprecated"]),
                }
                for pr in pkg_rows
            ],
            "has_readme": bool(r["has_readme"]),
            "has_contributing": bool(r["has_contributing"]),
            "failed_info": json.loads(r["failed_info_json"]) if r["failed_info_json"] else None,
            "release_failures": json.loads(r["release_failures_json"]),
            "links": {
                "browse_uri": r["browse_uri"],
                "raw_uri": r["raw_uri"],
            },
        }

    # ------------------------------------------------------------------
    # Tool 9: compare_package_distros
    # ------------------------------------------------------------------

    def compare_package_distros(self, package: str) -> dict[str, Any]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT distro, version, released, release_version, deprecated, is_deprecated, "
            "repo, repo_version, repo_ref, build_type, repo_last_commit_time "
            "FROM packages WHERE name = ? ORDER BY distro",
            (package,),
        ).fetchall()
        if not rows:
            raise NotFoundError(f"Package '{package}' not found in any loaded distro")

        by_distro = {r["distro"]: r for r in rows}
        present_in = sorted(by_distro.keys())
        distros_map: dict[str, Any] = {}
        for d_name in self.distros:
            r = by_distro.get(d_name)
            if r is None:
                distros_map[d_name] = {
                    "present": False,
                    "version": None,
                    "released": False,
                    "release_version": None,
                    "deprecated": None,
                    "is_deprecated": False,
                    "repo": None,
                    "vcs_version": None,
                    "ref": None,
                    "build_type": None,
                    "last_commit_time": None,
                }
            else:
                distros_map[d_name] = {
                    "present": True,
                    "version": r["version"],
                    "released": bool(r["released"]),
                    "release_version": r["release_version"],
                    "deprecated": r["deprecated"],
                    "is_deprecated": bool(r["is_deprecated"]),
                    "repo": r["repo"],
                    "vcs_version": r["repo_version"],
                    "ref": r["repo_ref"],
                    "build_type": r["build_type"],
                    "last_commit_time": r["repo_last_commit_time"],
                }

        return {
            "package": package,
            "present_in": present_in,
            "distros": distros_map,
        }

    # ------------------------------------------------------------------
    # Tool 10: get_interface_details (New)
    # ------------------------------------------------------------------

    def get_interface_details(
        self,
        package: str,
        path: str,
        distro: str | None = None,
    ) -> dict[str, Any]:
        resolved_distro = self.resolve_distro(distro)
        conn = self._get_conn()
        r = conn.execute(
            "SELECT i.package, i.repo, i.kind, i.name, i.path, i.browse_uri, i.raw_uri, "
            "c.definition, c.launch_summary_json "
            "FROM interfaces i "
            "LEFT JOIN interface_contents c ON c.iface_id = i.id "
            "WHERE i.distro = ? AND i.package = ? AND i.path = ?",
            (resolved_distro, package, path),
        ).fetchone()
        if r is None:
            raise NotFoundError(
                f"Interface '{path}' not found in package '{package}' (distro '{resolved_distro}')"
            )

        kind = r["kind"]
        definition = r["definition"] if kind in ("msg", "srv", "action") else None
        launch_summary = (
            json.loads(r["launch_summary_json"])
            if kind == "launch" and r["launch_summary_json"]
            else None
        )
        return {
            "distro": resolved_distro,
            "package": r["package"],
            "repo": r["repo"],
            "kind": kind,
            "name": r["name"],
            "path": r["path"],
            "browse_uri": r["browse_uri"],
            "raw_uri": r["raw_uri"],
            "definition": definition,
            "launch_summary": launch_summary,
        }

    def get_interface_resource(
        self,
        distro: str,
        package: str,
        kind: str,
        name: str,
    ) -> tuple[str, str]:
        """Lookup interface resource content and MIME type for ros://distro/{distro}/package/{pkg}/interface/{kind}/{name}."""
        if kind not in VALID_INTERFACE_KINDS:
            raise NotFoundError(f"Unknown interface kind '{kind}'")
        resolved_distro = self.resolve_distro(distro)
        conn = self._get_conn()
        r = conn.execute(
            "SELECT i.kind, c.definition, c.launch_summary_json "
            "FROM interfaces i "
            "LEFT JOIN interface_contents c ON c.iface_id = i.id "
            "WHERE i.distro = ? AND i.package = ? AND i.kind = ? AND i.name = ? "
            "ORDER BY i.path ASC LIMIT 1",
            (resolved_distro, package, kind, name),
        ).fetchone()
        if r is None:
            raise NotFoundError(
                f"Interface {kind}/{name} not found in package '{package}' (distro '{resolved_distro}')"
            )
        if kind == "launch":
            if not r["launch_summary_json"]:
                raise NotFoundError(
                    f"No cached launch_summary for launch/{name} in package '{package}' (distro '{resolved_distro}')"
                )
            return str(r["launch_summary_json"]), "application/json"
        if r["definition"] is None:
            raise NotFoundError(
                f"No cached definition for {kind}/{name} in package '{package}' (distro '{resolved_distro}')"
            )
        return str(r["definition"]), "text/plain"

    # ------------------------------------------------------------------
    # Tool 11: search_plugins (New)
    # ------------------------------------------------------------------

    def search_plugins(
        self,
        *,
        query: str = "",
        base_class_type: str | None = None,
        package: str | None = None,
        distro: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        self._validate_pagination(limit, offset, max_limit=100)
        resolved_distro = self.resolve_distro(distro)
        conn = self._get_conn()

        where_clauses = ["pl.distro = ?"]
        params: list[Any] = [resolved_distro]

        if package is not None and package.strip():
            where_clauses.append("pl.package = ?")
            params.append(package.strip())
        if base_class_type is not None and base_class_type.strip():
            where_clauses.append("INSTR(LOWER(pl.base_class_type), LOWER(?)) > 0")
            params.append(base_class_type.strip())

        select_cols = (
            "pl.package, pl.repo, pl.xml_path, pl.library_path, pl.name, pl.type, "
            "pl.base_class_type, pl.description, pl.browse_uri, pl.raw_uri, "
            "p.released, p.is_deprecated, p.dependants_count, p.repo_stars"
        )

        and_q, or_q = build_fts_queries(query)

        def _fetch_fts(fts_expr: str) -> list[sqlite3.Row]:
            sql = (
                f"SELECT {select_cols}, bm25(plugins_fts, 0.0, 10.0, 8.0, 8.0, 5.0, 3.0, 2.0) AS raw_bm25 "
                "FROM plugins_fts "
                "JOIN plugin_classes pl ON pl.id = plugins_fts.rowid "
                "JOIN packages p ON p.id = pl.pkg_id "
                f"WHERE plugins_fts MATCH ? AND {' AND '.join(where_clauses)}"
            )
            return conn.execute(sql, [fts_expr, *params]).fetchall()

        if and_q is None:
            sql = (
                f"SELECT {select_cols}, 0.0 AS raw_bm25 "
                "FROM plugin_classes pl JOIN packages p ON p.id = pl.pkg_id "
                f"WHERE {' AND '.join(where_clauses)}"
            )
            rows = conn.execute(sql, params).fetchall()
        else:
            rows = _fetch_fts(and_q)
            if not rows and or_q and or_q != and_q:
                rows = _fetch_fts(or_q)

        scored: list[tuple[float, str, str, str, str, sqlite3.Row]] = []
        for r in rows:
            feat = PluginScoreFeatures(
                name=r["name"],
                plugin_type=r["type"],
                base_class_type=r["base_class_type"],
                package=r["package"],
                released=bool(r["released"]),
                is_deprecated=bool(r["is_deprecated"]),
                dependants_count=r["dependants_count"],
                stars=r["repo_stars"],
                raw_bm25=float(r["raw_bm25"]),
            )
            score = self.scorer.score_plugin(feat, query)
            scored.append((score, r["package"], r["xml_path"], r["name"], r["type"], r))

        # Deterministic ordering across pages: (score DESC, package ASC, xml_path ASC, name ASC, type ASC)
        scored.sort(key=lambda x: (-x[0], x[1], x[2], x[3], x[4]))
        page_rows, has_more, next_offset = self._paginate_slice(scored, offset, limit)
        results = [
            {
                "package": r["package"],
                "repo": r["repo"],
                "xml_path": r["xml_path"],
                "library_path": r["library_path"],
                "name": r["name"],
                "type": r["type"],
                "base_class_type": r["base_class_type"],
                "description": r["description"],
                "browse_uri": r["browse_uri"],
                "raw_uri": r["raw_uri"],
                "score": score,
            }
            for score, _pkg, _xml, _name, _type, r in page_rows
        ]
        return {
            "distro": resolved_distro,
            "query": query,
            "base_class_type": base_class_type,
            "package": package,
            "total_matches": len(scored),
            "offset": offset,
            "limit": limit,
            "has_more": has_more,
            "next_offset": next_offset,
            "results": results,
        }

    # ------------------------------------------------------------------
    # Tool 12: search_system_dependencies (New)
    # ------------------------------------------------------------------

    def search_system_dependencies(
        self,
        *,
        query: str = "",
        os_name: str | None = None,
        os_version: str | None = None,
        installer: str | None = None,
        used_only: bool = False,
        distro: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        self._validate_pagination(limit, offset, max_limit=100)
        resolved_distro = self.resolve_distro(distro)

        if not self._distro_has_rosdep.get(resolved_distro, False):
            return {
                "distro": resolved_distro,
                "query": query,
                "has_rosdep": False,
                "total_matches": 0,
                "offset": offset,
                "limit": limit,
                "has_more": False,
                "next_offset": None,
                "results": [],
            }

        conn = self._get_conn()
        where_clauses = ["rd.distro = ?"]
        params: list[Any] = [resolved_distro]

        if used_only:
            where_clauses.append("rd.dependants_count > 0")
        if installer is not None and installer.strip():
            where_clauses.append(
                "EXISTS (SELECT 1 FROM rosdep_installers ri WHERE ri.rosdep_id = rd.id AND ri.installer_lower = LOWER(?))"
            )
            params.append(installer.strip())

        select_cols = (
            "rd.key, rd.description, rd.platforms_json, rd.installers_json, "
            "rd.dependants_json, rd.dependants_count, rd.resolved_json"
        )

        and_q, or_q = build_fts_queries(query)

        def _fetch_fts(fts_expr: str) -> list[sqlite3.Row]:
            sql = (
                f"SELECT {select_cols}, bm25(rosdeps_fts, 0.0, 12.0, 6.0, 5.0, 3.0) AS raw_bm25 "
                "FROM rosdeps_fts "
                "JOIN rosdeps rd ON rd.id = rosdeps_fts.rowid "
                f"WHERE rosdeps_fts MATCH ? AND {' AND '.join(where_clauses)}"
            )
            return conn.execute(sql, [fts_expr, *params]).fetchall()

        if and_q is None:
            sql = f"SELECT {select_cols}, 0.0 AS raw_bm25 FROM rosdeps rd WHERE {' AND '.join(where_clauses)}"
            rows = conn.execute(sql, params).fetchall()
        else:
            rows = _fetch_fts(and_q)
            if not rows and or_q and or_q != and_q:
                rows = _fetch_fts(or_q)

        os_n = os_name.strip() if (os_name and os_name.strip()) else None
        os_v = os_version.strip() if (os_version and os_version.strip()) else None

        scored: list[tuple[float, str, sqlite3.Row]] = []
        for r in rows:
            if os_n is not None or os_v is not None:
                resolved_map = json.loads(r["resolved_json"])
                if not matches_rosdep_os_filter(resolved_map, os_n, os_v):
                    continue
            feat = RosdepScoreFeatures(
                key=r["key"],
                dependants_count=r["dependants_count"],
                raw_bm25=float(r["raw_bm25"]),
            )
            score = self.scorer.score_rosdep(feat, query)
            scored.append((score, r["key"], r))

        # Deterministic ordering across pages: (score DESC, key ASC)
        scored.sort(key=lambda x: (-x[0], x[1]))
        page_rows, has_more, next_offset = self._paginate_slice(scored, offset, limit)
        results = [
            {
                "key": r["key"],
                "description": r["description"],
                "platforms": json.loads(r["platforms_json"]),
                "installers": json.loads(r["installers_json"]),
                "dependants_count": r["dependants_count"],
                "sample_packages": json.loads(r["dependants_json"])[:5],
                "score": score,
            }
            for score, _key, r in page_rows
        ]
        return {
            "distro": resolved_distro,
            "query": query,
            "has_rosdep": True,
            "total_matches": len(scored),
            "offset": offset,
            "limit": limit,
            "has_more": has_more,
            "next_offset": next_offset,
            "results": results,
        }

    # ------------------------------------------------------------------
    # Tool 13: get_system_dependency (New)
    # ------------------------------------------------------------------

    def get_system_dependency(
        self,
        key: str,
        *,
        os_name: str | None = None,
        os_version: str | None = None,
        distro: str | None = None,
        dependants_limit: int = 100,
        dependants_offset: int = 0,
    ) -> dict[str, Any]:
        self._validate_pagination(
            dependants_limit,
            dependants_offset,
            max_limit=500,
            limit_name="dependants_limit",
            offset_name="dependants_offset",
        )
        resolved_distro = self.resolve_distro(distro)
        if not self._distro_has_rosdep.get(resolved_distro, False):
            raise NotFoundError(
                f"Distro '{resolved_distro}' does not contain rosdep_resources"
            )

        conn = self._get_conn()
        r = conn.execute(
            "SELECT rd.key, rd.description, rd.platforms_json, rd.installers_json, "
            "rd.dependants_json, rd.resolved_json, rr.raw_json "
            "FROM rosdeps rd LEFT JOIN rosdep_raw rr ON rr.rosdep_id = rd.id "
            "WHERE rd.distro = ? AND rd.key = ?",
            (resolved_distro, key),
        ).fetchone()
        if r is None:
            raise NotFoundError(
                f"System dependency '{key}' not found in distro '{resolved_distro}'"
            )

        resolved_map = json.loads(r["resolved_json"])
        os_n = os_name.strip() if (os_name and os_name.strip()) else None
        os_v = os_version.strip() if (os_version and os_version.strip()) else None
        filtered_resolved = filter_rosdep_resolved(resolved_map, os_n, os_v)

        all_dependants: list[str] = json.loads(r["dependants_json"])
        dep_page, dep_has_more, dep_next_offset = self._paginate_slice(
            all_dependants, dependants_offset, dependants_limit
        )

        return {
            "distro": resolved_distro,
            "key": r["key"],
            "description": r["description"],
            "platforms": json.loads(r["platforms_json"]),
            "installers": json.loads(r["installers_json"]),
            "resolved": filtered_resolved,
            "raw": json.loads(r["raw_json"]) if r["raw_json"] else None,
            "dependants": {
                "total_dependants": len(all_dependants),
                "offset": dependants_offset,
                "limit": dependants_limit,
                "has_more": dep_has_more,
                "next_offset": dep_next_offset,
                "packages": dep_page,
            },
        }
