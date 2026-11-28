"""Prometheus metrics. One private registry, created once at import, so re-creating the app
(tests, reloads) never trips "Duplicated timeseries" on the global default registry."""

import time
from collections.abc import Iterator

from fastapi import APIRouter, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from prometheus_client.core import CounterMetricFamily, Metric
from prometheus_client.registry import Collector
from sqlalchemy import func, select
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import storage
from app.db import SessionLocal
from app.models import Asset, AssetKind, AssetStatus

REGISTRY = CollectorRegistry()

HTTP_REQUESTS = Counter(
    "pivault_http_requests_total",
    "HTTP requests by method, route template and status code.",
    ["method", "route", "status"],
    registry=REGISTRY,
)
HTTP_DURATION = Histogram(
    "pivault_http_request_duration_seconds",
    "HTTP request duration by method and route template.",
    ["method", "route"],
    registry=REGISTRY,
)
UPLOADS = Counter("pivault_uploads_total", "New assets stored.", registry=REGISTRY)
UPLOAD_BYTES = Counter("pivault_upload_bytes_total", "Bytes of new assets.", registry=REGISTRY)
DEDUP_HITS = Counter(
    "pivault_dedup_hits_total", "Uploads that matched an existing asset.", registry=REGISTRY
)
ASSETS = Gauge("pivault_assets", "Assets not in the trash, by kind.", ["kind"], registry=REGISTRY)
DISK_FREE = Gauge("pivault_disk_free_bytes", "Free bytes on the storage root.", registry=REGISTRY)
DISK_TOTAL = Gauge("pivault_disk_total_bytes", "Size of the storage root.", registry=REGISTRY)


class _ProcessingFailures(Collector):
    """pivault_processing_failures_total.

    Thumbnailing normally runs in the ARQ worker, a different process from the one serving
    /metrics, so an in-process counter here would stay at zero in production. The value is
    read from the database at scrape time instead: the number of assets whose processing
    failed. It only goes down when such an asset is purged, which Prometheus treats as a
    counter reset.
    """

    def __init__(self) -> None:
        self.value = 0

    def collect(self) -> Iterator[Metric]:
        family = CounterMetricFamily(
            "pivault_processing_failures", "Assets whose post-upload processing failed."
        )
        family.add_metric([], self.value)
        yield family


PROCESSING_FAILURES = _ProcessingFailures()
REGISTRY.register(PROCESSING_FAILURES)

_KNOWN_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}


class MetricsMiddleware:
    """Pure ASGI (no BaseHTTPMiddleware) so streamed request bodies pass through untouched."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status_code = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            # The router stores the matched route in the scope. Unmatched requests share one
            # label so scanners probing random URLs cannot blow up the label cardinality.
            route = getattr(scope.get("route"), "path", None) or "unmatched"
            method = scope["method"] if scope["method"] in _KNOWN_METHODS else "OTHER"
            HTTP_REQUESTS.labels(method, route, str(status_code)).inc()
            HTTP_DURATION.labels(method, route).observe(time.perf_counter() - started)


async def _refresh_snapshot() -> None:
    async with SessionLocal() as db:
        rows = await db.execute(
            select(Asset.kind, func.count()).where(Asset.deleted_at.is_(None)).group_by(Asset.kind)
        )
        counts = {AssetKind(kind): n for kind, n in rows}
        failed = await db.scalar(
            select(func.count()).select_from(Asset).where(Asset.status == AssetStatus.failed)
        )
    for kind in AssetKind:
        ASSETS.labels(kind.value).set(counts.get(kind, 0))
    PROCESSING_FAILURES.value = failed or 0
    total, free = storage.disk_usage()
    DISK_TOTAL.set(total)
    DISK_FREE.set(free)


router = APIRouter(tags=["system"])


@router.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    """Unauthenticated on purpose: only reachable on the Docker network (Caddy does not
    route it). Totals are instance-wide, never per user."""
    await _refresh_snapshot()
    return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)
