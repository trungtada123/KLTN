# Compose supplies the project's API build as news-base. ML packages are worker-only.
ARG BASE_IMAGE=news-base
FROM ${BASE_IMAGE}
COPY backend/requirements-financial-pdf.txt /tmp/s3-client.txt
RUN uv pip install --no-cache --python /opt/venv/bin/python \
        --index https://download.pytorch.org/whl/cpu torch==2.5.1+cpu && \
    uv pip install --no-cache --python /opt/venv/bin/python \
        -r /tmp/s3-client.txt sentence-transformers==3.2.1 transformers==4.46.3 \
        numpy==1.26.4 accelerate==0.34.2 sentencepiece==0.2.1
COPY backend/app /app/backend/app
COPY backend/scripts/news_sync.py /app/backend/scripts/news_sync.py
ENTRYPOINT ["python", "-m", "scripts.news_sync"]
