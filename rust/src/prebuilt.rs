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

use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};

use anyhow::{Context, Result, bail};
use flate2::Compression;
use flate2::read::MultiGzDecoder;
use flate2::write::GzEncoder;
use serde::{Deserialize, Serialize};

use crate::model::CatalogSnapshot;
use crate::search::SearchBackend;
use crate::search::tantivy_backend::TantivySearchBackend;

pub const PREBUILT_FORMAT_VERSION: u32 = 4;
const MANIFEST_FILE: &str = "manifest.json";
const SNAPSHOT_FILE: &str = "snapshot.postcard.gz";
const TANTIVY_DIR: &str = "tantivy";

static STAGING_COUNTER: AtomicU64 = AtomicU64::new(0);

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PrebuiltManifest {
    pub format_version: u32,
    pub schema_sha256: String,
    pub loaded_at: String,
    pub distros: Vec<String>,
}

/// Write a prebuilt artifact directory (`manifest.json` + `snapshot.postcard.gz` + mmap'd Tantivy indexes).
pub fn write_prebuilt(
    output_dir: &Path,
    snapshot: &CatalogSnapshot,
    schema_sha256: &str,
) -> Result<()> {
    if output_dir.exists() {
        std::fs::remove_dir_all(output_dir).with_context(|| {
            format!(
                "failed to clean existing prebuilt output directory {}",
                output_dir.display()
            )
        })?;
    }
    std::fs::create_dir_all(output_dir).with_context(|| {
        format!(
            "failed to create prebuilt directory {}",
            output_dir.display()
        )
    })?;

    // 1. Serialize CatalogSnapshot with postcard + gzip
    let postcard_bytes = postcard::to_stdvec(snapshot)
        .context("failed to serialize CatalogSnapshot with postcard")?;
    let mut encoder = GzEncoder::new(Vec::new(), Compression::default());
    encoder
        .write_all(&postcard_bytes)
        .context("failed to gzip-compress postcard snapshot")?;
    let compressed = encoder
        .finish()
        .context("failed to finalize gzip postcard snapshot")?;
    std::fs::write(output_dir.join(SNAPSHOT_FILE), compressed).with_context(|| {
        format!(
            "failed to write {}",
            output_dir.join(SNAPSHOT_FILE).display()
        )
    })?;

    // 2. Build mmap-backed Tantivy indexes directly on disk
    let tantivy_root = output_dir.join(TANTIVY_DIR);
    TantivySearchBackend::build_on_disk(snapshot, &tantivy_root)?;

    // 3. Write manifest last as commit marker
    let manifest = PrebuiltManifest {
        format_version: PREBUILT_FORMAT_VERSION,
        schema_sha256: schema_sha256.to_string(),
        loaded_at: snapshot.loaded_at.clone(),
        distros: snapshot.distros.keys().cloned().collect(),
    };
    let manifest_json = serde_json::to_string_pretty(&manifest)?;
    std::fs::write(output_dir.join(MANIFEST_FILE), manifest_json).with_context(|| {
        format!(
            "failed to write {}",
            output_dir.join(MANIFEST_FILE).display()
        )
    })?;

    Ok(())
}

/// Write a prebuilt artifact atomically via a sibling staging directory so concurrent readers
/// or crashed runs never observe a half-written cache directory.
pub fn write_prebuilt_atomic(
    output_dir: &Path,
    snapshot: &CatalogSnapshot,
    schema_sha256: &str,
) -> Result<()> {
    let parent = output_dir.parent().unwrap_or_else(|| Path::new("."));
    std::fs::create_dir_all(parent).with_context(|| {
        format!(
            "failed to create prebuilt parent directory {}",
            parent.display()
        )
    })?;

    let seq = STAGING_COUNTER.fetch_add(1, Ordering::Relaxed);
    let pid = std::process::id();
    let base_name = output_dir
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("prebuilt");
    let staging_dir: PathBuf = parent.join(format!(".{base_name}.staging-{pid}-{seq}"));
    let backup_dir: PathBuf = parent.join(format!(".{base_name}.old-{pid}-{seq}"));

    if let Err(err) = write_prebuilt(&staging_dir, snapshot, schema_sha256) {
        let _ = std::fs::remove_dir_all(&staging_dir);
        return Err(err);
    }

    if backup_dir.exists() {
        let _ = std::fs::remove_dir_all(&backup_dir);
    }

    let moved_old = if output_dir.exists() {
        std::fs::rename(output_dir, &backup_dir).with_context(|| {
            format!(
                "failed to stage previous prebuilt directory {} aside",
                output_dir.display()
            )
        })?;
        true
    } else {
        false
    };

    if let Err(err) = std::fs::rename(&staging_dir, output_dir) {
        if moved_old {
            let _ = std::fs::rename(&backup_dir, output_dir);
        }
        let _ = std::fs::remove_dir_all(&staging_dir);
        return Err(err).with_context(|| {
            format!(
                "failed to commit staged prebuilt directory into {}",
                output_dir.display()
            )
        });
    }

    if moved_old {
        let _ = std::fs::remove_dir_all(&backup_dir);
    }
    Ok(())
}

/// Load a prebuilt artifact directory (`snapshot.postcard.gz` + mmap'd Tantivy indexes) for fast startup.
pub fn load_prebuilt(prebuilt_dir: &Path) -> Result<(CatalogSnapshot, Arc<dyn SearchBackend>)> {
    if !prebuilt_dir.is_dir() {
        bail!(
            "prebuilt path does not exist or is not a directory: {}",
            prebuilt_dir.display()
        );
    }

    let manifest_raw =
        std::fs::read_to_string(prebuilt_dir.join(MANIFEST_FILE)).with_context(|| {
            format!(
                "failed to read prebuilt manifest {}",
                prebuilt_dir.join(MANIFEST_FILE).display()
            )
        })?;
    let manifest: PrebuiltManifest =
        serde_json::from_str(&manifest_raw).context("failed to parse prebuilt manifest.json")?;
    if manifest.format_version != PREBUILT_FORMAT_VERSION {
        bail!(
            "unsupported prebuilt format version {} (expected {})",
            manifest.format_version,
            PREBUILT_FORMAT_VERSION
        );
    }

    let compressed = std::fs::read(prebuilt_dir.join(SNAPSHOT_FILE)).with_context(|| {
        format!(
            "failed to read prebuilt snapshot {}",
            prebuilt_dir.join(SNAPSHOT_FILE).display()
        )
    })?;
    let mut decoder = MultiGzDecoder::new(&compressed[..]);
    let mut raw = Vec::with_capacity(compressed.len().saturating_mul(6).max(64 * 1024));
    decoder
        .read_to_end(&mut raw)
        .context("failed to decompress gzip prebuilt snapshot")?;
    let snapshot: CatalogSnapshot =
        postcard::from_bytes(&raw).context("failed to deserialize postcard CatalogSnapshot")?;

    let backend = TantivySearchBackend::open_prebuilt(&snapshot, &prebuilt_dir.join(TANTIVY_DIR))?;
    Ok((snapshot, Arc::new(backend)))
}

/// Attempt to load a cached prebuilt artifact only if it exists and matches `expected_schema_sha256`.
/// Returns `Ok(None)` when absent or stale so `--data-dir` can rebuild cleanly.
pub fn load_prebuilt_if_matching(
    prebuilt_dir: &Path,
    expected_schema_sha256: &str,
) -> Result<Option<(CatalogSnapshot, Arc<dyn SearchBackend>)>> {
    let manifest_path = prebuilt_dir.join(MANIFEST_FILE);
    if !manifest_path.is_file() {
        return Ok(None);
    }
    let manifest_raw = match std::fs::read_to_string(&manifest_path) {
        Ok(raw) => raw,
        Err(_) => return Ok(None),
    };
    let manifest: PrebuiltManifest = match serde_json::from_str(&manifest_raw) {
        Ok(m) => m,
        Err(_) => return Ok(None),
    };
    if manifest.format_version != PREBUILT_FORMAT_VERSION
        || manifest.schema_sha256 != expected_schema_sha256
    {
        return Ok(None);
    }
    match load_prebuilt(prebuilt_dir) {
        Ok(loaded) => Ok(Some(loaded)),
        Err(err) => {
            tracing::warn!(
                path = %prebuilt_dir.display(),
                error = %err,
                "discarding unreadable cached prebuilt snapshot and rebuilding from source"
            );
            Ok(None)
        }
    }
}
