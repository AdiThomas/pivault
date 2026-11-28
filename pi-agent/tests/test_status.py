"""GET /status and GET /containers: full shape, degradation, parsers, SMART cache."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from conftest import RecordingRunner
from fastapi.testclient import TestClient

from pivault_agent import status
from pivault_agent.app import create_app
from pivault_agent.config import Config
from pivault_agent.model import Result, SmartDevice

STATUS_KEYS = {
    "cpu_percent",
    "load_avg",
    "mem_total_bytes",
    "mem_used_bytes",
    "temp_c",
    "uptime_s",
    "throttled",
    "disks",
    "smart",
    "snapraid",
    "backup",
    "tailscale",
    "job",
}
DISK_KEYS = {"mount", "device", "fstype", "total_bytes", "used_bytes"}
SMART_KEYS = {"device", "model", "health", "temp_c", "power_on_hours", "percent_used"}


def assert_status_shape(body: dict[str, Any]) -> None:
    assert set(body) == STATUS_KEYS
    assert isinstance(body["cpu_percent"], float)
    assert len(body["load_avg"]) == 3
    assert all(isinstance(x, float) for x in body["load_avg"])
    assert isinstance(body["mem_total_bytes"], int)
    assert isinstance(body["mem_used_bytes"], int)
    assert body["temp_c"] is None or isinstance(body["temp_c"], float)
    assert isinstance(body["uptime_s"], int)
    assert body["throttled"] is None or set(body["throttled"]) == {
        "under_voltage",
        "throttled",
        "raw",
    }
    assert isinstance(body["disks"], list)
    for disk in body["disks"]:
        assert set(disk) == DISK_KEYS
    assert isinstance(body["smart"], list)
    for item in body["smart"]:
        assert set(item) == SMART_KEYS
        assert item["health"] in {"PASSED", "FAILED", "unknown"}
    assert set(body["snapraid"]) == {"last_sync_at", "last_status"}
    assert set(body["backup"]) == {"last_run_at", "last_status"}
    assert set(body["tailscale"]) == {"online", "hostname", "ip"}
    assert set(body["job"]) == {"running", "started_at"}


def test_status_full_shape_with_every_tool_missing(cfg: Config, no_tools: object) -> None:
    """Real SystemRunner, no docker/smartctl/tailscale/vcgencmd/systemd, no status files."""
    with TestClient(create_app(cfg)) as client:
        response = client.get("/status")
        assert response.status_code == 200
        body = response.json()
        assert_status_shape(body)
        assert body["temp_c"] is None
        assert body["throttled"] is None
        assert body["smart"] == []
        assert body["snapraid"] == {"last_sync_at": None, "last_status": None}
        assert body["backup"] == {"last_run_at": None, "last_status": None}
        assert body["tailscale"] == {"online": False, "hostname": None, "ip": None}
        assert body["job"] == {"running": None, "started_at": None}
        assert client.get("/containers").json() == []
        assert client.get("/logs/agent").json() == {"name": "agent", "lines": []}
        assert client.get("/logs/pivault-api-1").json() == {"name": "pivault-api-1", "lines": []}


def test_unmounted_mounts_are_skipped(cfg: Config, rec: RecordingRunner) -> None:
    config = replace(cfg, mounts=("/", "/mnt/definitely-not-mounted"))
    with TestClient(create_app(config, rec)) as client:
        mounts = [d["mount"] for d in client.get("/status").json()["disks"]]
    assert "/mnt/definitely-not-mounted" not in mounts


SMART_NVME = {
    "model_name": "Samsung SSD 980 1TB",
    "smart_status": {"passed": True},
    "temperature": {"current": 41},
    "power_on_time": {"hours": 1234},
    "nvme_smart_health_information_log": {"percentage_used": 3},
}
SMART_SATA_FAILING = {
    "model_name": "WDC WD20EFRX",
    "smart_status": {"passed": False},
    "temperature": {"current": 33},
    "power_on_time": {"hours": 40000},
}


def test_status_with_everything_present(cfg: Config, rec: RecordingRunner) -> None:
    cfg.thermal_zone.write_text("51234\n")
    cfg.backup_status.parent.mkdir()
    cfg.backup_status.write_text(
        json.dumps({"last_run_at": "2026-11-16T02:30:00+00:00", "last_status": "running"})
    )
    cfg.snapraid_status.write_text(
        json.dumps({"last_run_at": "2026-11-15T03:00:00+00:00", "last_status": "failed"})
    )
    rec.outputs["vcgencmd"] = Result(0, "throttled=0x50005\n")
    rec.outputs["tailscale"] = Result(
        0,
        json.dumps(
            {
                "BackendState": "Running",
                "Self": {
                    "HostName": "pivault",
                    "Online": True,
                    "TailscaleIPs": ["100.101.102.103", "fd7a::1"],
                },
            }
        ),
    )
    rec.outputs["smartctl_scan"] = Result(
        0,
        json.dumps(
            {
                "devices": [
                    {"name": "/dev/sda", "type": "scsi"},
                    {"name": "/dev/sdb", "type": "sat"},
                    {"name": "/dev/sdc", "type": "scsi"},
                    {"name": "/dev/sd; reboot", "type": "sat"},
                ]
            }
        ),
    )
    # sda: a USB-NVMe bridge that only answers with -d sntl. smartctl exits non-zero (bit mask).
    rec.smart_outputs[("/dev/sda", "sntl")] = Result(4, json.dumps(SMART_NVME))
    rec.smart_outputs[("/dev/sdb", "sat")] = Result(8, json.dumps(SMART_SATA_FAILING))
    rec.smart_outputs[("/dev/sdc", "scsi")] = Result(2, "not json at all")

    with TestClient(create_app(cfg, rec)) as client:
        body = client.get("/status").json()
        assert_status_shape(body)
        assert body["temp_c"] == 51.2
        assert body["throttled"] == {"under_voltage": True, "throttled": True, "raw": "0x50005"}
        assert body["backup"] == {
            "last_run_at": "2026-11-16T02:30:00+00:00",
            "last_status": "running",
        }
        assert body["snapraid"] == {
            "last_sync_at": "2026-11-15T03:00:00+00:00",
            "last_status": "failed",
        }
        assert body["tailscale"] == {"online": True, "hostname": "pivault", "ip": "100.101.102.103"}
        assert body["smart"] == [
            {
                "device": "/dev/sda",
                "model": "Samsung SSD 980 1TB",
                "health": "PASSED",
                "temp_c": 41,
                "power_on_hours": 1234,
                "percent_used": 3,
            },
            {
                "device": "/dev/sdb",
                "model": "WDC WD20EFRX",
                "health": "FAILED",
                "temp_c": 33,
                "power_on_hours": 40000,
                "percent_used": None,
            },
            {
                "device": "/dev/sdc",
                "model": None,
                "health": "unknown",
                "temp_c": None,
                "power_on_hours": None,
                "percent_used": None,
            },
        ]
        # The scan's type is tried first, then the bridge fallbacks; the bogus name is dropped.
        assert rec.named("smartctl_info")[:2] == [
            ("smartctl_info", "/dev/sda", "scsi"),
            ("smartctl_info", "/dev/sda", "sntl"),
        ]
        assert all("reboot" not in call[1] for call in rec.named("smartctl_info"))

        # Cached: a second /status does not touch smartctl again.
        before = len(rec.named("smartctl_info")), len(rec.named("smartctl_scan"))
        assert client.get("/status").json()["smart"] == body["smart"]
        assert (
            (len(rec.named("smartctl_info")), len(rec.named("smartctl_scan"))) == before == (6, 1)
        )


def test_smart_cache_expires_after_five_minutes(cfg: Config, rec: RecordingRunner) -> None:
    now = [1000.0]
    config = replace(cfg, smart_devices=(SmartDevice("/dev/sda", "sat"),))
    rec.smart_outputs[("/dev/sda", "sat")] = Result(0, json.dumps(SMART_SATA_FAILING))
    cache = status.SmartCache(config, rec, clock=lambda: now[0])
    assert config.smart_cache_seconds == 300
    assert cache.get()[0]["health"] == "FAILED"
    now[0] += 299
    cache.get()
    assert len(rec.named("smartctl_info")) == 1
    assert rec.named("smartctl_scan") == []  # configured devices: no auto-detect
    now[0] += 2
    cache.get()
    assert len(rec.named("smartctl_info")) == 2


def test_smart_survives_a_crashing_runner(cfg: Config) -> None:
    class Exploding(RecordingRunner):
        def smartctl_info(self, device: SmartDevice) -> Result:
            raise RuntimeError("boom")

    config = replace(cfg, smart_devices=(SmartDevice("/dev/sda"),))
    assert status.SmartCache(config, Exploding()).get() == [
        {
            "device": "/dev/sda",
            "model": None,
            "health": "unknown",
            "temp_c": None,
            "power_on_hours": None,
            "percent_used": None,
        }
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("throttled=0x0", {"under_voltage": False, "throttled": False, "raw": "0x0"}),
        ("throttled=0x50000", {"under_voltage": False, "throttled": False, "raw": "0x50000"}),
        ("throttled=0x1", {"under_voltage": True, "throttled": False, "raw": "0x1"}),
        ("throttled=0x4", {"under_voltage": False, "throttled": True, "raw": "0x4"}),
        ("garbage", None),
        ("throttled=zz", None),
        ("", None),
    ],
)
def test_parse_throttled(text: str, expected: dict[str, Any] | None) -> None:
    assert status.parse_throttled(Result(0, text)) == expected


def test_parse_throttled_failure() -> None:
    assert status.parse_throttled(Result(1, "throttled=0x0")) is None


@pytest.mark.parametrize(
    "content",
    [
        "",
        "not json",
        "[]",
        '"x"',
        '{"last_run_at": 5, "last_status": "exploded"}',
        '{"last_status": {"a": 1}}',
        "{" * 100_000,
    ],
)
def test_malformed_status_files_give_nulls(cfg: Config, content: str) -> None:
    cfg.backup_status.parent.mkdir()
    cfg.backup_status.write_text(content)
    assert status.read_status_file(cfg.backup_status) == (None, None)


@pytest.mark.parametrize(
    "stdout", ["", "nope", "[]", "{}", '{"Self": 3}', '{"Self": {"TailscaleIPs": "x"}}']
)
def test_parse_tailscale_garbage(stdout: str) -> None:
    out = status.parse_tailscale(Result(0, stdout))
    assert out["online"] is False
    assert out["ip"] is None


def test_tailscale_stopped_is_offline() -> None:
    stdout = json.dumps({"BackendState": "Stopped", "Self": {"HostName": "pi", "Online": False}})
    assert status.parse_tailscale(Result(0, stdout)) == {
        "online": False,
        "hostname": "pi",
        "ip": None,
    }


def test_containers(client: TestClient, rec: RecordingRunner) -> None:
    rows = [
        {
            "Names": "pivault-worker-1",
            "State": "exited",
            "Status": "Exited (1) 2 hours ago",
            "Image": "pivault-worker",
            "Command": "ignored",
        },
        {
            "Names": "pivault-api-1",
            "State": "running",
            "Status": "Up 3 days",
            "Image": "pivault-api",
        },
    ]
    rec.outputs["docker_ps"] = Result(0, "\n".join(json.dumps(r) for r in rows) + "\ngarbage\n")
    assert client.get("/containers").json() == [
        {
            "name": "pivault-api-1",
            "state": "running",
            "status": "Up 3 days",
            "image": "pivault-api",
        },
        {
            "name": "pivault-worker-1",
            "state": "exited",
            "status": "Exited (1) 2 hours ago",
            "image": "pivault-worker",
        },
    ]
    assert rec.calls == [("docker_ps",)]
