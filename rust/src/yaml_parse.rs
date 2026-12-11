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

use anyhow::{Context, Result};
use serde_json::Value;
use serde_saphyr::options::{DuplicateKeyPolicy, MergeKeyPolicy};

/// Parses a ROS distro index file (`index-v4.yaml`, or v2/v3 index YAML) into `serde_json::Value`.
///
/// Format 3 extended caches are strictly JSON / gzip-JSON (see `crate::cache_format`) and MUST NOT
/// be routed through this YAML parser.
pub fn parse_index_yaml(raw: &[u8], label: &str) -> Result<Value> {
    let text = std::str::from_utf8(raw)
        .with_context(|| format!("index YAML payload for {label} is not valid UTF-8"))?;

    let mut options = serde_saphyr::Options::default();
    options.duplicate_keys = DuplicateKeyPolicy::LastWins;
    options.merge_keys = MergeKeyPolicy::Merge;
    options.strict_booleans = true;
    options.leading_zero_numbers_as_strings = true;

    serde_saphyr::from_str_with_options::<Value>(text, options)
        .map_err(|err| anyhow::anyhow!("YAML parse error in index {label}: {err}"))
}
