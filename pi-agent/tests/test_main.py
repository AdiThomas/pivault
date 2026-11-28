"""Startup: socket-only listening, socket permissions, TCP refused outside fake mode."""

from __future__ import annotations

import os
import socket
import stat
import threading
import time
from pathlib import Path

import httpx
import psutil
import pytest
import uvicorn
from conftest import RecordingRunner

from pivault_agent import __main__ as main_module
from pivault_agent.__main__ import (
    Listen,
    bind_unix_socket,
    main,
    parse_args,
    resolve,
    serve,
    uvicorn_config,
)
from pivault_agent.app import create_app
from pivault_agent.config import Config, ConfigError

needs_unix = pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="no Unix sockets")


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    # Point at an empty config so a real /etc/pivault/agent.toml can never leak into tests.
    empty = tmp_path / "agent.toml"
    empty.write_text("")
    return {"PIVAULT_AGENT_CONFIG": str(empty), **extra}


def test_default_is_the_unix_socket(tmp_path: Path) -> None:
    config, listen = resolve(parse_args([]), _env(tmp_path))
    assert listen == Listen(socket_path=Path("/run/pivault-agent/agent.sock"))
    assert config.fake is False
    assert config.socket_gid is None


def test_socket_env_and_gid(tmp_path: Path) -> None:
    env = _env(tmp_path, PIVAULT_AGENT_SOCKET="/tmp/x/agent.sock", PIVAULT_AGENT_SOCKET_GID="993")  # noqa: S108
    config, listen = resolve(parse_args([]), env)
    assert listen.socket_path == Path("/tmp/x/agent.sock")  # noqa: S108
    assert listen.port is None
    assert config.socket_gid == 993


@pytest.mark.parametrize("fake", [None, "0", "", "no", "false"])
def test_tcp_refused_outside_fake_mode(tmp_path: Path, fake: str | None) -> None:
    env = _env(tmp_path) if fake is None else _env(tmp_path, PIVAULT_AGENT_FAKE=fake)
    with pytest.raises(ConfigError, match="only allowed in fake mode"):
        resolve(parse_args(["--port", "8099"]), env)


def test_main_exits_nonzero_for_tcp_outside_fake_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def never(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the server must not start")

    monkeypatch.setattr(main_module, "serve", never)
    monkeypatch.setattr(os, "environ", _env(tmp_path))
    assert main(["--port", "8099"]) == 2
    assert "only allowed in fake mode" in capsys.readouterr().err


def test_serve_itself_refuses_tcp_outside_fake_mode(cfg: Config) -> None:
    with pytest.raises(ConfigError, match="fake mode"):
        serve(cfg, Listen(port=8099))


def test_tcp_allowed_in_fake_mode_on_loopback_only(tmp_path: Path) -> None:
    config, listen = resolve(parse_args(["--port", "8099"]), _env(tmp_path, PIVAULT_AGENT_FAKE="1"))
    assert config.fake is True
    assert listen == Listen(port=8099)
    assert main_module.FAKE_TCP_HOST == "127.0.0.1"
    with pytest.raises(ConfigError):
        resolve(parse_args(["--port", "0"]), _env(tmp_path, PIVAULT_AGENT_FAKE="1"))


def test_there_is_no_host_option() -> None:
    with pytest.raises(SystemExit):
        parse_args(["--host", "0.0.0.0"])  # noqa: S104


@needs_unix
def test_socket_permissions(tmp_path: Path) -> None:
    path = tmp_path / "run" / "agent.sock"
    gid = os.getgid()
    old_umask = os.umask(0)  # even with the most permissive umask the socket must be 0660
    try:
        sock = bind_unix_socket(path, gid)
    finally:
        os.umask(old_umask)
    try:
        info = path.stat()
        assert stat.S_ISSOCK(info.st_mode)
        assert stat.S_IMODE(info.st_mode) == 0o660
        assert info.st_gid == gid
        assert info.st_uid == os.geteuid()
    finally:
        sock.close()
    # A stale socket is replaced; with no gid the mode is still 0660.
    sock = bind_unix_socket(path, None)
    try:
        assert stat.S_IMODE(path.stat().st_mode) == 0o660
    finally:
        sock.close()


@needs_unix
def test_refuses_to_replace_a_non_socket(tmp_path: Path) -> None:
    path = tmp_path / "agent.sock"
    path.write_text("precious")
    with pytest.raises(ConfigError, match="not a socket"):
        bind_unix_socket(path, None)
    assert path.read_text() == "precious"


@needs_unix
def test_real_server_over_unix_socket(cfg: Config, rec: RecordingRunner) -> None:
    """Start the real uvicorn server on a temp Unix socket and talk to it with httpx."""
    sock = bind_unix_socket(cfg.socket_path, os.getgid())
    server = uvicorn.Server(uvicorn_config(create_app(cfg, rec), log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline, "server did not start"
            time.sleep(0.02)

        # The process listens on no TCP port at all.
        listening = [
            c for c in psutil.Process().net_connections(kind="inet") if c.status == "LISTEN"
        ]
        assert listening == []
        assert stat.S_IMODE(cfg.socket_path.stat().st_mode) == 0o660

        transport = httpx.HTTPTransport(uds=str(cfg.socket_path))
        with httpx.Client(transport=transport, base_url="http://agent", timeout=10) as client:
            status = client.get("/status")
            assert status.status_code == 200
            assert status.json()["job"] == {"running": None, "started_at": None}
            assert "server" not in status.headers

            ok = client.post("/actions/restart_container", json={"target": "pivault-redis-1"})
            assert ok.json() == {"accepted": True, "detail": "restarted pivault-redis-1"}
            bad = client.post("/actions/restart_container", json={"target": "pivault-redis-1;id"})
            assert bad.status_code == 422
            assert client.post("/actions/nope").status_code == 404
            big = client.post("/actions/reboot", content=b"x" * 5000)
            assert big.status_code == 413
            assert client.get("/logs/pivault-api-1?lines=9999").status_code == 200
            assert client.get("/docs").status_code == 404
        assert rec.mutating_calls == [("docker_restart", "pivault-redis-1")]
        assert rec.named("docker_logs") == [("docker_logs", "pivault-api-1", 500)]
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()
    assert not thread.is_alive()


@needs_unix
def test_socket_directory_is_traversable_for_the_group(tmp_path: Path) -> None:
    """The API container (non-root, socket group only) must be able to reach the socket."""
    path = tmp_path / "fresh" / "agent.sock"
    old_umask = os.umask(0o077)  # systemd's default umask for services is 0022; be stricter
    try:
        sock = bind_unix_socket(path, None)
    finally:
        os.umask(old_umask)
    try:
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o755
    finally:
        sock.close()


def test_uvicorn_config_is_hardened_and_tcp_is_loopback_only(cfg: Config) -> None:
    app = create_app(cfg, RecordingRunner())
    unix = uvicorn_config(app)
    assert unix.server_header is False
    assert unix.proxy_headers is False
    assert unix.limit_concurrency == 32
    tcp = uvicorn_config(app, port=8099)
    assert (tcp.host, tcp.port) == ("127.0.0.1", 8099)


def test_serve_uses_the_shared_uvicorn_config(cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[uvicorn.Config] = []

    class StubServer:
        def __init__(self, config: uvicorn.Config) -> None:
            seen.append(config)

        def run(self, sockets: list[socket.socket] | None = None) -> None:
            assert sockets is not None and len(sockets) == 1

    monkeypatch.setattr(main_module.uvicorn, "Server", StubServer)
    serve(cfg, Listen(socket_path=cfg.socket_path))
    assert len(seen) == 1 and seen[0].server_header is False
    assert not cfg.socket_path.exists()  # removed again on exit
