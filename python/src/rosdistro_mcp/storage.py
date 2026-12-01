"""SQLite + FTS5 index compiler and thread-safe read-only query store."""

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
from rosdistro_mcp.ingestion import DEP_ROLES, DistroData
from rosdistro_mcp.scoring import (
    InterfaceScoreFeatures,
    PackageScoreFeatures,
    RepoScoreFeatures,
    RosQualityScorer,
    SearchScorer,
    parse_iso_timestamp,
)
from rosdistro_mcp.tokenizer import build_fts_queries, tokenize_for_index

INDEX_SCHEMA_VERSION = "1"
README_INDEX_MAX_CHARS = 8000

VALID_DIRECTIONS = frozenset({"forward", "reverse", "both"})
VALID_INTERFACE_KINDS = frozenset({"msg", "srv", "action", "launch"})


class QueryError(Exception):
    """Base domain error raised by SQLiteQueryStore."""

    code: str = "ERROR"


class NotFoundError(QueryError):
    code = "NOT_FOUND"


class InvalidArgumentError(QueryError):
    code = "INVALID_ARGUMENT"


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
    core_tier TEXT,
    plugins_json TEXT NOT NULL,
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
    readme_browse_uri TEXT,
    readme_raw_uri TEXT,
    has_changelog INTEGER NOT NULL,
    changelog_source TEXT,
    changelog_truncated INTEGER NOT NULL,
    changelog_browse_uri TEXT,
    changelog_raw_uri TEXT,
    has_contributing INTEGER NOT NULL,
    contributing_truncated INTEGER NOT NULL,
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
    raw_uri TEXT
);
CREATE INDEX idx_interfaces_distro_kind ON interfaces(distro, kind);
CREATE INDEX idx_interfaces_pkg_id ON interfaces(pkg_id);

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

        # Compute deterministic reference_time for recency scoring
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
        iface_fts_rows: list[tuple[Any, ...]] = []

        repo_id = 0
        pkg_id = 0
        iface_id = 0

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
                    k: [
                        {
                            "path": i.path,
                            "name": i.name,
                            "browse_uri": i.browse_uri,
                            "raw_uri": i.raw_uri,
                        }
                        for i in v
                    ]
                    for k, v in p.interfaces.items()
                }
                msg_count = len(p.interfaces["msg_files"])
                srv_count = len(p.interfaces["srv_files"])
                action_count = len(p.interfaces["action_files"])
                launch_count = len(p.interfaces["launch_files"])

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
                        p.core_tier,
                        json.dumps(p.plugins, separators=(",", ":")),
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
                        p.readme_browse_uri,
                        p.readme_raw_uri,
                        1 if p.changelog else 0,
                        p.changelog_source,
                        1 if p.changelog_truncated else 0,
                        p.changelog_browse_uri,
                        p.changelog_raw_uri,
                        1 if p.contributing else 0,
                        1 if p.contributing_truncated else 0,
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

                all_iface_names: list[str] = []
                for field_key in ("msg_files", "srv_files", "action_files", "launch_files"):
                    for iface in p.interfaces[field_key]:
                        iface_id += 1
                        all_iface_names.append(iface.name)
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
                            )
                        )

                people_text = " ".join(
                    [m["name"] for m in p.maintainers if m.get("name")]
                    + [a["name"] for a in p.authors if a.get("name")]
                )
                plugins_text = " ".join(
                    f"{pl.get('tag', '')} {pl.get('plugin', '')}" for pl in p.plugins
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
                        tokenize_for_index(" ".join(all_iface_names)),
                        tokenize_for_index(desc_combined),
                        tokenize_for_index(p.readme, max_chars=README_INDEX_MAX_CHARS),
                        tokenize_for_index(people_text),
                        tokenize_for_index(plugins_text),
                    )
                )

        conn.executemany(
            "INSERT INTO distros VALUES (?,?,?,?,?,?,?,?,?,?)", distro_rows
        )
        conn.executemany(
            "INSERT INTO repos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            repo_rows,
        )
        conn.executemany("INSERT INTO repo_tags VALUES (?,?)", repo_tag_rows)
        conn.executemany(
            "INSERT INTO repos_fts(rowid, distro, name_tokens, tags_tokens, description_tokens, packages_tokens) VALUES (?,?,?,?,?,?)",
            repo_fts_rows,
        )
        conn.executemany(
            "INSERT INTO packages VALUES (" + ",".join(["?"] * 54) + ")",
            pkg_rows,
        )
        conn.executemany("INSERT INTO package_docs VALUES (?,?,?,?)", pkg_doc_rows)
        conn.executemany("INSERT INTO package_tags VALUES (?,?)", pkg_tag_rows)
        conn.executemany(
            "INSERT INTO packages_fts(rowid, distro, name_tokens, repo_tokens, tags_tokens, interfaces_tokens, description_tokens, readme_tokens, people_tokens, plugins_tokens) VALUES (?,?,?,?,?,?,?,?,?,?)",
            pkg_fts_rows,
        )
        conn.executemany(
            "INSERT INTO interfaces VALUES (?,?,?,?,?,?,?,?,?,?)",
            iface_rows,
        )
        conn.executemany(
            "INSERT INTO interfaces_fts(rowid, distro, kind, name_tokens, path_tokens, package_tokens) VALUES (?,?,?,?,?,?)",
            iface_fts_rows,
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

        # Validate DB integrity and read cached snapshot metadata once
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
        self.distros: list[str] = [
            row[0] for row in conn.execute("SELECT name FROM distros ORDER BY name").fetchall()
        ]
        self._distro_set: frozenset[str] = frozenset(self.distros)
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

    # ------------------------------------------------------------------
    # Tool 1: list_distros
    # ------------------------------------------------------------------

    def list_distros(self) -> dict[str, Any]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM distros ORDER BY name"
        ).fetchall()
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
                    "release_platforms": json.loads(r["release_platforms_json"]),
                    "config_summary": json.loads(r["config_summary_json"]),
                    "last_updated": r["last_updated"],
                }
            )
        return {
            "default_distro": self.default_distro,
            "distros": out,
        }

    @staticmethod
    def _validate_pagination(limit: int, offset: int, *, max_limit: int) -> None:
        if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0 or limit > max_limit:
            raise InvalidArgumentError(
                f"limit must be an integer between 1 and {max_limit}, got {limit!r}"
            )
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise InvalidArgumentError(
                f"offset must be an integer >= 0, got {offset!r}"
            )

    @staticmethod
    def _paginate_slice(items: list[Any], offset: int, limit: int) -> tuple[list[Any], bool, int | None]:
        total = len(items)
        page = items[offset : offset + limit]
        has_more = (offset + len(page)) < total
        next_offset = (offset + len(page)) if has_more else None
        return page, has_more, next_offset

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
        if tag is not None and tag.strip():
            where_clauses.append(
                "EXISTS (SELECT 1 FROM package_tags pt WHERE pt.pkg_id = p.id AND pt.tag_lower = LOWER(?))"
            )
            params.append(tag.strip())

        select_cols = (
            "p.name, p.version, p.repo, p.description, p.build_type, p.licenses_json, "
            "p.maintainers_json, p.released, p.is_deprecated, p.core_tier, p.repo_stars, "
            "p.repo_tags_json, p.dependants_count, p.repo_last_commit_time, "
            "p.msg_count, p.srv_count, p.action_count, p.launch_count"
        )

        and_q, or_q = build_fts_queries(query)

        def _fetch_fts(fts_expr: str) -> list[sqlite3.Row]:
            sql = (
                f"SELECT {select_cols}, "
                "bm25(packages_fts, 0.0, 10.0, 4.0, 6.0, 5.0, 5.0, 2.0, 1.5, 1.5) AS raw_bm25 "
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
            "core_tier": r["core_tier"],
            "plugins": json.loads(r["plugins_json"]),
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
                "readme_source": r["readme_source"],
                "has_changelog": bool(r["has_changelog"]),
                "changelog_truncated": bool(r["changelog_truncated"]),
                "has_contributing": bool(r["has_contributing"]),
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
            "p.has_readme, p.readme_source, p.readme_truncated, p.readme_browse_uri, p.readme_raw_uri, "
            "p.has_changelog, p.changelog_source, p.changelog_truncated, p.changelog_browse_uri, p.changelog_raw_uri, "
            "p.has_contributing, p.contributing_truncated, p.contributing_browse_uri, p.contributing_raw_uri, "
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
                    "content": None,
                    "browse_uri": None,
                    "raw_uri": None,
                }
            return {
                "present": True,
                "source": source,
                "truncated": truncated,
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
                r["readme"],
                r["readme_browse_uri"],
                r["readme_raw_uri"],
            ),
            "changelog": _doc_block(
                include_changelog,
                bool(r["has_changelog"]),
                r["changelog_source"],
                bool(r["changelog_truncated"]),
                r["changelog"],
                r["changelog_browse_uri"],
                r["changelog_raw_uri"],
            ),
            "contributing": _doc_block(
                include_contributing,
                bool(r["has_contributing"]),
                "repo_root" if r["has_contributing"] else None,
                bool(r["contributing_truncated"]),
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
            frontier: list[tuple[str, int]] = [(package, 0)]
            q: deque[tuple[str, int]] = deque(frontier)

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
            "i.package, i.repo, i.kind, i.name, i.path, i.browse_uri, i.raw_uri, "
            "p.released, p.is_deprecated, p.dependants_count, p.repo_stars"
        )

        and_q, or_q = build_fts_queries(query)

        def _fetch_fts(fts_expr: str) -> list[sqlite3.Row]:
            sql = (
                f"SELECT {select_cols}, bm25(interfaces_fts, 0.0, 0.0, 10.0, 4.0, 3.0) AS raw_bm25 "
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
        results = [
            {
                "package": r["package"],
                "repo": r["repo"],
                "kind": r["kind"],
                "name": r["name"],
                "path": r["path"],
                "browse_uri": r["browse_uri"],
                "raw_uri": r["raw_uri"],
                "score": score,
            }
            for score, _pkg, _kind, _path, r in page_rows
        ]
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
            "r.tags_json, r.description, r.last_commit_time, r.packages_count, r.packages_json, r.failed"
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
