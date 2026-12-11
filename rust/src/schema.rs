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

use std::fmt::Write as _;
use std::path::Path;

use anyhow::{Context, Result, bail};
use jsonschema::{Draft, Validator};
use serde_json::Value;
use sha2::{Digest, Sha256};

/// Encode raw bytes as lowercase hexadecimal without an external crate.
pub(crate) fn hex_encode(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        let _ = write!(out, "{b:02x}");
    }
    out
}

/// Embedded canonical Draft 2020-12 JSON Schema copied verbatim from `shared/rosdistro_cache_3.schema.json`.
pub const EMBEDDED_SCHEMA_JSON: &str = include_str!("../schemas/rosdistro_cache_3.schema.json");

pub struct CacheSchemaValidator {
    validator: Validator,
    schema_sha256: String,
    source_label: String,
}

impl CacheSchemaValidator {
    pub fn load(schema_path: Option<&Path>) -> Result<Self> {
        let (raw, source_label) = match schema_path {
            Some(path) => {
                let text = std::fs::read_to_string(path)
                    .with_context(|| format!("failed to read schema file {}", path.display()))?;
                (text, path.display().to_string())
            }
            None => (
                EMBEDDED_SCHEMA_JSON.to_string(),
                "embedded:rosdistro_cache_3.schema.json".to_string(),
            ),
        };

        let schema_sha256 = hex_encode(&Sha256::digest(raw.as_bytes()));
        let schema_val: Value = serde_json::from_str(&raw)
            .with_context(|| format!("failed to parse JSON schema from {source_label}"))?;

        let validator = jsonschema::options()
            .with_draft(Draft::Draft202012)
            .build(&schema_val)
            .map_err(|err| {
                anyhow::anyhow!("failed to compile Draft 2020-12 schema from {source_label}: {err}")
            })?;

        Ok(Self {
            validator,
            schema_sha256,
            source_label,
        })
    }

    pub fn schema_sha256(&self) -> &str {
        &self.schema_sha256
    }

    pub fn source_label(&self) -> &str {
        &self.source_label
    }

    /// Strictly validate a parsed V3 extended cache JSON value against Draft 2020-12.
    /// Returns a descriptive multi-error message containing JSON Pointer/path details on failure.
    pub fn validate(&self, instance: &Value, context_label: &str) -> Result<()> {
        let mut errors = Vec::new();
        for err in self.validator.iter_errors(instance) {
            let ptr = err.instance_path().as_str();
            let path = if ptr.is_empty() { "$" } else { ptr };
            errors.push(format!("{path}: {err}"));
            if errors.len() >= 10 {
                break;
            }
        }
        if !errors.is_empty() {
            bail!(
                "V3 cache schema validation failed for {context_label} (schema {}):\n  - {}",
                self.source_label,
                errors.join("\n  - ")
            );
        }
        Ok(())
    }
}
