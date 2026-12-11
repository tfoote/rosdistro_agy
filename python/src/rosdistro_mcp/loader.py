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

"""Cache discovery, HTTP ETag/Last-Modified polling, local mtime/SHA-256 tracking, and validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import gzip
import hashlib
import logging
from pathlib import Path
import time
from typing import TYPE_CHECKING, Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from rosdistro_mcp.config import (
    ACTIVE_ROS2_STATUSES,
    DistroMetadata,
    ServerConfig,
    derive_extended_cache_url,
    is_format3_json_path,
    resolve_relative_url,
)
from rosdistro_mcp.validation import (
    CacheValidationError,
    SchemaValidator,
    load_and_validate_cache_bytes,
    parse_yaml_bytes,
)

if TYPE_CHECKING:
    from rosdistro_mcp.ingestion import DistroData

logger = logging.getLogger(__name__)

_EXT_JSON_SUFFIX = "-extended-cache.json"
_EXT_GZ_SUFFIX = "-extended-cache.json.gz"
_LOCAL_MTIME_RACY_NS = 2_000_000_000


def _is_mtime_racy(mtime_ns: int) -> bool:
    age_ns = time.time_ns() - mtime_ns
    return age_ns < _LOCAL_MTIME_RACY_NS


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class CacheTarget:
    distro: str
    location: str  # http(s)://..., file://..., or local filesystem path
    meta: DistroMetadata | None
    is_http: bool
    is_gzip_hint: bool | None = None


@dataclass
class CachedEntry:
    sha256: str
    etag: str | None = None
    last_modified: str | None = None
    mtime_ns: int | None = None
    file_size: int | None = None
    distro_data: DistroData | None = None


@dataclass
class IndexCacheState:
    etag: str | None = None
    last_modified: str | None = None
    mtime_ns: int | None = None
    file_size: int | None = None
    parsed: dict[str, Any] | None = None


@dataclass
class LoadResult:
    changed: bool
    distros: list[DistroData] = field(default_factory=list)
    loaded_at: str = ""


def _is_http_url(url: str) -> bool:
    return url.startswith(("http://", "https://"))


def _local_path_from_location(location: str) -> Path:
    if location.startswith("file://"):
        return Path(urlsplit(location).path)
    return Path(location)


def _discover_cache_dir_targets(config: ServerConfig) -> list[CacheTarget]:
    """Scan --cache-dir ONLY for <distro>-extended-cache.json(.gz), preferring .json over .json.gz."""
    assert config.cache_dir is not None
    cache_dir = config.cache_dir
    if not cache_dir.is_dir():
        raise CacheValidationError(f"Cache directory does not exist: {cache_dir}", source=str(cache_dir))

    discovered: dict[str, tuple[Path, bool]] = {}  # distro -> (path, is_gz)
    for p in sorted(cache_dir.iterdir()):
        if not p.is_file():
            continue
        name = p.name
        if name.endswith(_EXT_JSON_SUFFIX):
            distro = name[: -len(_EXT_JSON_SUFFIX)]
            if distro:
                # Prefer uncompressed .json over .json.gz (contract §1.2)
                discovered[distro] = (p, False)
        elif name.endswith(_EXT_GZ_SUFFIX):
            distro = name[: -len(_EXT_GZ_SUFFIX)]
            if distro and distro not in discovered:
                discovered[distro] = (p, True)

    requested = config.requested_distros
    if requested is not None:
        missing = [d for d in requested if d not in discovered]
        if missing:
            raise CacheValidationError(
                f"Requested distro(s) not found in {cache_dir}: {', '.join(missing)}",
                source=str(cache_dir),
            )
        selected_names = sorted(set(requested))
    else:
        selected_names = sorted(discovered.keys())

    if not selected_names:
        raise CacheValidationError(
            f"No *-extended-cache.json(.gz) files found in {cache_dir}",
            source=str(cache_dir),
        )

    targets: list[CacheTarget] = []
    for distro in selected_names:
        path, is_gz = discovered[distro]
        # In standalone --cache-dir mode, pass meta=None so ingestion reads self-describing
        # top-level metadata from the Format 3 JSON first before falling back to heuristics.
        targets.append(
            CacheTarget(
                distro=distro,
                location=str(path),
                meta=None,
                is_http=False,
                is_gzip_hint=is_gz,
            )
        )
    return targets


def _parse_index_targets(
    index_url: str,
    index_data: dict[str, Any],
    config: ServerConfig,
) -> list[CacheTarget]:
    if not isinstance(index_data, dict):
        raise CacheValidationError("Index file root must be a YAML mapping", source=index_url)
    if index_data.get("type") not in (None, "index"):
        raise CacheValidationError(
            f"Unexpected index type: {index_data.get('type')!r}", source=index_url
        )
    version = int(index_data.get("version") or 0)
    if version not in (2, 3, 4):
        raise CacheValidationError(f"Unsupported index version: {version!r}", source=index_url)

    distributions = index_data.get("distributions")
    if not isinstance(distributions, dict) or not distributions:
        raise CacheValidationError("Index contains no distributions", source=index_url)

    requested = config.requested_distros
    if requested is not None:
        missing = [d for d in requested if d not in distributions]
        if missing:
            raise CacheValidationError(
                f"Requested distro(s) not found in index {index_url}: {', '.join(missing)}",
                source=index_url,
            )
        selected_names = sorted(set(requested))
    elif config.select_all_distros:
        selected_names = sorted(str(k) for k in distributions.keys())
    elif version >= 4:
        has_status_fields = any(
            isinstance(v, dict) and ("distribution_type" in v or "distribution_status" in v)
            for v in distributions.values()
        )
        if has_status_fields:
            selected_names = sorted(
                str(k)
                for k, v in distributions.items()
                if isinstance(v, dict)
                and v.get("distribution_type") == "ros2"
                and v.get("distribution_status") in ACTIVE_ROS2_STATUSES
            )
        else:
            selected_names = sorted(str(k) for k in distributions.keys())
    else:
        selected_names = sorted(str(k) for k in distributions.keys())

    if not selected_names:
        raise CacheValidationError(
            f"No matching distributions selected from index {index_url}",
            source=index_url,
        )

    targets: list[CacheTarget] = []
    for distro in selected_names:
        entry = distributions[distro]
        if not isinstance(entry, dict):
            raise CacheValidationError(
                f"Invalid distribution entry for '{distro}'", source=index_url
            )
        ext_url = entry.get("extended_distribution_cache")
        if ext_url:
            raw_rel = str(ext_url)
            if not is_format3_json_path(raw_rel):
                raise CacheValidationError(
                    f"Distribution '{distro}' extended_distribution_cache '{raw_rel}' must end in .json or .json.gz",
                    source=index_url,
                )
        else:
            dist_cache = entry.get("distribution_cache")
            if not dist_cache:
                raise CacheValidationError(
                    f"Distribution '{distro}' has neither extended_distribution_cache nor distribution_cache",
                    source=index_url,
                )
            raw_rel = derive_extended_cache_url(str(dist_cache))

        resolved = resolve_relative_url(index_url, raw_rel)
        py_raw = entry.get("python_version")
        py_val: int | None = None
        if py_raw is not None:
            try:
                py_val = int(py_raw)
            except (TypeError, ValueError):
                py_val = None
        meta = DistroMetadata(
            name=distro,
            distribution_type=entry.get("distribution_type"),
            distribution_status=entry.get("distribution_status"),
            python_version=py_val,
        )
        path_lower = urlsplit(resolved).path.lower()
        is_http = _is_http_url(resolved)
        # For HTTP URLs, auto-detect gzip by magic bytes (`None`) so both raw `.json.gz`
        # payloads and CDN/server `Content-Encoding: gzip` responses work cleanly.
        is_gzip_hint: bool | None = (
            None
            if is_http
            else (
                True
                if path_lower.endswith(".json.gz")
                else (False if path_lower.endswith(".json") else None)
            )
        )
        targets.append(
            CacheTarget(
                distro=distro,
                location=resolved,
                meta=meta,
                is_http=is_http,
                is_gzip_hint=is_gzip_hint,
            )
        )
    return targets


class CacheSourceLoader:
    """Transactional cache source loader with ETag/Last-Modified and mtime/SHA-256 change detection."""

    def __init__(
        self,
        config: ServerConfig,
        validator: SchemaValidator,
        *,
        http_timeout: float = 30.0,
    ) -> None:
        self.config = config
        self.validator = validator
        self.http_timeout = http_timeout
        self._index_state = IndexCacheState()
        self._entries: dict[str, CachedEntry] = {}  # distro -> CachedEntry
        self._loaded_distro_set: frozenset[str] = frozenset()

    def _fetch_http(
        self,
        url: str,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> tuple[bool, bytes | None, str | None, str | None]:
        """Return (not_modified, content_bytes, new_etag, new_last_modified)."""
        headers: dict[str, str] = {"User-Agent": "rosdistro-mcp/0.1.0"}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        req = Request(url, headers=headers)
        try:
            with urlopen(req, timeout=self.http_timeout) as resp:
                status_code = getattr(resp, "status", 200)
                resp_headers = resp.headers
                content = resp.read()
        except HTTPError as exc:
            err_headers = exc.headers
            exc.close()
            if exc.code == 304:
                return (
                    True,
                    None,
                    (err_headers.get("ETag") if err_headers else None) or etag,
                    (err_headers.get("Last-Modified") if err_headers else None) or last_modified,
                )
            raise CacheValidationError(
                f"HTTP {exc.code} fetching {url}", source=url
            ) from exc
        except (URLError, OSError) as exc:
            raise CacheValidationError(f"HTTP fetch failed: {exc}", source=url) from exc

        if status_code != 200:
            raise CacheValidationError(
                f"HTTP {status_code} fetching {url}", source=url
            )
        # Decompress transport-level Content-Encoding: gzip when present (matching HTTP client behavior)
        if resp_headers.get("Content-Encoding", "").strip().lower() == "gzip" and content.startswith(b"\x1f\x8b"):
            try:
                content = gzip.decompress(content)
            except OSError as exc:
                raise CacheValidationError(f"Gzip Content-Encoding decode failed: {exc}", source=url) from exc
        return False, content, resp_headers.get("ETag"), resp_headers.get("Last-Modified")

    def _load_index(
        self,
        index_url: str,
        *,
        force: bool,
    ) -> tuple[dict[str, Any], IndexCacheState]:
        prev = self._index_state
        if _is_http_url(index_url):
            not_mod, content, new_etag, new_lm = self._fetch_http(
                index_url,
                etag=None if force else prev.etag,
                last_modified=None if force else prev.last_modified,
            )
            if not_mod and prev.parsed is not None:
                return prev.parsed, IndexCacheState(
                    etag=new_etag,
                    last_modified=new_lm,
                    parsed=prev.parsed,
                )
            assert content is not None
            parsed = parse_yaml_bytes(content, source_label=index_url)
            if not isinstance(parsed, dict):
                raise CacheValidationError("Index file must be a YAML mapping", source=index_url)
            return parsed, IndexCacheState(
                etag=new_etag,
                last_modified=new_lm,
                parsed=parsed,
            )

        local_path = _local_path_from_location(index_url)
        if not local_path.is_file():
            raise CacheValidationError(f"Index file does not exist: {local_path}", source=index_url)
        st = local_path.stat()
        if (
            not force
            and prev.parsed is not None
            and prev.mtime_ns == st.st_mtime_ns
            and prev.file_size == st.st_size
            and not _is_mtime_racy(st.st_mtime_ns)
        ):
            return prev.parsed, prev
        raw = local_path.read_bytes()
        parsed = parse_yaml_bytes(raw, source_label=str(local_path))
        if not isinstance(parsed, dict):
            raise CacheValidationError("Index file must be a YAML mapping", source=str(local_path))
        return parsed, IndexCacheState(
            mtime_ns=st.st_mtime_ns,
            file_size=st.st_size,
            parsed=parsed,
        )

    def load_all(self, *, force: bool = False) -> LoadResult:
        """Load/poll all configured cache sources transactionally."""
        from rosdistro_mcp.ingestion import ingest_distro_cache

        loaded_at = utc_now_iso()
        staged_index_state = self._index_state
        staged_entries: dict[str, CachedEntry] = {}

        if self.config.index_url is not None or (
            self.config.cache_dir is None and self.config.effective_index_url is not None
        ):
            index_url = self.config.effective_index_url
            assert index_url is not None
            parsed_index, staged_index_state = self._load_index(index_url, force=force)
            targets = _parse_index_targets(index_url, parsed_index, self.config)
        elif self.config.cache_dir is not None:
            targets = _discover_cache_dir_targets(self.config)
        else:
            raise CacheValidationError("No cache source configured (--cache-dir or --index-url)")

        target_distro_set = frozenset(t.distro for t in targets)
        any_changed = force or (target_distro_set != self._loaded_distro_set)

        for target in targets:
            prev = self._entries.get(target.distro)
            if target.is_http:
                not_mod, raw_bytes, new_etag, new_lm = self._fetch_http(
                    target.location,
                    etag=None if force or prev is None else prev.etag,
                    last_modified=None if force or prev is None else prev.last_modified,
                )
                if not_mod and prev is not None and prev.distro_data is not None:
                    staged_entries[target.distro] = CachedEntry(
                        sha256=prev.sha256,
                        etag=new_etag,
                        last_modified=new_lm,
                        distro_data=prev.distro_data,
                    )
                    continue

                assert raw_bytes is not None
                digest = hashlib.sha256(raw_bytes).hexdigest()
                if not force and prev is not None and prev.sha256 == digest and prev.distro_data is not None:
                    staged_entries[target.distro] = CachedEntry(
                        sha256=digest,
                        etag=new_etag,
                        last_modified=new_lm,
                        distro_data=prev.distro_data,
                    )
                    continue

                cache_dict = load_and_validate_cache_bytes(
                    raw_bytes,
                    self.validator,
                    source_label=f"{target.distro} ({target.location})",
                    is_gzip=target.is_gzip_hint,
                )
                distro_data = ingest_distro_cache(
                    target.distro, cache_dict, meta=target.meta
                )
                staged_entries[target.distro] = CachedEntry(
                    sha256=digest,
                    etag=new_etag,
                    last_modified=new_lm,
                    distro_data=distro_data,
                )
                any_changed = True
            else:
                local_path = _local_path_from_location(target.location)
                if not local_path.is_file():
                    raise CacheValidationError(
                        f"Cache file does not exist: {local_path}",
                        source=f"{target.distro} ({local_path})",
                    )
                st = local_path.stat()
                if (
                    not force
                    and prev is not None
                    and prev.distro_data is not None
                    and prev.mtime_ns == st.st_mtime_ns
                    and prev.file_size == st.st_size
                    and not _is_mtime_racy(st.st_mtime_ns)
                ):
                    staged_entries[target.distro] = prev
                    continue

                raw_bytes = local_path.read_bytes()
                digest = hashlib.sha256(raw_bytes).hexdigest()
                if (
                    not force
                    and prev is not None
                    and prev.distro_data is not None
                    and prev.sha256 == digest
                ):
                    staged_entries[target.distro] = CachedEntry(
                        sha256=digest,
                        mtime_ns=st.st_mtime_ns,
                        file_size=st.st_size,
                        distro_data=prev.distro_data,
                    )
                    continue

                cache_dict = load_and_validate_cache_bytes(
                    raw_bytes,
                    self.validator,
                    source_label=f"{target.distro} ({local_path})",
                    is_gzip=target.is_gzip_hint,
                )
                distro_data = ingest_distro_cache(
                    target.distro, cache_dict, meta=target.meta
                )
                staged_entries[target.distro] = CachedEntry(
                    sha256=digest,
                    mtime_ns=st.st_mtime_ns,
                    file_size=st.st_size,
                    distro_data=distro_data,
                )
                any_changed = True

        # Commit staged metadata ONLY after every distro succeeded validation
        self._index_state = staged_index_state
        self._entries = staged_entries
        self._loaded_distro_set = target_distro_set

        if not any_changed:
            return LoadResult(changed=False, distros=[], loaded_at=loaded_at)

        distros = [
            staged_entries[name].distro_data
            for name in sorted(staged_entries.keys())
            if staged_entries[name].distro_data is not None
        ]
        return LoadResult(changed=True, distros=distros, loaded_at=loaded_at)

    def validate_only(self) -> list[str]:
        """Validate either explicit positional files or discovered sources without building SQLite."""
        validated: list[str] = []
        if self.config.validate_files:
            for p in self.config.validate_files:
                if not p.is_file():
                    raise CacheValidationError("File does not exist", source=str(p))
                if not is_format3_json_path(p.name):
                    raise CacheValidationError(
                        f"Unsupported Format 3 cache file '{p.name}'; only .json and .json.gz are accepted",
                        source=str(p),
                    )
                raw = p.read_bytes()
                is_gz = p.name.lower().endswith(".json.gz")
                load_and_validate_cache_bytes(raw, self.validator, source_label=str(p), is_gzip=is_gz)
                validated.append(str(p))
            return validated

        if self.config.index_url is not None or (
            self.config.cache_dir is None and self.config.effective_index_url is not None
        ):
            index_url = self.config.effective_index_url
            assert index_url is not None
            parsed_index, _ = self._load_index(index_url, force=True)
            targets = _parse_index_targets(index_url, parsed_index, self.config)
        elif self.config.cache_dir is not None:
            targets = _discover_cache_dir_targets(self.config)
        else:
            raise CacheValidationError(
                "Provide positional cache files, --cache-dir, or --index-url with --validate-only"
            )

        for target in targets:
            if target.is_http:
                _, raw_bytes, _, _ = self._fetch_http(target.location)
                assert raw_bytes is not None
            else:
                local_path = _local_path_from_location(target.location)
                if not local_path.is_file():
                    raise CacheValidationError(
                        f"Cache file does not exist: {local_path}",
                        source=f"{target.distro} ({local_path})",
                    )
                raw_bytes = local_path.read_bytes()
            load_and_validate_cache_bytes(
                raw_bytes,
                self.validator,
                source_label=f"{target.distro} ({target.location})",
                is_gzip=target.is_gzip_hint,
            )
            validated.append(f"{target.distro}: {target.location}")
        return validated
