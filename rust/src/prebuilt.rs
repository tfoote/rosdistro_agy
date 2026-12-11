use std::io::{Read, Write};
use std::path::Path;
use std::sync::Arc;

use anyhow::{Context, Result, bail};
use flate2::Compression;
use flate2::read::MultiGzDecoder;
use flate2::write::GzEncoder;
use serde::{Deserialize, Serialize};

use crate::model::CatalogSnapshot;
use crate::search::SearchBackend;
use crate::search::tantivy_backend::TantivySearchBackend;

pub const PREBUILT_FORMAT_VERSION: u32 = 3;
const MANIFEST_FILE: &str = "manifest.json";
const SNAPSHOT_FILE: &str = "snapshot.postcard.gz";
const TANTIVY_DIR: &str = "tantivy";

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
