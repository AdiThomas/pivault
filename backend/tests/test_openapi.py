"""backend/openapi.json is what the mobile app is checked against: keep it current."""

import json
from pathlib import Path

from app.main import app

SCHEMA = Path(__file__).resolve().parent.parent / "openapi.json"


def test_exported_schema_is_current() -> None:
    exported = json.loads(SCHEMA.read_text(encoding="utf-8"))
    assert exported == app.openapi(), "run: python3 scripts/export_openapi.py"


def test_schema_lists_the_pi_and_trash_routes() -> None:
    paths = app.openapi()["paths"]
    for path in ("/api/pi/actions/{action}", "/api/audit", "/api/trash", "/api/uploads"):
        assert path in paths
    assert "/metrics" not in paths  # internal, not part of the client API
