// Copyright 2026 Intrinsic Innovation LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

use std::io::Read;

use anyhow::{Context, Result, bail};
use flate2::read::MultiGzDecoder;
use serde_json::Value;

/// Gzip RFC 1952 magic header (`0x1F 0x8B`).
const GZIP_MAGIC: [u8; 2] = [0x1F, 0x8B];
/// Zstandard magic number (`0xFD2FB528` little-endian), explicitly rejected for Format 3 caches.
const ZSTD_MAGIC: [u8; 4] = [0x28, 0xB5, 0x2F, 0xFD];

/// Validate that a Format 3 cache filename/URL path uses `.json` or `.json.gz` (ignoring `?query`).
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
        || clean.ends_with(".zst")
    {
        bail!(
            "unsupported Format 3 cache file '{label}': Format 3 extended caches must be JSON (.json or .json.gz); YAML and zstd Format 3 caches are not supported"
        );
    }
    Ok(())
}

/// Decode a Format 3 extended cache payload (`.json` or `.json.gz`)
/// strictly as JSON into `serde_json::Value`. Rejects YAML and Zstandard inputs cleanly.
pub fn parse_format3_cache_bytes(raw: &[u8], label: &str) -> Result<Value> {
    check_format3_extension(label, label)?;

    if raw.len() >= 4 && raw[..4] == ZSTD_MAGIC {
        bail!(
            "unsupported zstd-compressed Format 3 cache for {label}: Format 3 extended caches must be .json or .json.gz (gzip)"
        );
    }

    let is_gzip = raw.len() >= 2 && raw[0] == GZIP_MAGIC[0] && raw[1] == GZIP_MAGIC[1];
    let ext_gz = label
        .split('?')
        .next()
        .unwrap_or(label)
        .to_ascii_lowercase()
        .ends_with(".json.gz");

    let value: Value = if is_gzip || ext_gz {
        let mut decoder = MultiGzDecoder::new(raw);
        let mut decompressed = Vec::with_capacity(raw.len().saturating_mul(8).max(64 * 1024));
        decoder.read_to_end(&mut decompressed).with_context(|| {
            format!("failed to decompress gzip Format 3 cache for {label} (expected RFC 1952 gzip)")
        })?;
        serde_json::from_slice(&decompressed).with_context(|| {
            format!("failed to parse gzip JSON Format 3 cache for {label} (expected UTF-8 JSON)")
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
