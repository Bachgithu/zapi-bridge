# ZAPI Bridge on your own server. Standard library only: nothing is installed with pip.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ZAPI_BIND=0.0.0.0

# Non-root user with a fixed uid so the data folder permissions are predictable.
RUN groupadd --system --gid 10001 zapi \
 && useradd --system --uid 10001 --gid zapi --home-dir /data --no-create-home --shell /usr/sbin/nologin zapi \
 && mkdir -p /data && chown zapi:zapi /data

WORKDIR /app
COPY zapi_bridge.py ./
COPY bridge/ ./bridge/

# .env, config.local.json and runtime/ live in /data (a volume or bind mount), outside the image.
USER zapi
EXPOSE 8787 8788 8789

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python3", "-c", "import urllib.request as u; r = u.Request('http://127.0.0.1:8787/api/status', headers={'Host': '127.0.0.1:8787'}); raise SystemExit(0 if u.urlopen(r, timeout=4).status == 200 else 1)"]

ENTRYPOINT ["python3", "/app/zapi_bridge.py", "--home", "/data"]
# Add --watch (and optionally --dry-run) to start watching when the container starts.
CMD ["ui", "--no-browser", "--port", "8787"]
