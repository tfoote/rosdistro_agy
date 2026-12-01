use std::io::Read;

use anyhow::{Context, Result};
use flate2::read::GzDecoder;
use serde_json::Value;
use serde_saphyr::options::{AliasLimits, DuplicateKeyPolicy, MergeKeyPolicy};

/// Decompresses raw bytes if they have a gzip header (`0x1f 0x8b`), returning UTF-8 text.
pub fn decode_yaml_bytes(raw: &[u8], label: &str) -> Result<String> {
    let bytes = if raw.len() >= 2 && raw[0] == 0x1f && raw[1] == 0x8b {
        let mut decoder = GzDecoder::new(raw);
        let mut out = Vec::with_capacity(raw.len().saturating_mul(6));
        decoder
            .read_to_end(&mut out)
            .with_context(|| format!("failed to gunzip YAML payload for {label}"))?;
        out
    } else {
        raw.to_vec()
    };

    String::from_utf8(bytes)
        .with_context(|| format!("YAML payload for {label} is not valid UTF-8"))
}

/// Parses YAML (including `&`/`*` anchors/aliases and merge keys) into `serde_json::Value`
/// using `serde-saphyr` configured for large V3 extended cache documents.
pub fn parse_yaml_str_to_json(yaml_text: &str, label: &str) -> Result<Value> {
    let mut alias_limits = AliasLimits::default();
    alias_limits.max_total_replayed_events = 50_000_000;
    alias_limits.max_replay_stack_depth = 128;
    alias_limits.max_alias_expansions_per_anchor = usize::MAX;

    let mut options = serde_saphyr::Options::default();
    // Large real-world V3 extended caches can exceed default event/byte budgets.
    options.budget = None;
    options.alias_limits = alias_limits;
    options.duplicate_keys = DuplicateKeyPolicy::LastWins;
    options.merge_keys = MergeKeyPolicy::Merge;
    // Keep YAML 1.2 Core boolean spelling (`true`/`false`) so unquoted package/repo
    // strings like `yes`/`no`/`on`/`off` are never coerced to booleans.
    options.strict_booleans = true;
    // Preserve leading-zero numeric strings as strings (e.g., git refs or version tags).
    options.leading_zero_numbers_as_strings = true;

    serde_saphyr::from_str_with_options::<Value>(yaml_text, options)
        .map_err(|err| anyhow::anyhow!("YAML parse error in {label}: {err}"))
}

/// Convenience helper: gunzip (if gzipped) and parse YAML into `serde_json::Value`.
pub fn parse_yaml_bytes_to_json(raw: &[u8], label: &str) -> Result<Value> {
    let text = decode_yaml_bytes(raw, label)?;
    parse_yaml_str_to_json(&text, label)
}
