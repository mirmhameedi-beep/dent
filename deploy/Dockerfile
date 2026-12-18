# Combined Dent image: preview proxy (public) + staging API (localhost only).
# Build context: the repository root.
#   docker build -f deploy/Dockerfile -t dent-rock .
#   docker build -f deploy/Dockerfile --build-arg FAST_CORE=0 -t dent-rock .   # pure Python (slower)
# Not used by the existing preview service (web-preview/Dockerfile) or by production.

# ---- stage 1: compile the optional Cython fast core (same recipe as the Stage 1 Linux CI) ----
# The compiler stays in this stage; only the .so is copied forward. If the build fails, the image
# build fails: we never silently ship the slow path.
# public.ecr.aws mirror of library/python — CI/container builds must not depend on docker.io rate limits
FROM public.ecr.aws/docker/library/python:3.12-slim AS fastcore
ARG FAST_CORE=1
RUN if [ "$FAST_CORE" = "1" ]; then \
      apt-get update && apt-get install -y --no-install-recommends build-essential \
      && rm -rf /var/lib/apt/lists/* \
      && pip install --no-cache-dir "setuptools>=68" "Cython>=3.0,<4.0"; \
    fi
WORKDIR /build
COPY backend/physics/_fast_core.pyx backend/physics/setup.py ./
RUN mkdir /out \
    && if [ "$FAST_CORE" = "1" ]; then \
         CC=gcc python setup.py build_ext --inplace \
         && cp _fast_core*.so /out/ \
         && ls -l /out; \
       fi

# ---- stage 2: runtime ----
FROM public.ecr.aws/docker/library/python:3.12-slim

ARG FAST_CORE=1
# When FAST_CORE=1, staging fails closed at boot if the .so did not load.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    HOST=0.0.0.0 \
    PORT=8080 \
    STAGING_PORT=8090 \
    DENT_TRUST_PROXY=1 \
    DENT_REQUIRE_FAST_CORE=${FAST_CORE}

WORKDIR /app

COPY deploy/requirements.txt deploy/requirements.txt
# Volume-backed embedded MinIO (optional; DENT_S3_EMBEDDED=1). Fetch a pinned
# GitHub release asset — bare dl.min.io returned 410; quay.io returned 401.
ARG MINIO_RELEASE=RELEASE.2024-10-02T17-50-41Z
RUN pip install -r deploy/requirements.txt \
    && apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && curl -fsSL \
         "https://github.com/minio/minio/releases/download/${MINIO_RELEASE}/minio.${MINIO_RELEASE}_linux-amd64" \
         -o /usr/local/bin/minio \
    && chmod +x /usr/local/bin/minio \
    && minio --version \
    && apt-get purge -y curl \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

# Only what runs. Excluded paths are listed in deploy/Dockerfile.dockerignore.
COPY backend/staging_api.py backend/staging_delta.py backend/staging_marks.py backend/staging_mark_store.py backend/
COPY backend/physics backend/physics
COPY backend/persistence backend/persistence
COPY --from=fastcore /out/ backend/physics/
COPY web-preview/server.py web-preview/
COPY web-preview/static web-preview/static
COPY deploy/run.py deploy/run.py

# Fail the build (not the first strike) if the fast core was requested but does not load.
RUN if [ "$FAST_CORE" = "1" ]; then \
      cd backend && python -c "from physics.carving import HAS_FAST_CORE; assert HAS_FAST_CORE, 'fast core did not load'; print('fast core: ok')"; \
    fi

# Unprivileged runtime user. Embedded MinIO (optional) writes only under the
# mounted volume (DENT_S3_DATA_DIR, default /data/minio).
RUN useradd --system --no-create-home dent
USER dent

EXPOSE 8080
CMD ["python", "deploy/run.py"]
