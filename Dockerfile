FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    GUITAR_HUB_MODE=cloud \
    GUITAR_HUB_INTERNATIONAL=0 \
    GUITAR_HUB_HOST=0.0.0.0 \
    GUITAR_HUB_DATA=/tmp/guitar-hub-data

WORKDIR /app

COPY requirements-cloud.txt ./
RUN pip install --upgrade pip && pip install -r requirements-cloud.txt

COPY hub ./hub

RUN useradd -m -u 10001 appuser && mkdir -p /tmp/guitar-hub-data && chown -R appuser:appuser /app /tmp/guitar-hub-data
USER appuser

EXPOSE 8765

# 1 worker garantiza consistencia sobre SQLite local + snapshots atómicos hacia Supabase Postgres.
CMD ["sh", "-c", "uvicorn hub.server:app --host 0.0.0.0 --port ${PORT:-8765} --workers 1 --proxy-headers --forwarded-allow-ips='*'"]
