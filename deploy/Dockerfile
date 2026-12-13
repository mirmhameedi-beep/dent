# Combined Dent image: preview proxy (public) + staging API (localhost only).
# Build context: the repository root.
#   docker build -f deploy/Dockerfile -t dent-rock .
# Not used by the existing preview service (web-preview/Dockerfile) or by production.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    HOST=0.0.0.0 \
    PORT=8080 \
    STAGING_PORT=8090 \
    DENT_TRUST_PROXY=1

WORKDIR /app

COPY deploy/requirements.txt deploy/requirements.txt
RUN pip install -r deploy/requirements.txt

# Only what runs. Excluded paths are listed in deploy/Dockerfile.dockerignore.
COPY backend/staging_api.py backend/staging_delta.py backend/
COPY backend/physics backend/physics
COPY backend/persistence backend/persistence
COPY web-preview/server.py web-preview/
COPY web-preview/static web-preview/static
COPY deploy/run.py deploy/run.py

# Unprivileged runtime user; nothing in the app writes to disk.
RUN useradd --system --no-create-home dent
USER dent

EXPOSE 8080
CMD ["python", "deploy/run.py"]
