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

"""ROS identifier tokenization and safe SQLite FTS5 query construction."""

from __future__ import annotations

import re

# Split raw text into alphanumeric words (splitting on _, -, /, ., :, whitespace, punctuation)
_RAW_WORD_RE = re.compile(r"[A-Za-z0-9]+")

# Split CamelCase & letter/digit transitions:
# e.g., PointCloud2 -> Point, Cloud, 2; XMLParser -> XML, Parser; nav2 -> nav, 2
_CAMEL_PART_RE = re.compile(
    r"[A-Z]+(?=[A-Z][a-z]|[0-9]|$)|[A-Z]?[a-z]+|[0-9]+"
)

# Leading alphabetic prefix before trailing digits: PointCloud2 -> pointcloud
_ALPHA_PREFIX_RE = re.compile(r"^([A-Za-z]+)([0-9]+)$")

# Whitespace-delimited user query chunk splitting (keeps snake_case/CamelCase intact initially)
_QUERY_CHUNK_RE = re.compile(r"\S+")


def expand_word(word: str) -> list[str]:
    """Expand a single alphanumeric token into lowercase exact + CamelCase/digit sub-tokens."""
    if not word:
        return []
    lower = word.lower()
    out: list[str] = [lower]
    seen = {lower}

    # Add letters-only prefix for tokens like PointCloud2 -> pointcloud, nav2 -> nav
    m_alpha = _ALPHA_PREFIX_RE.match(word)
    if m_alpha:
        prefix = m_alpha.group(1).lower()
        if len(prefix) >= 2 and prefix not in seen:
            seen.add(prefix)
            out.append(prefix)

    # Split CamelCase & digit boundaries
    parts = _CAMEL_PART_RE.findall(word)
    if len(parts) > 1:
        for p in parts:
            pl = p.lower()
            if pl not in seen:
                seen.add(pl)
                out.append(pl)

    return out


def tokenize_for_index(text: str | None, *, max_chars: int | None = None) -> str:
    """Produce space-separated pre-tokenized text for SQLite FTS5 indexing.

    Splits snake_case, kebab-case, slashes, dots, CamelCase, and digit boundaries
    while preserving whole normalized tokens so both exact and sub-token queries match.
    """
    if not text:
        return ""
    src = text[:max_chars] if max_chars is not None else text
    tokens: list[str] = []
    for match in _RAW_WORD_RE.finditer(src):
        tokens.extend(expand_word(match.group(0)))
    return " ".join(tokens)


def extract_query_terms(raw_query: str) -> list[str]:
    """Extract normalized alphanumeric terms from a query (for overlap/exact boosts)."""
    if not raw_query:
        return []
    terms: list[str] = []
    seen: set[str] = set()
    for match in _RAW_WORD_RE.finditer(raw_query):
        for tok in expand_word(match.group(0)):
            if tok not in seen:
                seen.add(tok)
                terms.append(tok)
    return terms


def _fts_quote(token: str) -> str:
    # Tokens are strictly [a-z0-9]+, so quoting is completely injection-safe.
    escaped = token.replace('"', '""')
    return f'"{escaped}"'


def build_fts_queries(raw_query: str) -> tuple[str | None, str | None]:
    """Build safe FTS5 (and_query, or_query) expressions from an arbitrary user query.

    Each whitespace-delimited query word becomes a concept group:
    - If a word contains separators (`nav2_bt_navigator`, `std_msgs/Header`), its parts
      are AND-ed inside the group.
    - If an alphanumeric word splits via CamelCase (`PointCloud2`), we accept either the
      whole token OR the conjunction of its CamelCase sub-parts (with prefix matching on
      longer words so `apriltag` matches `apriltagdetection`).

    Returns `(and_query, or_query)`. Both are `None` if the query has no searchable tokens.
    """
    if not raw_query or not raw_query.strip():
        return None, None

    groups: list[str] = []
    or_terms: list[str] = []
    seen_or: set[str] = set()

    for chunk in _QUERY_CHUNK_RE.findall(raw_query):
        words = _RAW_WORD_RE.findall(chunk)
        if not words:
            continue

        word_exprs: list[str] = []
        for w in words:
            lower = w.lower()
            parts = [p.lower() for p in _CAMEL_PART_RE.findall(w)]
            use_prefix = len(lower) >= 4
            whole_expr = f"{_fts_quote(lower)}*" if use_prefix else _fts_quote(lower)

            if lower not in seen_or:
                seen_or.add(lower)
                or_terms.append(whole_expr)

            if len(parts) > 1:
                sub_exprs: list[str] = []
                for p in parts:
                    pe = _fts_quote(p)
                    sub_exprs.append(pe)
                    if len(p) >= 2 and p not in seen_or:
                        seen_or.add(p)
                        or_terms.append(pe)
                # Match either the full identifier or all CamelCase parts
                word_exprs.append(f"({whole_expr} OR ({' AND '.join(sub_exprs)}))")
            else:
                word_exprs.append(whole_expr)

        if len(word_exprs) == 1:
            groups.append(word_exprs[0])
        else:
            groups.append(f"({' AND '.join(word_exprs)})")

    if not groups:
        return None, None

    and_query = " AND ".join(groups)
    or_query = " OR ".join(or_terms) if len(or_terms) > 1 else and_query
    return and_query, or_query
