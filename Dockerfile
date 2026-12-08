# NGM | Geological 3D Dashboard - container for Google Cloud Run (or any container host).
# The image holds application code only: no data, no credentials, no test fixtures.
# Credentials are injected at runtime from the host's secret manager (see docs/hosting.md).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src \
    NGM_CONFIG_DIR=/app/config \
    MALLOC_ARENA_MAX=2
# MALLOC_ARENA_MAX=2 (v4.8): glibc otherwise keeps one malloc arena per thread (job worker, memory
# watch, HTTP threads, GDAL); freed memory stays in each arena and the container working set grows
# towards the 512 MB limit although Python has released the objects.

WORKDIR /app
# libexpat1: the GDAL bundled in the rasterio wheel links the system Expat library (libexpat.so.1),
# which python:3.12-slim no longer ships - without it `import rasterio` fails and terrain is disabled
# (v4.4 production: "ImportError: libexpat.so.1: cannot open shared object file").
RUN apt-get update \
    && apt-get install -y --no-install-recommends libexpat1 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && python -c "import rasterio; print('rasterio', rasterio.__version__, 'GDAL', rasterio.__gdal_version__)"
COPY src ./src
COPY config ./config

# Unprivileged user with a read-only view of the application; the app writes no files.
RUN useradd --create-home --uid 10001 ngm && chown -R root:root /app && chmod -R a-w /app
USER ngm

# Cloud Run sets PORT. NGM_AUTH_MODE defaults to oauth; the server refuses to start unless its
# configuration is complete and safe (allowlist, https URL, read-only Drive scope...).
CMD ["sh", "-c", "exec python -m ngm3d.cli serve --host 0.0.0.0 --port ${PORT:-8080}"]
