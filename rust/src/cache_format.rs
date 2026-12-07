use std::io::BufReader;

use anyhow::{Context, Result, bail};
use serde_json::Value;

/// Zstandard magic number (`0xFD2FB528` little-endian).
const ZSTD_MAGIC: [u8; 4] = [0x28, 0xB5, 0x2F, 0xFD];
/// Gzip magic header (`0x1F 0x8B`), explicitly rejected for Format 3 caches.
const GZIP_MAGIC: [u8; 2] = [0x1F, 0x8B];
/// Maximum Zstandard window log (2^28 = 256 MiB, exceeding upstream `ZSTD_WINDOW_LOG = 27` / 128 MiB).
pub const ZSTD_MAX_WINDOW_LOG: u32 = 28;

/// Validate that a Format 3 cache filename/URL path uses `.json` or `.json.zst` (ignoring `?query`).
pub fn check_format3_extension(path_or_url: &str, label: &str) -> Result<()> {
    let clean = path_or_url
        .split('?')
        .next()
        .unwrap_or(path_or_url)
        .to_ascii_lowercase();
    if clean.ends_with(".yaml")
        || clean.ends_with(".yaml.gz")
        || clean.ends_with(".yml")
        || clean.ends_with(".yml.gz")
        || clean.ends_with(".gz")
    {
        bail!(
            "unsupported Format 3 cache file '{label}': Format 3 extended caches must be JSON (.json or .json.zst); YAML/gzip Format 3 caches are not supported"
        );
    }
    Ok(())
}

/// Decode a Format 3 extended cache payload (`.json` or `.json.zst` with `window_log >= 27`)
/// strictly as JSON into `serde_json::Value`. Rejects YAML and gzip inputs cleanly.
pub fn parse_format3_cache_bytes(raw: &[u8], label: &str) -> Result<Value> {
    check_format3_extension(label, label)?;

    if raw.len() >= 2 && raw[0] == GZIP_MAGIC[0] && raw[1] == GZIP_MAGIC[1] {
        bail!(
            "unsupported gzip-compressed Format 3 cache for {label}: Format 3 extended caches must be .json or .json.zst (Zstandard)"
        );
    }

    let is_zstd = raw.len() >= 4 && raw[..4] == ZSTD_MAGIC;
    let ext_zst = label
        .split('?')
        .next()
        .unwrap_or(label)
        .to_ascii_lowercase()
        .ends_with(".json.zst");

    let value: Value = if is_zstd || ext_zst {
        let mut decoder = zstd::stream::read::Decoder::new(raw)
            .with_context(|| format!("failed to initialize zstd decoder for {label}"))?;
        decoder
            .window_log_max(ZSTD_MAX_WINDOW_LOG)
            .with_context(|| {
                format!("failed to set zstd window_log_max({ZSTD_MAX_WINDOW_LOG}) for {label}")
            })?;
        let reader = BufReader::new(decoder);
        serde_json::from_reader(reader).with_context(|| {
            format!(
                "failed to decompress or parse zstd JSON Format 3 cache for {label} (expected UTF-8 JSON)"
            )
        })?
    } else {
        serde_json::from_slice(raw).with_context(|| {
            format!(
                "failed to parse JSON Format 3 cache for {label} (YAML Format 3 caches are not supported; expected JSON)"
            )
        })?
    };

    if !value.is_object() {
        bail!("Format 3 cache for {label} must be a JSON object");
    }
    Ok(value)
}
