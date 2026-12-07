# Pinned official Python linux/amd64 base; suitable for x86-64 Unraid.
ARG BASE_IMAGE=python:3.12-slim-bookworm@sha256:9c47360a2a0355e2da18516d0b1c2126ec22c195d2185e97347c9d98398c5bef
FROM ${BASE_IMAGE}
LABEL org.opencontainers.image.title="CanalWatch" \
      org.opencontainers.image.description="Burlington Canal Lift Bridge prediction backend" \
      org.opencontainers.image.version="1.3.2" \
      org.opencontainers.image.licenses="MIT"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/vendor:/app DATA_DIR=/data TZ=America/Toronto
WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --require-hashes --target /app/vendor -r /app/requirements.txt \
    && mkdir -p /data && chown 99:100 /data
COPY canalwatch /app/canalwatch
COPY LICENSE /app/LICENSE
USER 99:100
EXPOSE 8080
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health/live', timeout=3).read()"]
CMD ["python", "-m", "uvicorn", "canalwatch.api:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--no-access-log"]
