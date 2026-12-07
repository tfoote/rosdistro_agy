use std::path::PathBuf;

use clap::{Parser, ValueEnum};

pub const DEFAULT_INDEX_URL: &str =
    "https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml";

#[derive(Debug, Clone, Copy, PartialEq, Eq, ValueEnum)]
pub enum TransportMode {
    Http,
    Stdio,
}

#[derive(Debug, Clone, Parser)]
#[command(
    name = "rosdistro-mcp",
    version,
    about = "Self-contained ROS Distro V3 Extended Cache MCP Server"
)]
pub struct Cli {
    /// Transport mode (`http` = stateless Streamable HTTP + ops routes; `stdio` = JSON-RPC over stdin/stdout)
    #[arg(long, value_enum, default_value_t = TransportMode::Http)]
    pub transport: TransportMode,

    /// Bind address for `--transport http`
    #[arg(long, env = "ROSDISTRO_MCP_HOST", default_value = "127.0.0.1")]
    pub host: String,

    /// Bind port for `--transport http`
    #[arg(long, env = "ROSDISTRO_MCP_PORT", default_value_t = 8000)]
    pub port: u16,

    /// Local directory containing `<distro>-extended-cache.json` and/or `.json.zst` files
    #[arg(long)]
    pub cache_dir: Option<PathBuf>,

    /// `http://`, `https://`, `file://`, or local filesystem path to `index-v4.yaml`
    #[arg(long)]
    pub index_url: Option<String>,

    /// Comma-separated distro names (e.g. `humble,jazzy,rolling`) or `all`
    #[arg(long)]
    pub distros: Option<String>,

    /// Background polling interval in seconds (`0` disables background refresh)
    #[arg(long, default_value_t = 900)]
    pub refresh_interval: u64,

    /// Override path to JSON Schema Draft 2020-12 file used for strict cache validation
    #[arg(long)]
    pub schema_path: Option<PathBuf>,

    /// Path to prebuilt index directory (load on startup, or write target with `--prebuild`)
    #[arg(long)]
    pub prebuilt_path: Option<PathBuf>,

    /// Ingest, strictly validate, compile prebuilt artifact to `--prebuilt-path`, and exit
    #[arg(long, default_value_t = false)]
    pub prebuild: bool,

    /// Strictly validate all resolved cache files against `--schema-path` and exit
    #[arg(long, default_value_t = false)]
    pub validate_only: bool,

    /// Optional positional cache files for `--validate-only`
    pub cache_files: Vec<PathBuf>,
}

impl Cli {
    /// Resolve the effective index URL when neither `--cache-dir`, `--index-url`,
    /// `--prebuilt-path`, nor positional cache files are provided.
    pub fn effective_index_url(&self) -> Option<String> {
        if let Some(url) = &self.index_url {
            return Some(url.clone());
        }
        if self.cache_dir.is_none()
            && self.prebuilt_path.is_none()
            && (!self.validate_only || self.cache_files.is_empty())
        {
            return Some(DEFAULT_INDEX_URL.to_string());
        }
        None
    }

    /// Resolve the output path for `--prebuild` (defaults to `./prebuilt`).
    pub fn effective_prebuild_output(&self) -> PathBuf {
        self.prebuilt_path
            .clone()
            .unwrap_or_else(|| PathBuf::from("./prebuilt"))
    }
}
