# Snapshot worker image for Railway cron (rock-preview prep OR production workers).
# NOT the public `dent` web service. Does not flip DNS/public URL.
#
# Build from repo root:
#   docker build -f deploy/workers/Dockerfile -t dent-snapshot-workers .
#
# Start command selects the path:
#   deploy/workers/run_prep_pass.sh  → rock-preview prep (default CMD)
#   deploy/workers/run_prod_pass.sh  → production live claim→capture→upload
#
# public.ecr.aws mirror — do not depend on docker.io rate limits.
FROM public.ecr.aws/docker/library/python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    DENT_DEPLOYMENT_MODE=prep \
    PYTHONPATH=/app/backend

WORKDIR /app

COPY deploy/workers/requirements.txt deploy/workers/requirements.txt
RUN pip install -r deploy/workers/requirements.txt

COPY backend/physics backend/physics
COPY backend/persistence backend/persistence
COPY deploy/workers/run_prep_pass.sh deploy/workers/run_prep_pass.sh
COPY deploy/workers/run_prod_pass.sh deploy/workers/run_prod_pass.sh

# Strip CR so Windows checkouts cannot break Linux shebang exec.
RUN sed -i 's/\r$//' deploy/workers/run_prep_pass.sh deploy/workers/run_prod_pass.sh \
    && chmod +x deploy/workers/run_prep_pass.sh deploy/workers/run_prod_pass.sh \
    && useradd --system --no-create-home dent
USER dent

# Cron services must exit. Default CMD is prep; production overrides startCommand.
CMD ["deploy/workers/run_prep_pass.sh"]
