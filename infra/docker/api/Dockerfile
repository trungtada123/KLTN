FROM ghcr.io/astral-sh/uv:0.9.17 AS uv

FROM python:3.12-slim AS runtime

COPY --from=uv /uv /usr/local/bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH

WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --extra news --no-cache
COPY backend/app ./app
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./alembic.ini
COPY backend/scripts ./scripts
COPY data/fixtures /app/data/fixtures
COPY data/manifests /app/data/manifests
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

FROM runtime AS etl

RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-vie tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements-etl.txt backend/requirements-financial-pdf.txt /opt/astrofi-etl/
# The 3.11 BCTC worker supplies the remaining SDK dependencies from its own venv.
RUN uv venv --python /usr/local/bin/python /opt/prefect \
    && uv pip install --python /opt/prefect/bin/python --no-cache -r /opt/astrofi-etl/requirements-etl.txt \
    && uv pip install --python /opt/venv/bin/python --no-cache -r /opt/astrofi-etl/requirements-financial-pdf.txt \
    && uv pip install --target /opt/astrofi-etl/parser-packages --no-cache --no-deps \
        landingai-ade==1.18.1 distro==1.9.0 sniffio==1.3.1

COPY infra/docker/etl/runtime.py infra/docker/etl/issuers.json /opt/astrofi-etl/
COPY --chmod=755 infra/docker/etl/preview-worker-python /opt/astrofi-etl/preview-worker-python
