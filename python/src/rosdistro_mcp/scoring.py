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

"""Search scoring and backend protocols with ROS-aware quality ranking (contract §7)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
from typing import Any, Protocol

from rosdistro_mcp.tokenizer import extract_query_terms


def parse_iso_timestamp(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        cleaned = ts.strip()
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


@dataclass(frozen=True)
class PackageScoreFeatures:
    name: str
    repo: str
    released: bool
    is_deprecated: bool
    dependants_count: int
    stars: int | None
    core_tier: str | None
    last_commit_time: str | None
    tags: tuple[str, ...]
    raw_bm25: float  # negative from SQLite FTS5 bm25(), or 0.0 for empty query


@dataclass(frozen=True)
class RepoScoreFeatures:
    name: str
    released: bool
    stars: int | None
    packages_count: int
    last_commit_time: str | None
    failed: bool
    raw_bm25: float


@dataclass(frozen=True)
class InterfaceScoreFeatures:
    name: str
    path: str
    package: str
    released: bool
    is_deprecated: bool
    dependants_count: int
    stars: int | None
    raw_bm25: float


@dataclass(frozen=True)
class PluginScoreFeatures:
    name: str
    plugin_type: str
    base_class_type: str
    package: str
    released: bool
    is_deprecated: bool
    dependants_count: int
    stars: int | None
    raw_bm25: float


@dataclass(frozen=True)
class RosdepScoreFeatures:
    key: str
    dependants_count: int
    raw_bm25: float


class SearchScorer(Protocol):
    """Pluggable scorer protocol (supports future hybrid BM25 + local embedding RRF)."""

    def score_package(
        self,
        features: PackageScoreFeatures,
        query: str,
        reference_dt: datetime,
    ) -> float: ...

    def score_repo(
        self,
        features: RepoScoreFeatures,
        query: str,
        reference_dt: datetime,
    ) -> float: ...

    def score_interface(
        self,
        features: InterfaceScoreFeatures,
        query: str,
    ) -> float: ...

    def score_plugin(
        self,
        features: PluginScoreFeatures,
        query: str,
    ) -> float: ...

    def score_rosdep(
        self,
        features: RosdepScoreFeatures,
        query: str,
    ) -> float: ...


class SearchBackend(Protocol):
    """Abstract query backend protocol implemented by SQLiteQueryStore."""

    def list_distros(self) -> dict[str, Any]: ...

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
    ) -> dict[str, Any]: ...

    def get_package(self, package: str, distro: str | None = None) -> dict[str, Any]: ...

    def get_package_docs(
        self,
        package: str,
        distro: str | None = None,
        *,
        include_readme: bool = True,
        include_changelog: bool = False,
        include_contributing: bool = False,
    ) -> dict[str, Any]: ...

    def get_package_dependencies(
        self,
        package: str,
        distro: str | None = None,
        *,
        direction: str = "both",
        depth: int = 1,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]: ...

    def search_interfaces(
        self,
        query: str = "",
        distro: str | None = None,
        *,
        kind: str | None = None,
        include_content: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]: ...

    def get_interface_details(
        self,
        package: str,
        path: str,
        distro: str | None = None,
    ) -> dict[str, Any]: ...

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
    ) -> dict[str, Any]: ...

    def get_repo(self, repo: str, distro: str | None = None) -> dict[str, Any]: ...

    def compare_package_distros(self, package: str) -> dict[str, Any]: ...

    def search_plugins(
        self,
        *,
        query: str = "",
        base_class_type: str | None = None,
        package: str | None = None,
        distro: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]: ...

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
    ) -> dict[str, Any]: ...

    def get_system_dependency(
        self,
        key: str,
        *,
        os_name: str | None = None,
        os_version: str | None = None,
        distro: str | None = None,
        dependants_limit: int = 100,
        dependants_offset: int = 0,
    ) -> dict[str, Any]: ...


class RosQualityScorer:
    """Blends SQLite FTS5 BM25 relevance with ROS ecosystem quality signals."""

    DEPRECATED_MULTIPLIER: float = 0.35

    @staticmethod
    def _recency_bonus(last_commit_time: str | None, reference_dt: datetime) -> float:
        commit_dt = parse_iso_timestamp(last_commit_time)
        if commit_dt is None:
            return 0.0
        days_old = max(0.0, (reference_dt - commit_dt).total_seconds() / 86400.0)
        return 1.0 / (1.0 + days_old / 180.0)

    def _package_quality(self, f: PackageScoreFeatures, reference_dt: datetime) -> float:
        released_bonus = 1.5 if f.released else 0.0
        dep_bonus = 1.2 * math.log1p(max(0, f.dependants_count))
        stars_bonus = 0.6 * math.log1p(max(0, f.stars or 0))
        tier_bonus = 0.5 if f.core_tier else 0.0
        recency = self._recency_bonus(f.last_commit_time, reference_dt)
        return released_bonus + dep_bonus + stars_bonus + tier_bonus + recency

    def score_package(
        self,
        features: PackageScoreFeatures,
        query: str,
        reference_dt: datetime,
    ) -> float:
        quality = self._package_quality(features, reference_dt)
        q_clean = query.strip().lower()
        if not q_clean:
            score = quality
            if features.is_deprecated:
                score *= self.DEPRECATED_MULTIPLIER
            return round(score, 4)

        bm25_pos = max(0.0, -features.raw_bm25)
        name_lower = features.name.lower()
        name_terms = set(extract_query_terms(name_lower))
        query_terms = extract_query_terms(q_clean)

        exact_boost = 0.0
        if q_clean == name_lower or q_clean.replace(" ", "_") == name_lower:
            exact_boost = 12.0
        elif query_terms:
            matched_in_name = sum(1 for t in query_terms if t in name_terms)
            if matched_in_name == len(query_terms):
                exact_boost = 7.0
            elif matched_in_name > 0:
                exact_boost = 3.0 * (matched_in_name / len(query_terms))

        tag_set = {t.lower() for t in features.tags}
        tag_boost = 1.5 * sum(1 for t in query_terms if t in tag_set)

        text_score = bm25_pos + exact_boost + tag_boost
        combined = text_score * (1.0 + 0.12 * quality) + 0.15 * quality
        if features.is_deprecated:
            combined *= self.DEPRECATED_MULTIPLIER
        return round(combined, 4)

    def score_repo(
        self,
        features: RepoScoreFeatures,
        query: str,
        reference_dt: datetime,
    ) -> float:
        released_bonus = 1.5 if features.released else 0.0
        stars_bonus = 0.7 * math.log1p(max(0, features.stars or 0))
        pkg_bonus = 0.5 * math.log1p(max(0, features.packages_count))
        recency = self._recency_bonus(features.last_commit_time, reference_dt)
        quality = released_bonus + stars_bonus + pkg_bonus + recency

        q_clean = query.strip().lower()
        if not q_clean:
            score = quality * (0.5 if features.failed else 1.0)
            return round(score, 4)

        bm25_pos = max(0.0, -features.raw_bm25)
        name_lower = features.name.lower()
        exact_boost = 8.0 if q_clean == name_lower else (3.0 if q_clean in name_lower else 0.0)
        combined = (bm25_pos + exact_boost) * (1.0 + 0.12 * quality) + 0.15 * quality
        if features.failed:
            combined *= 0.5
        return round(combined, 4)

    def score_interface(
        self,
        features: InterfaceScoreFeatures,
        query: str,
    ) -> float:
        bm25_pos = max(0.0, -features.raw_bm25)
        q_clean = query.strip().lower()
        name_lower = features.name.lower()
        exact_boost = 0.0
        if q_clean == name_lower:
            exact_boost = 12.0
        elif q_clean and q_clean in name_lower:
            exact_boost = 5.0
        elif q_clean:
            q_terms = extract_query_terms(q_clean)
            n_terms = set(extract_query_terms(name_lower))
            if q_terms and all(t in n_terms for t in q_terms):
                exact_boost = 6.0

        quality = (
            (1.0 if features.released else 0.0)
            + 0.4 * math.log1p(max(0, features.dependants_count))
            + 0.3 * math.log1p(max(0, features.stars or 0))
        )
        score = (bm25_pos + exact_boost) * (1.0 + 0.08 * quality) + 0.1 * quality
        if features.is_deprecated:
            score *= self.DEPRECATED_MULTIPLIER
        return round(score, 4)

    def score_plugin(
        self,
        features: PluginScoreFeatures,
        query: str,
    ) -> float:
        quality = (
            (1.2 if features.released else 0.0)
            + 0.5 * math.log1p(max(0, features.dependants_count))
            + 0.4 * math.log1p(max(0, features.stars or 0))
        )
        q_clean = query.strip().lower()
        if not q_clean:
            score = quality
            if features.is_deprecated:
                score *= self.DEPRECATED_MULTIPLIER
            return round(score, 4)

        bm25_pos = max(0.0, -features.raw_bm25)
        name_lower = features.name.lower()
        type_lower = features.plugin_type.lower()
        base_lower = features.base_class_type.lower()

        exact_boost = 0.0
        if q_clean in (name_lower, type_lower, base_lower):
            exact_boost = 10.0
        elif q_clean in name_lower or q_clean in type_lower or q_clean in base_lower:
            exact_boost = 5.0

        score = (bm25_pos + exact_boost) * (1.0 + 0.08 * quality) + 0.1 * quality
        if features.is_deprecated:
            score *= self.DEPRECATED_MULTIPLIER
        return round(score, 4)

    def score_rosdep(
        self,
        features: RosdepScoreFeatures,
        query: str,
    ) -> float:
        dep_quality = math.log1p(max(0, features.dependants_count))
        q_clean = query.strip().lower()
        if not q_clean:
            return round(float(features.dependants_count) + 0.0, 4)

        bm25_pos = max(0.0, -features.raw_bm25)
        key_lower = features.key.lower()
        exact_boost = 0.0
        if q_clean == key_lower:
            exact_boost = 12.0
        elif q_clean in key_lower:
            exact_boost = 5.0
        score = (bm25_pos + exact_boost) * (1.0 + 0.1 * dep_quality) + 0.2 * dep_quality
        return round(score, 4)
