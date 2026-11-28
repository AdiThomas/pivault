import asyncio
import importlib
import os
import re

from fastapi.testclient import TestClient

from tests.conftest import Headers
from tests.helpers import put_file, tus_meta


def _value(text: str, name: str, labels: str = "") -> float:
    match = re.search(rf"^{re.escape(name + labels)} (\S+)$", text, re.MULTILINE)
    assert match, f"{name}{labels} not in /metrics"
    return float(match.group(1))


def test_metrics_exposes_the_agreed_names(client: TestClient) -> None:
    r = client.get("/metrics")  # no auth: only reachable inside the Docker network
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    text = r.text
    for line in (
        "# TYPE pivault_http_requests_total counter",
        "# TYPE pivault_http_request_duration_seconds histogram",
        "# TYPE pivault_uploads_total counter",
        "# TYPE pivault_upload_bytes_total counter",
        "# TYPE pivault_dedup_hits_total counter",
        "# TYPE pivault_processing_failures_total counter",
        "# TYPE pivault_assets gauge",
        "# TYPE pivault_disk_free_bytes gauge",
        "# TYPE pivault_disk_total_bytes gauge",
    ):
        assert line in text, line
    for kind in ("photo", "video", "file"):
        assert _value(text, "pivault_assets", f'{{kind="{kind}"}}') >= 0
    assert _value(text, "pivault_disk_total_bytes") >= _value(text, "pivault_disk_free_bytes") > 0
    assert client.get("/api/metrics").status_code == 404


def test_upload_and_dedup_counters(client: TestClient, user: Headers) -> None:
    before = client.get("/metrics").text
    data = os.urandom(1000)
    put_file(client, user, "m.bin", data)
    put_file(client, user, "m-again.bin", data)  # duplicate
    # A tus upload counts through the same code path.
    created = client.post(
        "/api/uploads",
        headers={**user, "Upload-Length": "500", "Upload-Metadata": tus_meta(filename="t.bin")},
    )
    client.patch(
        created.headers["Location"],
        headers={**user, "Content-Type": "application/offset+octet-stream", "Upload-Offset": "0"},
        content=os.urandom(500),
    )
    after = client.get("/metrics").text

    def delta(name: str, labels: str = "") -> float:
        return _value(after, name, labels) - _value(before, name, labels)

    assert delta("pivault_uploads_total") == 2
    assert delta("pivault_upload_bytes_total") == 1500
    assert delta("pivault_dedup_hits_total") == 1
    assert delta("pivault_assets", '{kind="file"}') == 2


def test_http_metrics_use_route_templates(client: TestClient, user: Headers) -> None:
    asset = put_file(client, user)
    for _ in range(3):
        client.get(f"/api/assets/{asset['id']}", headers=user)
    client.get("/api/assets/00000000-0000-0000-0000-000000000000", headers=user)
    client.get("/no/such/page")
    text = client.get("/metrics").text

    ok = '{method="GET",route="/api/assets/{asset_id}",status="200"}'
    assert _value(text, "pivault_http_requests_total", ok) >= 3
    missing = '{method="GET",route="/api/assets/{asset_id}",status="404"}'
    assert _value(text, "pivault_http_requests_total", missing) >= 1
    assert (
        _value(text, "pivault_http_requests_total", '{method="GET",route="unmatched",status="404"}')
        >= 1
    )
    assert (
        _value(text, "pivault_http_requests_total", '{method="GET",route="/metrics",status="200"}')
        >= 1
    )
    count = '{method="GET",route="/api/assets/{asset_id}"}'
    assert _value(text, "pivault_http_request_duration_seconds_count", count) >= 4
    # Raw ids never become label values.
    assert asset["id"] not in text


def test_processing_failure_is_counted(client: TestClient, user: Headers) -> None:
    before = _value(client.get("/metrics").text, "pivault_processing_failures_total")
    r = client.post(
        "/api/assets",
        headers=user,
        files={"file": ("broken.jpg", b"this is not a jpeg " + os.urandom(8), "image/jpeg")},
    )
    assert r.status_code == 201 and r.json()["asset"]["status"] == "failed"
    after = _value(client.get("/metrics").text, "pivault_processing_failures_total")
    assert after == before + 1
    thumb = client.get(f"/api/assets/{r.json()['asset']['id']}/thumbnail", headers=user)
    assert thumb.status_code == 404


def test_app_can_be_rebuilt_without_metric_reregistration_errors() -> None:
    import app.main as main
    import app.metrics as metrics
    from app.db import engine

    # The second TestClient runs on its own event loop. asyncpg connections are bound to the
    # loop that opened them, so hand each client a fresh pool (close=False leaves the other
    # loop's connections alone instead of trying to close them from the wrong loop).
    def fresh_pool() -> None:
        asyncio.run(engine.dispose(close=False))

    original = main.app
    try:
        importlib.reload(metrics)  # would raise "Duplicated timeseries" on a shared registry
        rebuilt = importlib.reload(main).app
        assert rebuilt is not original
        fresh_pool()
        with TestClient(rebuilt) as second:
            assert second.get("/metrics").status_code == 200
    finally:
        fresh_pool()
        main.app = original
