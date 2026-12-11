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

"""Configuration, URL derivation, and default distribution resolution."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import logging
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence
from urllib.parse import urljoin, urlsplit, urlunsplit

DEFAULT_INDEX_URL = "https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml"
DEFAULT_REFRESH_INTERVAL = 900
PREBUILT_FORMAT_VERSION = 3

DEFAULT_DISTRO_PRIORITY: tuple[str, ...] = (
    "rolling",
    "lyrical",
    "kilted",
    "jazzy",
    "humble",
)

ACTIVE_ROS2_STATUSES: frozenset[str] = frozenset({"active", "rolling", "prerelease"})

KNOWN_ROS1_DISTROS: frozenset[str] = frozenset(
    {
        "boxturtle",
        "cturtle",
        "diamondback",
        "electric",
        "fuerte",
        "groovy",
        "hydro",
        "indigo",
        "jade",
        "kinetic",
        "lunar",
        "melodic",
        "noetic",
    }
)


@dataclass(frozen=True)
class DistroMetadata:
    name: str
    distribution_type: str | None = None
    distribution_status: str | None = None
    python_version: int | None = None


def configure_stderr_logging(level: int = logging.INFO) -> None:
    """Force all Python logging strictly to stderr (required for stdio stdout hygiene)."""
    handler = logging.StreamHandler(stream=sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    logging.basicConfig(level=level, handlers=[handler], force=True)


@dataclass(frozen=True)
class ServerConfig:
    transport: str = "http"
    host: str = "127.0.0.1"
    port: int = 8000
    cache_dir: Path | None = None
    index_url: str | None = None
    distros: str | None = None
    refresh_interval: int = DEFAULT_REFRESH_INTERVAL
    schema_path: Path | None = None
    prebuilt_path: Path | None = None
    data_dir: Path | None = None
    config_file: Path | None = None
    active_profile: str | None = None
    prebuild: bool = False
    validate_only: bool = False
    validate_files: tuple[Path, ...] = ()

    @property
    def effective_index_url(self) -> str | None:
        if self.index_url:
            return self.index_url
        if self.cache_dir is None and self.prebuilt_path is None:
            return DEFAULT_INDEX_URL
        return None

    @property
    def requested_distros(self) -> list[str] | None:
        """Return explicit CSV list of distros, or None for default/all behavior."""
        if not self.distros:
            return None
        raw = self.distros.strip()
        if not raw or raw.lower() == "all":
            return None
        return [d.strip() for d in raw.split(",") if d.strip()]

    @property
    def select_all_distros(self) -> bool:
        return bool(self.distros and self.distros.strip().lower() == "all")

    def source_fingerprint(self, schema_sha256: str) -> str:
        """Deterministic 16-hex-char fingerprint isolating persistent --data-dir caches per fork/distros/schema."""
        h = hashlib.sha256()
        h.update(f"v{PREBUILT_FORMAT_VERSION}\n".encode("utf-8"))
        h.update(schema_sha256.encode("utf-8"))
        h.update(b"\n")
        if self.effective_index_url is not None:
            h.update(b"index:")
            h.update(self.effective_index_url.encode("utf-8"))
            h.update(b"\n")
            if self.cache_dir is not None:
                canon = self.cache_dir.resolve() if self.cache_dir.exists() else self.cache_dir
                h.update(b"cache_overlay:")
                h.update(str(canon).encode("utf-8"))
                h.update(b"\n")
        elif self.cache_dir is not None:
            canon = self.cache_dir.resolve() if self.cache_dir.exists() else self.cache_dir
            h.update(b"cache_dir:")
            h.update(str(canon).encode("utf-8"))
            h.update(b"\n")
        h.update(b"distros:")
        h.update(_normalize_distros_key(self.distros).encode("utf-8"))
        h.update(b"\n")
        return h.hexdigest()[:16]


def sanitize_optional_str(raw: Any) -> str | None:
    """Return trimmed non-empty string, ignoring blank values and unexpanded ${VAR}/<VAR> placeholders."""
    if not isinstance(raw, str):
        return None
    trimmed = raw.strip()
    if not trimmed:
        return None
    if (trimmed.startswith("${") and trimmed.endswith("}")) or (
        trimmed.startswith("<") and trimmed.endswith(">")
    ):
        return None
    return trimmed


def _normalize_distros_key(distros: str | None) -> str:
    cleaned = sanitize_optional_str(distros)
    if not cleaned:
        return "default"
    if cleaned.lower() == "all":
        return "all"
    parts = sorted({p.strip() for p in cleaned.split(",") if p.strip()})
    return ",".join(parts) if parts else "default"


def _resolve_config_path(base_dir: Path, raw: str | None) -> Path | None:
    cleaned = sanitize_optional_str(raw)
    if not cleaned:
        return None
    p = Path(cleaned)
    return p if p.is_absolute() else (base_dir / p)


def resolve_layered_config(
    *,
    transport: str = "http",
    host: str = "127.0.0.1",
    port: int = 8000,
    cache_dir: Path | None = None,
    index_url: str | None = None,
    distros: str | None = None,
    refresh_interval: int | None = None,
    schema_path: Path | None = None,
    prebuilt_path: Path | None = None,
    data_dir: Path | None = None,
    config_file: Path | None = None,
    profile: str | None = None,
    prebuild: bool = False,
    validate_only: bool = False,
    validate_files: tuple[Path, ...] = (),
    env: Mapping[str, str] | None = None,
) -> ServerConfig:
    """Resolve configuration with precedence: CLI flags > env vars > config.json > defaults."""
    env_map: Mapping[str, str] = env if env is not None else {}

    def env_get(key: str) -> str | None:
        return sanitize_optional_str(env_map.get(key))

    eff_data_dir = data_dir
    if eff_data_dir is None:
        raw_dd = env_get("ROSDISTRO_MCP_DATA_DIR")
        if raw_dd:
            eff_data_dir = Path(raw_dd)

    explicit_cfg_path = config_file
    if explicit_cfg_path is None:
        raw_cfg = env_get("ROSDISTRO_MCP_CONFIG")
        if raw_cfg:
            explicit_cfg_path = Path(raw_cfg)

    resolved_cfg_path: Path | None = None
    loaded_cfg: dict[str, Any] | None = None
    cfg_base_dir: Path = Path(".")

    if explicit_cfg_path is not None:
        raw_text = explicit_cfg_path.read_text(encoding="utf-8")
        parsed = json.loads(raw_text)
        if not isinstance(parsed, dict):
            raise ValueError(f"Config file {explicit_cfg_path} must contain a JSON object")
        resolved_cfg_path = explicit_cfg_path
        loaded_cfg = parsed
        cfg_base_dir = explicit_cfg_path.parent
    elif eff_data_dir is not None:
        candidate = eff_data_dir / "config.json"
        if candidate.is_file():
            raw_text = candidate.read_text(encoding="utf-8")
            parsed = json.loads(raw_text)
            if not isinstance(parsed, dict):
                raise ValueError(f"Config file {candidate} must contain a JSON object")
            resolved_cfg_path = candidate
            loaded_cfg = parsed
            cfg_base_dir = eff_data_dir

    requested_profile = sanitize_optional_str(profile) or env_get("ROSDISTRO_MCP_PROFILE")

    active_profile: str | None = None
    cfg_index_url: str | None = None
    cfg_cache_dir: Path | None = None
    cfg_distros: str | None = None
    cfg_refresh_interval: int | None = None
    cfg_prebuilt_path: Path | None = None
    cfg_schema_path: Path | None = None

    if loaded_cfg is not None:
        cfg_index_url = sanitize_optional_str(loaded_cfg.get("index_url"))
        cfg_cache_dir = _resolve_config_path(cfg_base_dir, loaded_cfg.get("cache_dir"))
        cfg_distros = sanitize_optional_str(loaded_cfg.get("distros"))
        if loaded_cfg.get("refresh_interval") is not None:
            cfg_refresh_interval = int(loaded_cfg["refresh_interval"])
        cfg_prebuilt_path = _resolve_config_path(cfg_base_dir, loaded_cfg.get("prebuilt_path"))
        cfg_schema_path = _resolve_config_path(cfg_base_dir, loaded_cfg.get("schema_path"))

        profiles = loaded_cfg.get("profiles") or {}
        if not isinstance(profiles, dict):
            raise ValueError(f"'profiles' in {resolved_cfg_path} must be a JSON object")

        chosen_profile = requested_profile or sanitize_optional_str(loaded_cfg.get("active_profile"))
        if chosen_profile is not None:
            if chosen_profile not in profiles or not isinstance(profiles[chosen_profile], dict):
                raise ValueError(
                    f"Unknown rosdistro-mcp profile '{chosen_profile}' in {resolved_cfg_path} "
                    f"(available profiles: {sorted(profiles.keys())})"
                )
            active_profile = chosen_profile
            prof = profiles[chosen_profile]
            prof_index = sanitize_optional_str(prof.get("index_url"))
            prof_cache = _resolve_config_path(cfg_base_dir, prof.get("cache_dir"))
            prof_prebuilt = _resolve_config_path(cfg_base_dir, prof.get("prebuilt_path"))
            if prof_index is not None or prof_cache is not None or prof_prebuilt is not None:
                cfg_index_url = prof_index
                cfg_cache_dir = prof_cache
                cfg_prebuilt_path = prof_prebuilt
            prof_distros = sanitize_optional_str(prof.get("distros"))
            if prof_distros is not None:
                cfg_distros = prof_distros
            if prof.get("refresh_interval") is not None:
                cfg_refresh_interval = int(prof["refresh_interval"])
            prof_schema = _resolve_config_path(cfg_base_dir, prof.get("schema_path"))
            if prof_schema is not None:
                cfg_schema_path = prof_schema
    elif requested_profile is not None:
        raise ValueError(
            f"Profile '{requested_profile}' was requested, but no config.json file was found "
            "(pass --config-file or --data-dir)"
        )

    env_index = env_get("ROSDISTRO_INDEX_URL")
    raw_env_cache = env_get("ROSDISTRO_MCP_CACHE_DIR")
    env_cache = Path(raw_env_cache) if raw_env_cache else None
    raw_env_prebuilt = env_get("ROSDISTRO_MCP_PREBUILT_PATH")
    env_prebuilt = Path(raw_env_prebuilt) if raw_env_prebuilt else None

    cli_has_source = index_url is not None or cache_dir is not None or prebuilt_path is not None
    env_has_source = env_index is not None or env_cache is not None or env_prebuilt is not None

    if cli_has_source:
        eff_index = sanitize_optional_str(index_url)
        eff_cache = cache_dir
        eff_prebuilt = prebuilt_path
    elif env_has_source:
        eff_index = env_index
        eff_cache = env_cache
        eff_prebuilt = env_prebuilt
    else:
        eff_index = cfg_index_url
        eff_cache = cfg_cache_dir
        eff_prebuilt = cfg_prebuilt_path

    eff_distros = sanitize_optional_str(distros) or env_get("ROSDISTRO_MCP_DISTROS") or cfg_distros

    raw_env_refresh = env_get("ROSDISTRO_MCP_REFRESH_INTERVAL")
    env_refresh: int | None = None
    if raw_env_refresh is not None:
        try:
            env_refresh = int(raw_env_refresh)
        except ValueError as exc:
            raise ValueError(
                f"Invalid ROSDISTRO_MCP_REFRESH_INTERVAL '{raw_env_refresh}' (expected integer)"
            ) from exc

    eff_refresh = (
        refresh_interval
        if refresh_interval is not None
        else (
            env_refresh
            if env_refresh is not None
            else (cfg_refresh_interval if cfg_refresh_interval is not None else DEFAULT_REFRESH_INTERVAL)
        )
    )
    if eff_refresh < 0:
        raise ValueError("--refresh-interval must be >= 0")

    eff_schema = schema_path if schema_path is not None else cfg_schema_path

    return ServerConfig(
        transport=transport,
        host=host,
        port=port,
        cache_dir=eff_cache,
        index_url=eff_index,
        distros=eff_distros,
        refresh_interval=eff_refresh,
        schema_path=eff_schema,
        prebuilt_path=eff_prebuilt,
        data_dir=eff_data_dir,
        config_file=resolved_cfg_path,
        active_profile=active_profile,
        prebuild=prebuild,
        validate_only=validate_only,
        validate_files=validate_files,
    )


def resolve_default_distro(loaded_distros: Sequence[str]) -> str | None:
    """Resolve default distro per contract §1.3."""
    if not loaded_distros:
        return None
    available = set(loaded_distros)
    for candidate in DEFAULT_DISTRO_PRIORITY:
        if candidate in available:
            return candidate
    return sorted(available)[0]


def infer_distribution_type(distro_name: str, explicit_type: str | None = None) -> str:
    """Return explicit distribution_type if provided, else infer ros1 vs ros2."""
    if explicit_type:
        return explicit_type
    if distro_name.lower() in KNOWN_ROS1_DISTROS:
        return "ros1"
    return "ros2"


def infer_python_version(
    distro_name: str,
    explicit_version: int | str | None = None,
    *,
    distribution_type: str | None = None,
) -> int:
    """Return python_version as int, defaulting to 3 for ROS 2 and Noetic."""
    if explicit_version is not None:
        try:
            return int(explicit_version)
        except (TypeError, ValueError):
            pass
    lower = distro_name.lower()
    if (distribution_type == "ros1" or lower in KNOWN_ROS1_DISTROS) and lower != "noetic":
        return 2
    return 3


def is_format3_json_path(url_or_path: str) -> bool:
    """Return True iff the path component ends with .json or .json.gz."""
    path = urlsplit(url_or_path).path.lower()
    return path.endswith(".json") or path.endswith(".json.gz")


def derive_extended_cache_url(distribution_cache_url: str) -> str:
    """Derive Format 3 JSON/gzip extended cache URL from distribution_cache per contract §1.2."""
    parts = urlsplit(distribution_cache_url)
    path = parts.path
    if path.endswith("-cache.yaml.gz"):
        new_path = path[: -len("-cache.yaml.gz")] + "-extended-cache.json.gz"
    elif path.endswith("-cache.yaml"):
        new_path = path[: -len("-cache.yaml")] + "-extended-cache.json"
    elif path.endswith(".yaml.gz"):
        new_path = path[: -len(".yaml.gz")] + "-extended.json.gz"
    elif path.endswith(".yaml"):
        new_path = path[: -len(".yaml")] + "-extended.json"
    else:
        new_path = path + "-extended"
    return urlunsplit((parts.scheme, parts.netloc, new_path, parts.query, parts.fragment))


def resolve_relative_url(base_index_url: str, rel_url: str) -> str:
    """Resolve a cache URL relative to index_url, preserving query params."""
    if rel_url.startswith(("http://", "https://", "file://")):
        return rel_url

    base_parts = urlsplit(base_index_url)
    if base_parts.scheme in ("http", "https"):
        base_no_query = urlunsplit((base_parts.scheme, base_parts.netloc, base_parts.path, "", ""))
        joined = urljoin(base_no_query, rel_url)
        if base_parts.query:
            jp = urlsplit(joined)
            if not jp.query:
                joined = urlunsplit((jp.scheme, jp.netloc, jp.path, base_parts.query, jp.fragment))
        return joined

    if base_parts.scheme == "file":
        base_file = Path(base_parts.path)
        resolved = (base_file.parent / rel_url).resolve()
        return urlunsplit(("file", "", str(resolved), base_parts.query, ""))

    base_file = Path(base_index_url)
    return str((base_file.parent / rel_url).resolve())
