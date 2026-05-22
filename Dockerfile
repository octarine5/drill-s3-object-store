# syntax=docker/dockerfile:1.6
FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# System deps (minimal). curl kept for healthchecks.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

# Install Python deps first for better layer caching
COPY requirements.txt pyproject.toml ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy source
COPY s3_object_store ./s3_object_store

# Install the package itself (so module path resolves cleanly)
RUN pip install --no-cache-dir --no-deps .

# Create non-root user and data directory
RUN groupadd --system --gid 1000 app \
    && useradd  --system --uid 1000 --gid app --home /app --shell /usr/sbin/nologin app \
    && mkdir -p /var/lib/s3store \
    && chown -R app:app /app /var/lib/s3store

USER app

EXPOSE 8000

# NOTE: The application currently hardcodes storage_base_path=/tmp/s3_object_store
# and db_path=":memory:" in s3_object_store/api.py. We symlink /tmp/s3_object_store
# to the PVC mount so blob data survives restarts. Metadata (SQLite) still lives
# in-memory until the app reads these from env vars.
RUN ln -s /var/lib/s3store /tmp/s3_object_store || true

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

CMD ["uvicorn", "s3_object_store.api:app", "--host", "0.0.0.0", "--port", "8000"]
