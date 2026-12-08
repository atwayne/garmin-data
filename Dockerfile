# Image for the garmin-data sync job (Garmin Connect -> SQLite).
FROM python:3.12-slim-bookworm

# uv installs the locked project; ca-certificates for the Garmin API; tzdata for TZ.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy into the layer instead of hardlinking across the uv cache mount.
ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1

# Dependency layer stays cached when only the entrypoint changes.
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev

# `sync` is installed in the project venv (see pyproject [project.scripts]).
ENV PATH="/app/.venv/bin:${PATH}" \
    VIRTUAL_ENV="/app/.venv" \
    PYTHONUNBUFFERED=1

COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

# No args: repeat `sync` on GARMIN_SYNC_INTERVAL. Args: run that command once.
ENTRYPOINT ["docker-entrypoint.sh"]
