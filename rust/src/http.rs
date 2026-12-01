use std::net::SocketAddr;
use std::sync::Arc;

use anyhow::{Context, Result};
use axum::extract::State;
use axum::http::StatusCode;
use axum::response::IntoResponse;
use axum::routing::get;
use axum::{Json, Router};
use rmcp::transport::streamable_http_server::session::never::NeverSessionManager;
use rmcp::transport::streamable_http_server::{StreamableHttpServerConfig, StreamableHttpService};
use serde_json::json;
use tokio_util::sync::CancellationToken;

use crate::mcp::RosDistroMcpServer;
use crate::state::CatalogState;

/// Build the Axum router exposing:
/// - `/mcp` (stateless Streamable HTTP with JSON responses)
/// - `GET /healthz`
/// - `GET /readyz`
pub fn build_router(
    state: Arc<CatalogState>,
    host: &str,
    cancel: CancellationToken,
) -> Router {
    let mcp_server = RosDistroMcpServer::new(state.clone());

    let mut config = StreamableHttpServerConfig::default();
    config.legacy_session_mode = false;
    config.json_response = true;
    config.cancellation_token = cancel;

    // Preserve loopback Host validation for local binds; allow reverse-proxy Host headers
    // when explicitly bound to wildcard or non-loopback addresses.
    if matches!(host, "0.0.0.0" | "::" | "[::]") {
        config = config.disable_allowed_hosts();
    } else if !matches!(host, "127.0.0.1" | "localhost" | "::1") {
        config = config.with_allowed_hosts(["localhost", "127.0.0.1", "::1", host]);
    }

    let mcp_service = StreamableHttpService::new(
        move || Ok(mcp_server.clone()),
        Arc::new(NeverSessionManager::default()),
        config,
    );

    Router::new()
        .route("/healthz", get(healthz_handler))
        .route("/readyz", get(readyz_handler))
        .nest_service("/mcp", mcp_service)
        .with_state(state)
}

async fn healthz_handler() -> impl IntoResponse {
    (StatusCode::OK, Json(json!({ "status": "ok" })))
}

async fn readyz_handler(State(state): State<Arc<CatalogState>>) -> impl IntoResponse {
    let (ready, payload) = state.readyz().await;
    let status = if ready {
        StatusCode::OK
    } else {
        StatusCode::SERVICE_UNAVAILABLE
    };
    (status, Json(payload))
}

/// Bind and serve the Axum HTTP server until `cancel` triggers.
pub async fn serve_http(
    state: Arc<CatalogState>,
    host: &str,
    port: u16,
    cancel: CancellationToken,
) -> Result<()> {
    let addr: SocketAddr = format!("{host}:{port}")
        .parse()
        .with_context(|| format!("invalid bind address '{host}:{port}'"))?;

    let router = build_router(state, host, cancel.clone());
    let listener = tokio::net::TcpListener::bind(addr)
        .await
        .with_context(|| format!("failed to bind HTTP server to {addr}"))?;

    tracing::info!("listening on http://{addr} (endpoints: /mcp, /healthz, /readyz)");

    axum::serve(listener, router)
        .with_graceful_shutdown(async move {
            cancel.cancelled().await;
        })
        .await
        .context("HTTP server terminated with error")?;

    Ok(())
}
