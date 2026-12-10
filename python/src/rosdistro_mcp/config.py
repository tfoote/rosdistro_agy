"""Configuration, URL derivation, and default distribution resolution."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
import sys
from typing import Sequence
from urllib.parse import urljoin, urlsplit, urlunsplit

DEFAULT_INDEX_URL = "https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml"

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
    refresh_interval: int = 900
    schema_path: Path | None = None
    prebuilt_path: Path | None = None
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
