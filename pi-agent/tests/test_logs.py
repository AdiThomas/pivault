"""GET /logs/{name}: allowlist, clamping, truncation."""

from __future__ import annotations

import pytest
from conftest import RecordingRunner, SpawnLog
from fastapi.testclient import TestClient

from pivault_agent.app import create_app
from pivault_agent.config import Config
from pivault_agent.model import Result


@pytest.mark.parametrize(
    "name",
    [
        "pivault-api-2",
        "pivault-api-1;id",
        "pivault-api-1 --help",
        "--help",
        "..",
        "%2e%2e",
        "..%2f..%2fetc%2fpasswd",
        "etc%2fpasswd",
        "pivault-api-1%0a",
        "pivault-api-%EF%BC%91",  # fullwidth digit one
        "BACKUP",
        "backup.log",
        "syslog",
        "x" * 10_000,
    ],
)
def test_logs_reject_non_allowlisted_names(
    client: TestClient, rec: RecordingRunner, name: str
) -> None:
    response = client.get(f"/logs/{name}")
    assert response.status_code == 404
    assert rec.calls == []


def test_logs_path_traversal_never_reaches_a_file(client: TestClient, rec: RecordingRunner) -> None:
    assert client.get("/logs/../../etc/passwd").status_code == 404
    assert client.get("/logs/backup/../../../etc/passwd").status_code == 404
    assert rec.calls == []


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("", 100),
        ("?lines=1", 1),
        ("?lines=500", 500),
        ("?lines=0", 1),
        ("?lines=-10", 1),
        ("?lines=501", 500),
        ("?lines=999999999999", 500),
    ],
)
def test_lines_are_clamped(
    client: TestClient, rec: RecordingRunner, query: str, expected: int
) -> None:
    assert client.get(f"/logs/pivault-api-1{query}").status_code == 200
    assert client.get(f"/logs/agent{query}").status_code == 200
    assert rec.calls == [("docker_logs", "pivault-api-1", expected), ("journal_tail", expected)]


@pytest.mark.parametrize("value", ["abc", "10;id", "1e3", "", "5 --since 1h"])
def test_non_integer_lines_rejected(client: TestClient, rec: RecordingRunner, value: str) -> None:
    response = client.get("/logs/pivault-api-1", params={"lines": value})
    assert response.status_code == 422
    assert response.json() == {"detail": "invalid request"}
    assert rec.calls == []


def test_container_logs_shape_and_truncation(client: TestClient, rec: RecordingRunner) -> None:
    rec.outputs["docker_logs"] = Result(0, "first\n" + "y" * 5000 + "\nlast\n")
    response = client.get("/logs/pivault-api-1?lines=2")
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "pivault-api-1"
    assert body["lines"] == ["y" * 2000, "last"]


def test_output_is_capped_even_if_the_tool_returns_more(
    client: TestClient, rec: RecordingRunner
) -> None:
    rec.outputs["docker_logs"] = Result(0, "".join(f"line {i}\n" for i in range(2000)))
    lines = client.get("/logs/pivault-api-1?lines=100000").json()["lines"]
    assert len(lines) == 500
    assert lines[-1] == "line 1999"


def test_file_logs(client: TestClient, cfg: Config, rec: RecordingRunner) -> None:
    assert client.get("/logs/backup").json() == {"name": "backup", "lines": []}  # missing file
    cfg.backup_log.write_text("".join(f"b{i}\n" for i in range(700)))
    cfg.snapraid_log.write_text("s1\n" + "z" * 3000 + "\n")
    assert client.get("/logs/backup?lines=3").json()["lines"] == ["b697", "b698", "b699"]
    assert len(client.get("/logs/backup?lines=9999").json()["lines"]) == 500
    assert client.get("/logs/snapraid").json()["lines"] == ["s1", "z" * 2000]
    assert rec.calls == []  # file tails never spawn anything


def test_huge_log_file_is_tailed_not_slurped(client: TestClient, cfg: Config) -> None:
    with cfg.backup_log.open("w") as fh:
        for i in range(60_000):
            fh.write(f"{i:06d} " + "p" * 40 + "\n")
    lines = client.get("/logs/backup?lines=2").json()["lines"]
    assert [line[:6] for line in lines] == ["059998", "059999"]


def test_log_argv_with_real_runner(cfg: Config, spawn: SpawnLog) -> None:
    with TestClient(create_app(cfg)) as client:
        assert client.get("/logs/pivault-caddy-1?lines=42").status_code == 200
        assert client.get("/logs/agent?lines=7000").status_code == 200
        assert client.get("/logs/pivault-caddy-1;id").status_code == 404
    assert spawn.all == [
        ["/usr/bin/docker", "logs", "--tail", "42", "pivault-caddy-1"],
        ["/usr/bin/journalctl", "-u", "pivault-agent", "-n", "500", "--no-pager"],
    ]
