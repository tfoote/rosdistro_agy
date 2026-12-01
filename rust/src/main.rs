use std::sync::Arc;

use anyhow::{Context, Result, bail};
use clap::Parser;
use rmcp::ServiceExt;
use rmcp::transport::io::stdio_pipes;
use tokio_util::sync::CancellationToken;
use tracing_subscriber::EnvFilter;

use rosdistro_mcp::cli::{Cli, TransportMode};
use rosdistro_mcp::http::serve_http;
use rosdistro_mcp::ingest::{CacheSourceSpec, IngestionClient, validate_local_files};
use rosdistro_mcp::mcp::RosDistroMcpServer;
use rosdistro_mcp::prebuilt::{load_prebuilt, write_prebuilt};
use rosdistro_mcp::schema::CacheSchemaValidator;
use rosdistro_mcp::search::tantivy_backend::TantivySearchBackend;
use rosdistro_mcp::state::{CatalogState, spawn_refresh_loop};

fn init_tracing() {
    let filter = EnvFilter::try_from_default_env()
        .unwrap_or_else(|_| EnvFilter::new("info,tantivy=warn"));
    // CRITICAL (§1.1): ALL logs go strictly to stderr so stdout remains 100% pure JSON-RPC in stdio mode!
    tracing_subscriber::fmt()
        .with_env_filter(filter)
        .with_writer(std::io::stderr)
        .with_ansi(false)
        .init();
}

fn build_source_spec(cli: &Cli) -> Result<CacheSourceSpec> {
    if let Some(index_url) = cli.effective_index_url() {
        Ok(CacheSourceSpec::IndexUrl {
            index_url,
            cache_dir: cli.cache_dir.clone(),
            distros_filter: cli.distros.clone(),
        })
    } else if let Some(cache_dir) = &cli.cache_dir {
        Ok(CacheSourceSpec::CacheDir {
            cache_dir: cache_dir.clone(),
            distros_filter: cli.distros.clone(),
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
    let cli = Cli::parse();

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
        let out_dir = cli.effective_prebuild_output();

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
