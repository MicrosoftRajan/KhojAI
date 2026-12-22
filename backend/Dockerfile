# syntax=docker/dockerfile:1
# PatramIQ API image: minimal, pinned, non-root.
# Base pinned by digest (python:3.12-slim, multi-arch index). Update deliberately + rescan.
ARG PYTHON_IMAGE=python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

# ---------- build stage: install hash-verified dependencies into a venv ----------
FROM ${PYTHON_IMAGE} AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
COPY requirements.txt /tmp/requirements.txt
# --require-hashes: any tampered or unpinned artefact fails the build.
RUN /opt/venv/bin/pip install --require-hashes --only-binary=:all: -r /tmp/requirements.txt

# ---------- runtime stage ----------
FROM ${PYTHON_IMAGE} AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}"

RUN groupadd --system --gid 10001 patramiq \
 && useradd --system --uid 10001 --gid patramiq --no-create-home --shell /usr/sbin/nologin patramiq

COPY --from=build /opt/venv /opt/venv
WORKDIR /srv
COPY --chown=root:root app ./app

USER 10001:10001
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; r=urllib.request.Request('http://127.0.0.1:8000/api/v1/health', headers={'Host':'localhost'}); sys.exit(0 if urllib.request.urlopen(r, timeout=2).status==200 else 1)"]

# Proxy headers are not trusted by default; configure --forwarded-allow-ips behind a known proxy.
CMD ["uvicorn", "app.main:get_app", "--factory", \
     "--host", "0.0.0.0", "--port", "8000", \
     "--no-server-header", "--timeout-keep-alive", "5", \
     "--limit-concurrency", "200", "--timeout-graceful-shutdown", "20"]
