FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app
COPY backend/pyproject.toml ./
RUN pip install --no-cache-dir \
      "redis[hiredis]>=5.3,<6" \
      "arq>=0.28,<0.29"
COPY backend/app ./app
CMD ["python", "-m", "app.workers"]
