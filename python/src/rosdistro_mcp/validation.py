"""Strict Draft 2020-12 JSON Schema validation and YAML/gzip loading for V3 caches."""

from __future__ import annotations

import gzip
from importlib import resources
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError
import yaml

_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class CacheValidationError(Exception):
    """Raised when a V3 extended cache fails decompression, YAML parse, or schema validation."""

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


def load_schema_dict(schema_path: Path | None = None) -> dict[str, Any]:
    """Load JSON Schema dict from custom path or bundled package schema."""
    if schema_path is not None:
        raw = schema_path.read_text(encoding="utf-8")
    else:
        schema_res = resources.files("rosdistro_mcp.schemas").joinpath("rosdistro_cache_3.schema.json")
        raw = schema_res.read_text(encoding="utf-8")
    schema = json.loads(raw)
    if not isinstance(schema, dict):
        raise ValueError("Schema root must be a JSON object")
    Draft202012Validator.check_schema(schema)
    return schema


class SchemaValidator:
    """Reusable compiled JSON Schema Draft 2020-12 validator."""

    def __init__(self, schema_path: Path | None = None) -> None:
        self.schema_path = schema_path
        self.schema = load_schema_dict(schema_path)
        self._validator = Draft202012Validator(self.schema)

    def validate(self, payload: Any, source_label: str = "<cache>") -> dict[str, Any]:
        """Strictly validate a parsed V3 cache object or raise CacheValidationError."""
        if not isinstance(payload, dict):
            raise CacheValidationError(
                f"Expected top-level mapping/object, got {type(payload).__name__}",
                source=source_label,
                json_path="$",
            )
        errors = sorted(
            self._validator.iter_errors(payload),
            key=lambda e: (len(list(e.absolute_path)), str(list(e.absolute_path)), e.message),
        )
        if errors:
            first = errors[0]
            jpath = _format_json_path(first)
            extra = f" (+{len(errors) - 1} more schema errors)" if len(errors) > 1 else ""
            raise CacheValidationError(
                f"{first.message}{extra}",
                source=source_label,
                json_path=jpath,
            )
        return payload


def parse_yaml_bytes(
    raw_bytes: bytes,
    source_label: str = "<yaml>",
    *,
    is_gzip: bool | None = None,
) -> Any:
    """Decompress (if gzipped) and parse YAML with CSafeLoader (handling &/* aliases)."""
    use_gzip = is_gzip if is_gzip is not None else (len(raw_bytes) >= 2 and raw_bytes[:2] == b"\x1f\x8b")
    data_bytes = raw_bytes
    if use_gzip:
        try:
            data_bytes = gzip.decompress(raw_bytes)
        except Exception as exc:
            raise CacheValidationError(f"Gzip decompression failed: {exc}", source=source_label) from exc

    try:
        text = data_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CacheValidationError(f"UTF-8 decoding failed: {exc}", source=source_label) from exc

    try:
        return yaml.load(text, Loader=_YAML_LOADER)
    except yaml.YAMLError as exc:
        raise CacheValidationError(f"YAML parse error: {exc}", source=source_label) from exc


def load_and_validate_cache_bytes(
    raw_bytes: bytes,
    validator: SchemaValidator,
    source_label: str,
    *,
    is_gzip: bool | None = None,
) -> dict[str, Any]:
    """Parse raw YAML/gzip bytes and strictly validate against V3 cache schema."""
    parsed = parse_yaml_bytes(raw_bytes, source_label=source_label, is_gzip=is_gzip)
    return validator.validate(parsed, source_label=source_label)


def load_and_validate_cache_file(
    path: Path,
    validator: SchemaValidator,
) -> dict[str, Any]:
    """Read a local cache file and strictly validate against V3 cache schema."""
    if not path.is_file():
        raise CacheValidationError("File does not exist", source=str(path))
    raw_bytes = path.read_bytes()
    is_gzip = path.suffix == ".gz" or (len(raw_bytes) >= 2 and raw_bytes[:2] == b"\x1f\x8b")
    return load_and_validate_cache_bytes(raw_bytes, validator, source_label=str(path), is_gzip=is_gzip)
