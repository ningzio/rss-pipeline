FROM python:3.12-slim
WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RSS_PIPELINE_CONFIG=/app/config.yaml \
    RSS_PIPELINE_STATE_DIR=/app/data

COPY pyproject.toml /tmp/build/
COPY rss_pipeline /tmp/build/rss_pipeline
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
RUN --mount=type=secret,id=pip_ca \
    if [ -f /run/secrets/pip_ca ]; then export PIP_CERT=/run/secrets/pip_ca; fi \
    && pip install --no-cache-dir /tmp/build \
    && mkdir /app/data \
    && chown 10001:10001 /app/data

USER 10001:10001
EXPOSE 8080
CMD ["uvicorn", "rss_pipeline.app:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--no-access-log", "--proxy-headers", "--forwarded-allow-ips", "*"]
