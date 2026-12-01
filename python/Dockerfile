# Multi-stage production container for the Python ROS Distro V3 Cache MCP Server
FROM python:3.13-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

# Install build dependencies only in the builder stage
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        libyaml-dev \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY src ./src

RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install .

FROM python:3.13-slim AS runtime

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    ROSDISTRO_MCP_HOST=0.0.0.0 \
    ROSDISTRO_MCP_PORT=8000

RUN apt-get update && apt-get install -y --no-install-recommends \
        libyaml-0-2 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system rosdistro \
    && useradd --system --gid rosdistro --create-home --home-dir /app rosdistro

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv

RUN mkdir -p /data/prebuilt /data/cache && chown -R rosdistro:rosdistro /app /data

USER rosdistro

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)" || exit 1

ENTRYPOINT ["rosdistro-mcp"]
CMD ["--transport", "http", "--host", "0.0.0.0", "--port", "8000"]
