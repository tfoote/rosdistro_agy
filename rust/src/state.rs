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

use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use arc_swap::ArcSwap;
use serde::Serialize;
use tokio::sync::RwLock;
use tokio_util::sync::CancellationToken;

use crate::ingest::{IngestionClient, RefreshOutcome};
use crate::model::CatalogSnapshot;
use crate::prebuilt::write_prebuilt_atomic;
use crate::schema::CacheSchemaValidator;
use crate::search::SearchBackend;
use crate::search::tantivy_backend::TantivySearchBackend;

/// Immutable live catalog + search backend swapped atomically via `ArcSwap`.
pub struct LiveCatalog {
    pub snapshot: CatalogSnapshot,
    pub search: Arc<dyn SearchBackend>,
    pub generation: u64,
}

#[derive(Debug, Clone, Serialize)]
pub struct ReadyzPayload {
    pub status: String,
    pub distros: Vec<String>,
    pub snapshot_generation: u64,
    pub loaded_at: Option<String>,
    pub last_refresh_status: String,
    pub last_refresh_error: Option<String>,
}

#[derive(Debug, Clone)]
struct RefreshStatus {
    last_refresh_status: String,
    last_refresh_error: Option<String>,
}

/// Shared application state serving lock-free reads and atomic zero-downtime hot-reloads.
pub struct CatalogState {
    live: ArcSwap<Option<Arc<LiveCatalog>>>,
    refresh_status: RwLock<RefreshStatus>,
}

impl CatalogState {
    pub fn empty() -> Self {
        Self {
            live: ArcSwap::from_pointee(None),
            refresh_status: RwLock::new(RefreshStatus {
                last_refresh_status: "pending".to_string(),
                last_refresh_error: None,
            }),
        }
    }

    pub fn from_loaded(snapshot: CatalogSnapshot, search: Arc<dyn SearchBackend>) -> Self {
        let live = Arc::new(LiveCatalog {
            snapshot,
            search,
            generation: 1,
        });
        Self {
            live: ArcSwap::from_pointee(Some(live)),
            refresh_status: RwLock::new(RefreshStatus {
                last_refresh_status: "ok".to_string(),
                last_refresh_error: None,
            }),
        }
    }

    /// Lock-free read of the current active snapshot + search backend.
    pub fn current(&self) -> Option<Arc<LiveCatalog>> {
        self.live.load().as_ref().clone()
    }

    /// Atomically swap in a newly validated catalog snapshot, bumping `snapshot_generation`.
    pub async fn swap_snapshot(
        &self,
        snapshot: CatalogSnapshot,
        search: Arc<dyn SearchBackend>,
    ) -> u64 {
        let next_gen = self.current().map_or(1, |c| c.generation + 1);
        let next = Arc::new(LiveCatalog {
            snapshot,
            search,
            generation: next_gen,
        });
        self.live.store(Arc::new(Some(next)));
        let mut st = self.refresh_status.write().await;
        st.last_refresh_status = "ok".to_string();
        st.last_refresh_error = None;
        next_gen
    }

    /// Record a successful no-op poll (e.g. HTTP 304 Not Modified or identical local hashes).
    pub async fn record_refresh_unchanged(&self) {
        let mut st = self.refresh_status.write().await;
        st.last_refresh_status = "ok".to_string();
        st.last_refresh_error = None;
    }

    /// Record a rejected background refresh error WITHOUT disturbing the active snapshot.
    pub async fn record_refresh_error(&self, err_msg: String) {
        let mut st = self.refresh_status.write().await;
        st.last_refresh_status = "error".to_string();
        st.last_refresh_error = Some(err_msg);
    }

    /// Build `/readyz` response payload and HTTP readiness boolean per contract §2.2.
    pub async fn readyz(&self) -> (bool, ReadyzPayload) {
        let live = self.current();
        let st = self.refresh_status.read().await.clone();
        match live {
            Some(active) => {
                let distros: Vec<String> = active.snapshot.distros.keys().cloned().collect();
                (
                    true,
                    ReadyzPayload {
                        status: "ready".to_string(),
                        distros,
                        snapshot_generation: active.generation,
                        loaded_at: Some(active.snapshot.loaded_at.clone()),
                        last_refresh_status: st.last_refresh_status,
                        last_refresh_error: st.last_refresh_error,
                    },
                )
            }
            None => (
                false,
                ReadyzPayload {
                    status: "not_ready".to_string(),
                    distros: Vec::new(),
                    snapshot_generation: 0,
                    loaded_at: None,
                    last_refresh_status: st.last_refresh_status,
                    last_refresh_error: st.last_refresh_error,
                },
            ),
        }
    }
}

/// Optional disk persistence target updated atomically after each successful background refresh.
#[derive(Debug, Clone)]
pub struct PrebuiltPersistence {
    pub target_dir: PathBuf,
    pub schema_sha256: String,
}

/// Optional tuning for `spawn_refresh_loop_with_options`.
#[derive(Debug, Clone, Default)]
pub struct RefreshLoopOptions {
    pub persist: Option<PrebuiltPersistence>,
    /// Optional short delay before the very first refresh poll (used after booting from a cached
    /// `--data-dir` snapshot so startup stays instant while still checking upstream freshness).
    pub initial_check_delay_secs: Option<u64>,
}

/// Spawn the background refresh task that polls every `interval_secs` seconds.
/// Corrupt/invalid reloads are rejected while keeping the last known-good snapshot live.
pub fn spawn_refresh_loop(
    state: Arc<CatalogState>,
    client: IngestionClient,
    validator: Arc<CacheSchemaValidator>,
    interval_secs: u64,
    cancel: CancellationToken,
) -> tokio::task::JoinHandle<()> {
    spawn_refresh_loop_with_options(
        state,
        client,
        validator,
        interval_secs,
        cancel,
        RefreshLoopOptions::default(),
    )
}

async fn run_single_refresh(
    state: &Arc<CatalogState>,
    client: &mut IngestionClient,
    validator: &Arc<CacheSchemaValidator>,
    persist: Option<&PrebuiltPersistence>,
) {
    match client.refresh(validator, false).await {
        Ok(RefreshOutcome::Unchanged) => {
            state.record_refresh_unchanged().await;
            tracing::debug!("background refresh: sources unchanged");
        }
        Ok(RefreshOutcome::Updated(snapshot)) => {
            // Build Tantivy search indexes off the async executor
            let build_res = tokio::task::spawn_blocking(move || {
                let backend = TantivySearchBackend::build_in_ram(&snapshot)?;
                Ok::<_, anyhow::Error>((snapshot, backend))
            })
            .await;

            match build_res {
                Ok(Ok((snapshot, backend))) => {
                    let generation = state.swap_snapshot(snapshot, Arc::new(backend)).await;
                    tracing::info!(
                        snapshot_generation = generation,
                        "background refresh swapped new snapshot"
                    );
                    if let Some(persist_cfg) = persist
                        && let Some(active) = state.current()
                    {
                        let target_dir = persist_cfg.target_dir.clone();
                        let schema_sha = persist_cfg.schema_sha256.clone();
                        let persist_res = tokio::task::spawn_blocking(move || {
                            write_prebuilt_atomic(&target_dir, &active.snapshot, &schema_sha)
                        })
                        .await;
                        match persist_res {
                            Ok(Ok(())) => {
                                tracing::debug!(
                                    path = %persist_cfg.target_dir.display(),
                                    "persisted refreshed snapshot to data-dir prebuilt cache"
                                );
                            }
                            Ok(Err(err)) => {
                                tracing::warn!(
                                    path = %persist_cfg.target_dir.display(),
                                    error = %err,
                                    "failed to persist refreshed snapshot to disk (live in-RAM snapshot remains active)"
                                );
                            }
                            Err(join_err) => {
                                tracing::warn!(
                                    error = %join_err,
                                    "prebuilt persistence worker task panicked"
                                );
                            }
                        }
                    }
                }
                Ok(Err(err)) => {
                    let msg = format!("search index build failed during refresh: {err:#}");
                    tracing::error!("{msg}");
                    state.record_refresh_error(msg).await;
                }
                Err(join_err) => {
                    let msg = format!("search index task panicked during refresh: {join_err}");
                    tracing::error!("{msg}");
                    state.record_refresh_error(msg).await;
                }
            }
        }
        Err(err) => {
            let msg = format!("{err:#}");
            tracing::warn!(
                "background refresh rejected invalid update (keeping last known-good snapshot): {msg}"
            );
            state.record_refresh_error(msg).await;
        }
    }
}

/// Spawn the background refresh task with optional disk persistence and initial warm-check delay.
pub fn spawn_refresh_loop_with_options(
    state: Arc<CatalogState>,
    mut client: IngestionClient,
    validator: Arc<CacheSchemaValidator>,
    interval_secs: u64,
    cancel: CancellationToken,
    options: RefreshLoopOptions,
) -> tokio::task::JoinHandle<()> {
    tokio::spawn(async move {
        if let Some(initial_delay) = options.initial_check_delay_secs {
            tokio::select! {
                _ = cancel.cancelled() => {
                    tracing::info!("background refresh loop shutting down");
                    return;
                }
                _ = tokio::time::sleep(Duration::from_secs(initial_delay)) => {
                    run_single_refresh(&state, &mut client, &validator, options.persist.as_ref()).await;
                }
            }
        }

        let mut ticker = tokio::time::interval(Duration::from_secs(interval_secs));
        ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
        // First tick completes immediately; consume it so we wait one full interval.
        ticker.tick().await;

        loop {
            tokio::select! {
                _ = cancel.cancelled() => {
                    tracing::info!("background refresh loop shutting down");
                    break;
                }
                _ = ticker.tick() => {
                    run_single_refresh(&state, &mut client, &validator, options.persist.as_ref()).await;
                }
            }
        }
    })
}
