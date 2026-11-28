FROM python:3.12-slim

# ffmpeg: video posters and metadata. pillow-heif ships its own libheif wheel for arm64.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir .
COPY alembic.ini ./
COPY migrations ./migrations
COPY --chmod=755 entrypoint.sh ./

RUN useradd --create-home --uid 1000 pivault
USER pivault

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8000/api/health')"
# Runs `alembic upgrade head` first unless PIVAULT_RUN_MIGRATIONS=false (set that on the worker).
ENTRYPOINT ["/app/entrypoint.sh"]
# --forwarded-allow-ips=*: trust X-Forwarded-For from any peer so the login rate limiter sees
# the real client IP instead of Caddy's. Safe only because this port is not published in
# production: the sole peer that can reach it is the reverse proxy on the Docker network.
# If you ever publish port 8000 directly, drop this flag (clients could spoof their IP).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=*"]
