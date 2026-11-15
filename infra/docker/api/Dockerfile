FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app
COPY backend/pyproject.toml ./
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir \
      "fastapi>=0.141,<0.142" \
      "uvicorn[standard]>=0.52,<0.53" \
      "pydantic>=2.13,<2.14" \
      "pydantic-settings>=2.10,<3" \
      "sqlalchemy>=2.0,<2.1" \
      "psycopg[binary]>=3.3,<3.4" \
      "alembic>=1.19,<1.20" \
      "cryptography>=46,<47" \
      "httpx>=0.28,<0.29" \
      "websockets>=17,<18" \
      "feedparser>=6.0,<7" \
      "trafilatura>=2.2,<3" \
      "pymupdf>=1.28,<1.29"
COPY backend/app ./app
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./alembic.ini
COPY backend/scripts ./scripts
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
