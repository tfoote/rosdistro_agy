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

"""Deterministic VCS URL synthesis and interface short-name extraction (contract §3.4 & §3.5)."""

from __future__ import annotations

from dataclasses import dataclass
import re
from urllib.parse import urlparse

_SCP_GIT_RE = re.compile(r"^(?:ssh://)?git@([^:/]+):(.+)$")
_SSH_GIT_RE = re.compile(r"^ssh://git@([^/]+)/(.+)$")

_LAUNCH_SUFFIXES: tuple[str, ...] = (
    ".launch.py",
    ".launch.xml",
    ".launch.yaml",
    ".launch.yml",
    ".launch",
    ".py",
    ".xml",
    ".yaml",
    ".yml",
)


@dataclass(frozen=True)
class SynthesizedUrls:
    repo_browse_uri: str
    repo_raw_uri: str | None
    pkg_browse_uri: str
    pkg_raw_uri: str | None
    docs_uri: str
    is_standard_host: bool


def clean_repo_uri(uri: str) -> str:
    """Normalize git@, ssh://git@, git:// and strip trailing / and .git."""
    clean = uri.strip()
    m_ssh = _SSH_GIT_RE.match(clean)
    if m_ssh:
        clean = f"https://{m_ssh.group(1)}/{m_ssh.group(2)}"
    else:
        m_scp = _SCP_GIT_RE.match(clean)
        if m_scp:
            clean = f"https://{m_scp.group(1)}/{m_scp.group(2)}"
        elif clean.startswith("git://"):
            clean = "https://" + clean[len("git://") :]

    clean = clean.rstrip("/")
    if clean.endswith(".git"):
        clean = clean[:-4]
    return clean.rstrip("/")


def synthesize_urls(
    uri: str,
    vcs_type: str,
    browse_ref: str,
    raw_ref: str,
    pkg_path: str = "",
    distro: str = "rolling",
    pkg_name: str = "",
    dist_type: str = "ros2",
) -> SynthesizedUrls:
    """Synthesize browse_uri, raw_uri, and docs_uri deterministically per contract §3.4."""
    _ = vcs_type
    clean = clean_repo_uri(uri)
    parsed = urlparse(clean)
    host = (parsed.hostname or "").lower()
    path = parsed.path.lstrip("/")
    sub = pkg_path.strip("/") if pkg_path and pkg_path != "." else ""

    if host == "github.com":
        repo_browse = f"https://github.com/{path}/tree/{browse_ref}"
        repo_raw: str | None = f"https://raw.githubusercontent.com/{path}/{raw_ref}"
        is_standard = True
    elif host == "gitlab.com" or "gitlab" in host:
        repo_browse = f"https://{host}/{path}/-/tree/{browse_ref}"
        repo_raw = f"https://{host}/{path}/-/raw/{raw_ref}"
        is_standard = True
    elif host == "bitbucket.org":
        repo_browse = f"https://bitbucket.org/{path}/src/{browse_ref}"
        repo_raw = f"https://bitbucket.org/{path}/raw/{raw_ref}"
        is_standard = True
    else:
        repo_browse = clean
        repo_raw = None
        is_standard = False

    if is_standard:
        pkg_browse = f"{repo_browse}/{sub}" if sub else repo_browse
        pkg_raw = f"{repo_raw}/{sub}" if (repo_raw and sub) else repo_raw
    else:
        pkg_browse = repo_browse
        pkg_raw = repo_raw

    if dist_type == "ros1":
        docs_uri = f"https://docs.ros.org/en/{distro}/api/{pkg_name}/html/"
    else:
        docs_uri = f"https://docs.ros.org/en/{distro}/p/{pkg_name}/"

    return SynthesizedUrls(
        repo_browse_uri=repo_browse,
        repo_raw_uri=repo_raw,
        pkg_browse_uri=pkg_browse,
        pkg_raw_uri=pkg_raw,
        docs_uri=docs_uri,
        is_standard_host=is_standard,
    )


def make_file_urls(
    base_browse_uri: str,
    base_raw_uri: str | None,
    is_standard_host: bool,
    rel_path: str,
) -> tuple[str, str | None]:
    """Synthesize file-level browse_uri and raw_uri given a base repo or package URL."""
    rel = rel_path.lstrip("/")
    browse_uri = f"{base_browse_uri}/{rel}" if is_standard_host else base_browse_uri
    raw_uri = f"{base_raw_uri}/{rel}" if base_raw_uri else None
    return browse_uri, raw_uri


def looks_like_rst(content: str) -> bool:
    """Heuristic RST detection per contract §3.4."""
    return ".. " in content or "`_" in content or "::\n" in content


def infer_doc_filename(
    doc_kind: str,
    content: str,
    source: str | None,
    explicit_filename: str | None = None,
) -> str:
    """Infer cached documentation filename for browse/raw URL synthesis.

    Prefers an explicit filename recorded in Format 3 metadata (`readme_filename` /
    `contributing_filename`) whenever provided and non-empty, falling back to the
    RST content heuristic only when absent.
    """
    if isinstance(explicit_filename, str) and explicit_filename.strip():
        return explicit_filename.strip()
    if doc_kind == "changelog":
        return "CHANGELOG.rst"
    if doc_kind == "contributing":
        return "CONTRIBUTING.rst" if looks_like_rst(content) else "CONTRIBUTING.md"
    # readme
    if source == "repo_root":
        return "README.rst" if looks_like_rst(content) else "README.md"
    return "README.md"


def short_iface_name(kind: str, rel_path: str) -> str:
    """Extract interface short name per contract §3.5."""
    fname = rel_path.rsplit("/", 1)[-1]
    if kind in ("msg", "srv", "action"):
        ext = "." + kind
        return fname[: -len(ext)] if fname.endswith(ext) else fname
    for suffix in _LAUNCH_SUFFIXES:
        if fname.endswith(suffix):
            return fname[: -len(suffix)]
    return fname
