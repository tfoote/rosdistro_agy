"""Strict Draft 2020-12 JSON Schema validation and Format 3 JSON/Zstd (+ index YAML) loading."""

from __future__ import annotations

from importlib import resources
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError
import yaml

try:
    from compression import zstd as _stdlib_zstd  # type: ignore[import-not-found]
except ImportError:
    _stdlib_zstd = None

try:
    import zstandard as _zstandard
except ImportError:
    _zstandard = None

_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
GZIP_MAGIC = b"\x1f\x8b"
# Upstream rosdistro uses ZSTD_WINDOW_LOG=27 (128 MiB); allow up to 2^28 for headroom.
ZSTD_MAX_WINDOW_SIZE = 1 << 28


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
            first = errors[0]
            jpath = _format_json_path(first)
            extra = f" (+{len(errors) - 1} more schema errors)" if len(errors) > 1 else ""
            raise CacheValidationError(
                f"{first.message}{extra}",
                source=source_label,
                json_path=jpath,
            )
        return payload


def decompress_zstd(raw_bytes: bytes, source_label: str = "<zst>") -> bytes:
    """Decompress a Zstandard frame allowing window_log >= 27 (128 MiB)."""
    if _stdlib_zstd is not None:
        try:
            dctx = _stdlib_zstd.ZstdDecompressor(
                options={_stdlib_zstd.DecompressionParameter.window_log_max: 27}
            )
            return dctx.decompress(raw_bytes)
        except Exception as exc:
            raise CacheValidationError(f"Zstandard decompression failed: {exc}", source=source_label) from exc
    if _zstandard is not None:
        try:
            dctx = _zstandard.ZstdDecompressor(max_window_size=ZSTD_MAX_WINDOW_SIZE)
            with dctx.stream_reader(raw_bytes) as reader:
                return reader.read()
        except Exception as exc:
            raise CacheValidationError(f"Zstandard decompression failed: {exc}", source=source_label) from exc
    raise CacheValidationError(
        "No Zstandard decoder available (install 'zstandard' on Python < 3.14)",
        source=source_label,
    )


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
    is_zstd: bool | None = None,
) -> Any:
    """Decompress (if zstd) and strictly parse a Format 3 JSON cache payload.

    Rejects gzip/YAML payloads explicitly (Format 3 clean break).
    """
    if len(raw_bytes) >= 2 and raw_bytes[:2] == GZIP_MAGIC:
        raise CacheValidationError(
            "Unsupported gzip/YAML Format 3 cache payload; expected .json or .json.zst",
            source=source_label,
        )

    use_zstd = (
        is_zstd
        if is_zstd is not None
        else (len(raw_bytes) >= 4 and raw_bytes[:4] == ZSTD_MAGIC)
    )
    data_bytes = decompress_zstd(raw_bytes, source_label=source_label) if use_zstd else raw_bytes

    try:
        text = data_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CacheValidationError(f"UTF-8 decoding failed: {exc}", source=source_label) from exc

    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise CacheValidationError(
            f"JSON parse error (Format 3 caches must be JSON or zstd-compressed JSON, not YAML): {exc}",
            source=source_label,
        ) from exc


def load_and_validate_cache_bytes(
    raw_bytes: bytes,
    validator: SchemaValidator,
    source_label: str,
    *,
    is_zstd: bool | None = None,
) -> dict[str, Any]:
    """Parse raw JSON/zstd bytes and strictly validate against Format 3 schema."""
    parsed = parse_json_cache_bytes(raw_bytes, source_label=source_label, is_zstd=is_zstd)
    return validator.validate(parsed, source_label=source_label)


def load_and_validate_cache_file(
    path: Path,
    validator: SchemaValidator,
) -> dict[str, Any]:
    """Read a local Format 3 .json or .json.zst cache file and strictly validate against schema."""
    if not path.is_file():
        raise CacheValidationError("File does not exist", source=str(path))
    lower_name = path.name.lower()
    if not (lower_name.endswith(".json") or lower_name.endswith(".json.zst")):
        raise CacheValidationError(
            f"Unsupported Format 3 cache file extension for '{path.name}'; expected .json or .json.zst",
            source=str(path),
        )
    raw_bytes = path.read_bytes()
    is_zstd = lower_name.endswith(".json.zst")
    return load_and_validate_cache_bytes(raw_bytes, validator, source_label=str(path), is_zstd=is_zstd)
