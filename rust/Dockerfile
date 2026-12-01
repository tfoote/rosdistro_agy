# syntax=docker/dockerfile:1.7

# ---------------------------------------------------------------------------
# Stage 1: Build static-ish optimized Rust release binary
# ---------------------------------------------------------------------------
FROM rust:1-slim-bookworm AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    cmake \
    pkg-config \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build

# Cache dependency compilation
COPY Cargo.toml Cargo.lock ./
RUN mkdir -p src schemas \
    && echo "fn main() {}" > src/main.rs \
    && echo "" > src/lib.rs \
    && cargo build --release --locked \
    && rm -rf src target/release/.fingerprint/rosdistro* target/release/deps/rosdistro* target/release/rosdistro*

# Build actual binary with embedded Draft 2020-12 schema
COPY schemas ./schemas
COPY src ./src
RUN touch src/lib.rs src/main.rs \
    && cargo build --release --locked --bin rosdistro-mcp \
    && ./target/release/rosdistro-mcp --help | grep -q -- "--cache-dir"

# ---------------------------------------------------------------------------
# Stage 2: Minimal distroless non-root runtime
# ---------------------------------------------------------------------------
FROM gcr.io/distroless/cc-debian12:nonroot

COPY --from=builder /build/target/release/rosdistro-mcp /usr/local/bin/rosdistro-mcp

ENV ROSDISTRO_MCP_HOST=0.0.0.0 \
    ROSDISTRO_MCP_PORT=8000

EXPOSE 8000

ENTRYPOINT ["/usr/local/bin/rosdistro-mcp"]
CMD ["--transport", "http", "--host", "0.0.0.0", "--port", "8000"]
