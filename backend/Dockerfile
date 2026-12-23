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
# The one dependency the PDF probe image gets, taken from the hash-verified venv.
RUN mkdir /opt/probe-site \
 && cp -r /opt/venv/lib/python3.12/site-packages/pypdfium2* /opt/probe-site/

# ---------- isolated PDF probe (build with --target pdf-probe) ----------
# Only Python, pypdfium2 (from the hash-verified venv) and two scripts: no application code,
# no other dependency. Must run with no network, secrets or storage: see docker-compose.yml.
FROM ${PYTHON_IMAGE} AS pdf-probe
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN pip uninstall --yes --root-user-action=ignore pip \
 && groupadd --system --gid 10002 pdfprobe \
 && useradd --system --uid 10002 --gid pdfprobe --no-create-home --shell /usr/sbin/nologin pdfprobe
COPY --from=build /opt/probe-site/ /usr/local/lib/python3.12/site-packages/
COPY --chown=root:root app/services/documents/pdf_probe.py \
     app/services/documents/pdf_probe_server.py /opt/probe/
USER 10002:10002
HEALTHCHECK --interval=15s --timeout=5s --start-period=5s --retries=3 \
  CMD ["python", "-I", "/opt/probe/pdf_probe_server.py", "--healthcheck"]
ENTRYPOINT ["python", "-I", "/opt/probe/pdf_probe_server.py"]

# ---------- runtime stage (default target: keep last) ----------
FROM ${PYTHON_IMAGE} AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}"

RUN groupadd --system --gid 10001 patramiq \
 && useradd --system --uid 10001 --gid patramiq --no-create-home --shell /usr/sbin/nologin patramiq

COPY --from=build /opt/venv /opt/venv
# Document storage root (mount a dedicated volume here). Owned by the service user, 0700;
# a fresh named volume inherits this ownership and mode.
RUN mkdir -p /var/lib/patramiq/storage \
 && chown 10001:10001 /var/lib/patramiq/storage \
 && chmod 0700 /var/lib/patramiq/storage
WORKDIR /srv
COPY --chown=root:root app ./app
# Migrations ship in the image but run only via the one-shot `migrate` service, which alone
# receives the migrator credential.
COPY --chown=root:root alembic.ini ./alembic.ini
COPY --chown=root:root migrations ./migrations
COPY --chown=root:root scripts/purge_auth_events.py ./scripts/purge_auth_events.py
COPY --chown=root:root scripts/reconcile_storage.py ./scripts/reconcile_storage.py

USER 10001:10001
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; r=urllib.request.Request('http://127.0.0.1:8000/api/v1/health', headers={'Host':'localhost'}); sys.exit(0 if urllib.request.urlopen(r, timeout=2).status==200 else 1)"]

# X-Forwarded-* is ignored (client IP = TCP peer) so spoofed headers cannot poison IP rate
# limits. Behind a trusted reverse proxy, replace --no-proxy-headers with
# --proxy-headers --forwarded-allow-ips=<proxy address>.
CMD ["uvicorn", "app.main:get_app", "--factory", \
     "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", \
     "--no-server-header", "--timeout-keep-alive", "5", \
     "--limit-concurrency", "200", "--timeout-graceful-shutdown", "20"]
