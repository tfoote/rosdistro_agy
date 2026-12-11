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

use std::sync::Arc;

use anyhow::{Context, Result, bail};
use clap::Parser;
use rmcp::ServiceExt;
use rmcp::transport::io::stdio_pipes;
use tokio_util::sync::CancellationToken;
use tracing_subscriber::EnvFilter;

use rosdistro_mcp::cli::{Cli, ResolvedCliConfig, TransportMode};
use rosdistro_mcp::http::serve_http;
use rosdistro_mcp::ingest::{CacheSourceSpec, IngestionClient, validate_local_files};
use rosdistro_mcp::mcp::RosDistroMcpServer;
use rosdistro_mcp::prebuilt::{
    load_prebuilt, load_prebuilt_if_matching, write_prebuilt, write_prebuilt_atomic,
};
use rosdistro_mcp::schema::CacheSchemaValidator;
use rosdistro_mcp::search::SearchBackend;
use rosdistro_mcp::search::tantivy_backend::TantivySearchBackend;
use rosdistro_mcp::state::{
    CatalogState, PrebuiltPersistence, RefreshLoopOptions, spawn_refresh_loop,
    spawn_refresh_loop_with_options,
};

fn init_tracing() {
    let filter =
        EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info,tantivy=warn"));
    // CRITICAL (§1.1): ALL logs go strictly to stderr so stdout remains 100% pure JSON-RPC in stdio mode!
    tracing_subscriber::fmt()
        .with_env_filter(filter)
        .with_writer(std::io::stderr)
        .with_ansi(false)
        .init();
}

fn build_source_spec(cfg: &ResolvedCliConfig) -> Result<CacheSourceSpec> {
    if let Some(index_url) = cfg.effective_index_url() {
        Ok(CacheSourceSpec::IndexUrl {
            index_url,
            cache_dir: cfg.cache_dir.clone(),
            distros_filter: cfg.distros.clone(),
        })
    } else if let Some(cache_dir) = &cfg.cache_dir {
        Ok(CacheSourceSpec::CacheDir {
            cache_dir: cache_dir.clone(),
            distros_filter: cfg.distros.clone(),
        })
    } else {
        bail!("no cache source specified (provide --cache-dir, --index-url, or --prebuilt-path)")
    }
}

#[tokio::main]
async fn main() {
    init_tracing();

    if let Err(err) = run().await {
        eprintln!("Error: {err:#}");
        std::process::exit(1);
    }
}

async fn run() -> Result<()> {
    let raw_cli = Cli::parse();
    let cli = raw_cli.resolve()?;

    if let Some(ref cfg_file) = cli.config_file {
        tracing::info!(
            config_file = %cfg_file.display(),
            profile = cli.active_profile.as_deref().unwrap_or("<default>"),
            "resolved configuration file"
        );
    }

    // Mode 1: --validate-only (strict Draft 2020-12 contract validation)
    if cli.validate_only {
        let validator = CacheSchemaValidator::load(cli.schema_path.as_deref())?;
        let validated = if !cli.cache_files.is_empty() {
            validate_local_files(&cli.cache_files, &validator)?
        } else {
            let source = build_source_spec(&cli)?;
            let mut client = IngestionClient::new(source)?;
            client.validate_all(&validator).await?
        };
        tracing::info!(
            count = validated.len(),
            schema = validator.source_label(),
            "all V3 caches passed Draft 2020-12 schema validation"
        );
        return Ok(());
    }

    // Mode 2: --prebuild (ingest, strictly validate, write prebuilt artifact, exit)
    if cli.prebuild {
        let validator = CacheSchemaValidator::load(cli.schema_path.as_deref())?;
        let source = build_source_spec(&cli)?;
        let mut client = IngestionClient::new(source)?;
        let snapshot = client.load_initial(&validator).await?;
        let out_dir = if cli.prebuilt_path.is_none()
            && let Some(ref dd) = cli.data_dir
        {
            dd.join("prebuilt")
                .join(cli.source_fingerprint(validator.schema_sha256()))
        } else {
            cli.effective_prebuild_output()
        };

        let schema_sha = validator.schema_sha256().to_string();
        let out_clone = out_dir.clone();
        let distro_count = snapshot.distros.len();
        tokio::task::spawn_blocking(move || write_prebuilt(&out_clone, &snapshot, &schema_sha))
            .await
            .context("prebuild worker task panicked")??;

        tracing::info!(
            output = %out_dir.display(),
            distros = distro_count,
            "prebuilt artifact created successfully"
        );
        return Ok(());
    }

    // Mode 3: Serve MCP (HTTP or stdio)
    let cancel = CancellationToken::new();
    let mut refresh_handle = None;

    let state = if let Some(prebuilt_dir) = &cli.prebuilt_path {
        let dir = prebuilt_dir.clone();
        let (snapshot, search) = tokio::task::spawn_blocking(move || load_prebuilt(&dir))
            .await
            .context("prebuilt load worker task panicked")??;

        let distro_list: Vec<String> = snapshot.distros.keys().cloned().collect();
        tracing::info!(
            prebuilt = %prebuilt_dir.display(),
            distros = ?distro_list,
            "loaded prebuilt catalog snapshot"
        );
        let state = Arc::new(CatalogState::from_loaded(snapshot, search));

        // Optional live refresh if a live source was ALSO explicitly provided alongside --prebuilt-path
        if cli.refresh_interval > 0 && (cli.cache_dir.is_some() || cli.index_url.is_some()) {
            let validator = Arc::new(CacheSchemaValidator::load(cli.schema_path.as_deref())?);
            let source = build_source_spec(&cli)?;
            let client = IngestionClient::new(source)?;
            refresh_handle = Some(spawn_refresh_loop(
                state.clone(),
                client,
                validator,
                cli.refresh_interval,
                cancel.clone(),
            ));
        }
        state
    } else if let Some(data_dir) = &cli.data_dir {
        // Persistent auto-prebuild mode (`--data-dir`, e.g., Antigravity `${PLUGIN_DATA}`):
        // isolate caches per source/fork fingerprint for instant & offline-resilient subsequent starts.
        let validator = Arc::new(CacheSchemaValidator::load(cli.schema_path.as_deref())?);
        let schema_sha = validator.schema_sha256().to_string();
        let fingerprint = cli.source_fingerprint(&schema_sha);
        let cached_prebuilt_dir = data_dir.join("prebuilt").join(&fingerprint);

        let dir_for_load = cached_prebuilt_dir.clone();
        let sha_for_load = schema_sha.clone();
        let cached = tokio::task::spawn_blocking(move || {
            load_prebuilt_if_matching(&dir_for_load, &sha_for_load)
        })
        .await
        .context("cached prebuilt load task panicked")??;

        let persist = PrebuiltPersistence {
            target_dir: cached_prebuilt_dir.clone(),
            schema_sha256: schema_sha.clone(),
        };

        if let Some((snapshot, search)) = cached {
            let distro_list: Vec<String> = snapshot.distros.keys().cloned().collect();
            tracing::info!(
                prebuilt = %cached_prebuilt_dir.display(),
                distros = ?distro_list,
                "booted from persistent data-dir prebuilt snapshot"
            );
            let state = Arc::new(CatalogState::from_loaded(snapshot, search));

            if cli.refresh_interval > 0 {
                let source = build_source_spec(&cli)?;
                let client = IngestionClient::new(source)?;
                let initial_delay = cli.refresh_interval.min(5);
                refresh_handle = Some(spawn_refresh_loop_with_options(
                    state.clone(),
                    client,
                    validator,
                    cli.refresh_interval,
                    cancel.clone(),
                    RefreshLoopOptions {
                        persist: Some(persist),
                        initial_check_delay_secs: Some(initial_delay),
                    },
                ));
            }
            state
        } else {
            let source = build_source_spec(&cli)?;
            let mut client = IngestionClient::new(source)?;
            let snapshot = client.load_initial(&validator).await?;
            let distro_list: Vec<String> = snapshot.distros.keys().cloned().collect();

            let dir_for_write = cached_prebuilt_dir.clone();
            let sha_for_write = schema_sha.clone();
            let (snapshot, search) = tokio::task::spawn_blocking(move || {
                match write_prebuilt_atomic(&dir_for_write, &snapshot, &sha_for_write) {
                    Ok(()) => {
                        let (loaded_snap, mmap_backend) = load_prebuilt(&dir_for_write)?;
                        Ok::<_, anyhow::Error>((loaded_snap, mmap_backend))
                    }
                    Err(err) => {
                        tracing::warn!(
                            path = %dir_for_write.display(),
                            error = %err,
                            "failed to write persistent data-dir prebuilt snapshot; falling back to in-RAM index"
                        );
                        let backend = TantivySearchBackend::build_in_ram(&snapshot)?;
                        let search: Arc<dyn SearchBackend> = Arc::new(backend);
                        Ok::<_, anyhow::Error>((snapshot, search))
                    }
                }
            })
            .await
            .context("data-dir prebuild task panicked")??;

            tracing::info!(
                prebuilt = %cached_prebuilt_dir.display(),
                distros = ?distro_list,
                "ingested, validated, and persisted V3 cache snapshot"
            );
            let state = Arc::new(CatalogState::from_loaded(snapshot, search));

            if cli.refresh_interval > 0 {
                refresh_handle = Some(spawn_refresh_loop_with_options(
                    state.clone(),
                    client,
                    validator,
                    cli.refresh_interval,
                    cancel.clone(),
                    RefreshLoopOptions {
                        persist: Some(persist),
                        initial_check_delay_secs: None,
                    },
                ));
            }
            state
        }
    } else {
        let validator = Arc::new(CacheSchemaValidator::load(cli.schema_path.as_deref())?);
        let source = build_source_spec(&cli)?;
        let mut client = IngestionClient::new(source)?;
        let snapshot = client.load_initial(&validator).await?;

        let distro_list: Vec<String> = snapshot.distros.keys().cloned().collect();
        let (snapshot, backend) = tokio::task::spawn_blocking(move || {
            let backend = TantivySearchBackend::build_in_ram(&snapshot)?;
            Ok::<_, anyhow::Error>((snapshot, backend))
        })
        .await
        .context("search index build task panicked")??;

        tracing::info!(
            distros = ?distro_list,
            "ingested, validated, and indexed V3 cache snapshot"
        );
        let state = Arc::new(CatalogState::from_loaded(snapshot, Arc::new(backend)));

        if cli.refresh_interval > 0 {
            refresh_handle = Some(spawn_refresh_loop(
                state.clone(),
                client,
                validator,
                cli.refresh_interval,
                cancel.clone(),
            ));
        }
        state
    };

    // Signal handler for clean shutdown
    let sig_cancel = cancel.clone();
    tokio::spawn(async move {
        let ctrl_c = async {
            let _ = tokio::signal::ctrl_c().await;
        };
        #[cfg(unix)]
        let terminate = async {
            if let Ok(mut sig) =
                tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
            {
                sig.recv().await;
            }
        };
        #[cfg(not(unix))]
        let terminate = std::future::pending::<()>();

        tokio::select! {
            _ = ctrl_c => {}
            _ = terminate => {}
        }
        sig_cancel.cancel();
    });

    match cli.transport {
        TransportMode::Http => {
            serve_http(state, &cli.host, cli.port, cancel.clone()).await?;
        }
        TransportMode::Stdio => {
            tracing::info!("starting MCP server over stdio transport");
            let server = RosDistroMcpServer::new(state);
            let running = server
                .serve(stdio_pipes())
                .await
                .map_err(|err| anyhow::anyhow!("stdio MCP server failed to initialize: {err}"))?;
            let _ = running.waiting().await;
            cancel.cancel();
        }
    }

    if let Some(handle) = refresh_handle {
        let _ = handle.await;
    }

    Ok(())
}
