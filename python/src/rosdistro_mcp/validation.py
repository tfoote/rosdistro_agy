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

"""Strict Draft 2020-12 JSON Schema validation and Format 3 JSON/gzip (+ index YAML) loading."""

from __future__ import annotations

import gzip
import hashlib
from importlib import resources
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError
import yaml

_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
GZIP_MAGIC = b"\x1f\x8b"


class CacheValidationError(Exception):
    """Raised when a Format 3 extended cache fails decompression, JSON parse, or schema validation."""

    def __init__(
        self,
        message: str,
        *,
        source: str = "<unknown>",
        json_path: str | None = None,
    ) -> None:
        self.source = source
        self.json_path = json_path
        full = f"{source}"
        if json_path:
            full += f" at {json_path}"
        full += f": {message}"
        super().__init__(full)


def _format_json_path(error: ValidationError) -> str:
    path = "$"
    for elem in error.absolute_path:
        if isinstance(elem, int):
            path += f"[{elem}]"
        else:
            key = str(elem)
            if key.isidentifier():
                path += f".{key}"
            else:
                path += f"[{json.dumps(key)}]"
    return path


def _unwrap_schema_error(error: ValidationError) -> ValidationError:
    """Unwrap nullable `oneOf: [{$ref}, {type: null}]` wrappers to report the specific leaf error."""
    cur = error
    while cur.context:
        non_null = [
            sub
            for sub in cur.context
            if not (sub.validator == "type" and sub.validator_value == "null")
        ]
        candidates = non_null or list(cur.context)
        candidates.sort(
            key=lambda e: (-len(list(e.absolute_path)), str(list(e.absolute_path)), e.message)
        )
        cur = candidates[0]
    return cur


def load_schema_text(schema_path: Path | None = None) -> str:
    """Read raw JSON Schema text from custom path or bundled package schema."""
    if schema_path is not None:
        return schema_path.read_text(encoding="utf-8")
    schema_res = resources.files("rosdistro_mcp.schemas").joinpath("rosdistro_cache_3.schema.json")
    return schema_res.read_text(encoding="utf-8")


def load_schema_dict(schema_path: Path | None = None) -> dict[str, Any]:
    """Load JSON Schema dict from custom path or bundled package schema."""
    raw = load_schema_text(schema_path)
    schema = json.loads(raw)
    if not isinstance(schema, dict):
        raise ValueError("Schema root must be a JSON object")
    Draft202012Validator.check_schema(schema)
    return schema


def _is_non_null_type_schema(branch: Any, defs: dict[str, Any]) -> bool:
    """Return True iff `branch` provably matches only non-null JSON values."""
    if not isinstance(branch, dict):
        return False
    target = branch
    ref = branch.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/") and len(branch) == 1:
        def_name = ref[len("#/$defs/") :]
        resolved = defs.get(def_name)
        if not isinstance(resolved, dict):
            return False
        target = resolved
    t = target.get("type")
    if isinstance(t, str):
        return t != "null"
    if isinstance(t, list) and t:
        return all(isinstance(x, str) and x != "null" for x in t)
    return False


def _optimize_disjoint_nullable_oneof(schema: dict[str, Any]) -> dict[str, Any]:
    """Rewrite provably disjoint `oneOf: [<non-null>, {"type": "null"}]` to `anyOf`.

    Under Draft 2020-12, `oneOf` forbids short-circuiting so `jsonschema` evaluates
    both branches on every nullable repository/package object. When the two branches
    are mutually disjoint (a concrete non-null type vs. null), `anyOf` has identical
    validation semantics while short-circuiting on the first match (non-null first).
    """
    defs = schema.get("$defs")
    defs_map = defs if isinstance(defs, dict) else {}

    def _rewrite(node: Any) -> Any:
        if isinstance(node, dict):
            out: dict[str, Any] = {}
            for k, v in node.items():
                if k == "oneOf" and isinstance(v, list) and len(v) == 2:
                    b0, b1 = v[0], v[1]
                    if b1 == {"type": "null"} and _is_non_null_type_schema(b0, defs_map):
                        out["anyOf"] = [_rewrite(b0), _rewrite(b1)]
                        continue
                    if b0 == {"type": "null"} and _is_non_null_type_schema(b1, defs_map):
                        out["anyOf"] = [_rewrite(b1), _rewrite(b0)]
                        continue
                out[k] = _rewrite(v)
            return out
        if isinstance(node, list):
            return [_rewrite(item) for item in node]
        return node

    return _rewrite(schema)


class SchemaValidator:
    """Reusable compiled JSON Schema Draft 2020-12 validator."""

    def __init__(self, schema_path: Path | None = None) -> None:
        self.schema_path = schema_path
        raw = load_schema_text(schema_path)
        self.schema_sha256 = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        schema = json.loads(raw)
        if not isinstance(schema, dict):
            raise ValueError("Schema root must be a JSON object")
        Draft202012Validator.check_schema(schema)
        self.schema = schema
        optimized_schema = _optimize_disjoint_nullable_oneof(self.schema)
        self._validator = Draft202012Validator(optimized_schema)

    def validate(self, payload: Any, source_label: str = "<cache>") -> dict[str, Any]:
        """Strictly validate a parsed Format 3 cache object or raise CacheValidationError."""
        if not isinstance(payload, dict):
            raise CacheValidationError(
                f"Expected top-level JSON object, got {type(payload).__name__}",
                source=source_label,
                json_path="$",
            )
        errors = sorted(
            self._validator.iter_errors(payload),
            key=lambda e: (len(list(e.absolute_path)), str(list(e.absolute_path)), e.message),
        )
        if errors:
            first = _unwrap_schema_error(errors[0])
            jpath = _format_json_path(first)
            extra = f" (+{len(errors) - 1} more schema errors)" if len(errors) > 1 else ""
            raise CacheValidationError(
                f"{first.message}{extra}",
                source=source_label,
                json_path=jpath,
            )
        return payload


def decompress_gzip(raw_bytes: bytes, source_label: str = "<gz>") -> bytes:
    """Decompress a standard RFC 1952 gzip payload into bytes."""
    try:
        return gzip.decompress(raw_bytes)
    except Exception as exc:
        raise CacheValidationError(f"Gzip decompression failed: {exc}", source=source_label) from exc


def parse_yaml_bytes(raw_bytes: bytes, source_label: str = "<index.yaml>") -> Any:
    """Parse rosdistro index YAML (index-v4.yaml / v2 / v3) with CSafeLoader."""
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CacheValidationError(f"UTF-8 decoding failed: {exc}", source=source_label) from exc
    try:
        return yaml.load(text, Loader=_YAML_LOADER)
    except yaml.YAMLError as exc:
        raise CacheValidationError(f"YAML parse error: {exc}", source=source_label) from exc


def parse_json_cache_bytes(
    raw_bytes: bytes,
    source_label: str = "<cache.json>",
    *,
    is_gzip: bool | None = None,
) -> Any:
    """Decompress (if gzip) and strictly parse a Format 3 JSON cache payload.

    Rejects Zstandard and YAML payloads explicitly (Format 3 clean break to JSON + gzip).
    When `is_gzip` is `None`, gzip framing is auto-detected from RFC 1952 magic bytes
    (`0x1f 0x8b`), which also tolerates HTTP servers/CDNs that transparently decode
    `Content-Encoding: gzip` before returning the JSON response body.
    """
    if len(raw_bytes) >= 4 and raw_bytes[:4] == ZSTD_MAGIC:
        raise CacheValidationError(
            "Unsupported zstd Format 3 cache payload; expected .json or .json.gz",
            source=source_label,
        )

    use_gzip = (
        is_gzip
        if is_gzip is not None
        else (len(raw_bytes) >= 2 and raw_bytes[:2] == GZIP_MAGIC)
    )
    data_bytes = decompress_gzip(raw_bytes, source_label=source_label) if use_gzip else raw_bytes

    try:
        text = data_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CacheValidationError(f"UTF-8 decoding failed: {exc}", source=source_label) from exc

    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise CacheValidationError(
            f"JSON parse error (Format 3 caches must be JSON or gzip-compressed JSON, not YAML): {exc}",
            source=source_label,
        ) from exc


def load_and_validate_cache_bytes(
    raw_bytes: bytes,
    validator: SchemaValidator,
    source_label: str,
    *,
    is_gzip: bool | None = None,
) -> dict[str, Any]:
    """Parse raw JSON/gzip bytes and strictly validate against Format 3 schema."""
    parsed = parse_json_cache_bytes(raw_bytes, source_label=source_label, is_gzip=is_gzip)
    return validator.validate(parsed, source_label=source_label)


def load_and_validate_cache_file(
    path: Path,
    validator: SchemaValidator,
) -> dict[str, Any]:
    """Read a local Format 3 .json or .json.gz cache file and strictly validate against schema."""
    if not path.is_file():
        raise CacheValidationError("File does not exist", source=str(path))
    lower_name = path.name.lower()
    if not (lower_name.endswith(".json") or lower_name.endswith(".json.gz")):
        raise CacheValidationError(
            f"Unsupported Format 3 cache file extension for '{path.name}'; expected .json or .json.gz",
            source=str(path),
        )
    raw_bytes = path.read_bytes()
    is_gzip = lower_name.endswith(".json.gz")
    return load_and_validate_cache_bytes(raw_bytes, validator, source_label=str(path), is_gzip=is_gzip)
