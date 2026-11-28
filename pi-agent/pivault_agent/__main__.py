"""Entry point: `python -m pivault_agent`.

Listens on a Unix socket only. A TCP port (loopback) exists solely for fake mode, for
development on machines where Unix sockets are awkward; it is refused in real mode.
"""

from __future__ import annotations

import argparse
import logging
import os
import socket
import stat
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import uvicorn
from starlette.types import ASGIApp

from .app import create_app
from .config import Config, ConfigError, load_config

log = logging.getLogger("pivault_agent")

FAKE_TCP_HOST = "127.0.0.1"


@dataclass(frozen=True)
class Listen:
    """Where to listen: exactly one of a Unix socket path or (fake mode only) a loopback port."""

    socket_path: Path | None = None
    port: int | None = None


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="pivault-agent", description=__doc__)
    parser.add_argument("--config", type=Path, help="TOML config (default /etc/pivault/agent.toml)")
    parser.add_argument("--socket", type=Path, help="Unix socket path")
    parser.add_argument(
        "--port",
        type=int,
        help=f"listen on {FAKE_TCP_HOST}:PORT instead of a socket; "
        "only allowed with PIVAULT_AGENT_FAKE=1",
    )
    return parser.parse_args(argv)


def resolve(args: argparse.Namespace, env: Mapping[str, str]) -> tuple[Config, Listen]:
    """Turn arguments + environment into a config and a listen plan, or raise ConfigError."""
    config = load_config(env, args.config)
    if args.socket is not None:
        config = replace(config, socket_path=args.socket)
    if args.port is None:
        return config, Listen(socket_path=config.socket_path)
    if not config.fake:
        raise ConfigError(
            "--port is only allowed in fake mode (PIVAULT_AGENT_FAKE=1); "
            "the real agent listens on a Unix socket only"
        )
    if args.socket is not None:
        raise ConfigError("--port and --socket are mutually exclusive")
    if not 1 <= args.port <= 65535:
        raise ConfigError("--port: out of range")
    return config, Listen(port=args.port)


def bind_unix_socket(path: Path, gid: int | None) -> socket.socket:
    """Bind the control socket: 0660, owner root, group `gid` if given.

    The socket is created 0600 (umask) and only widened to 0660 after the group is set, so
    there is no window in which it is reachable by anyone else.
    """
    if not hasattr(socket, "AF_UNIX"):
        raise ConfigError("Unix sockets are not available on this platform; use fake mode + --port")
    # The directory must stay traversable for the socket's group (the API container joins it by
    # number and has the directory bind-mounted). Access control is the socket's own 0660 mode.
    old_umask = os.umask(0o022)
    try:
        path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    finally:
        os.umask(old_umask)
    try:
        if stat.S_ISSOCK(path.lstat().st_mode):
            path.unlink()  # stale socket from a previous run
        else:
            raise ConfigError(f"{path} exists and is not a socket")
    except FileNotFoundError:
        pass
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old_umask = os.umask(0o177)
    try:
        sock.bind(str(path))
    except OSError:
        sock.close()
        raise
    finally:
        os.umask(old_umask)
    if gid is not None:
        os.chown(path, os.geteuid(), gid)
    os.chmod(path, 0o660)
    return sock


def uvicorn_config(
    app: ASGIApp, *, port: int | None = None, log_level: str = "info"
) -> uvicorn.Config:
    """The one uvicorn configuration used for every way of serving the app (tests use it too).

    No `Server:` header, short keep-alive, bounded concurrency, no proxy-header trust.
    `port` binds 127.0.0.1 and is only ever passed in fake mode.
    """
    extra: dict[str, Any] = {} if port is None else {"host": FAKE_TCP_HOST, "port": port}
    return uvicorn.Config(
        app,
        log_level=log_level,
        server_header=False,
        date_header=True,
        proxy_headers=False,
        timeout_keep_alive=5,
        limit_concurrency=32,
        **extra,
    )


def serve(config: Config, listen: Listen) -> None:
    app = create_app(config)
    if listen.port is not None:
        if not config.fake:  # belt and braces: resolve() already refused this
            raise ConfigError("TCP is only available in fake mode")
        log.warning("FAKE MODE: listening on http://%s:%d", FAKE_TCP_HOST, listen.port)
        uvicorn.Server(uvicorn_config(app, port=listen.port)).run()
        return
    if listen.socket_path is None:
        raise ConfigError("no socket path")
    sock = bind_unix_socket(listen.socket_path, config.socket_gid)
    log.info("listening on unix:%s%s", listen.socket_path, " (FAKE MODE)" if config.fake else "")
    try:
        uvicorn.Server(uvicorn_config(app)).run(sockets=[sock])
    finally:
        sock.close()
        listen.socket_path.unlink(missing_ok=True)


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        config, listen = resolve(parse_args(argv), os.environ)
        if not config.fake and hasattr(os, "geteuid") and os.geteuid() != 0:
            log.warning("not running as root: most actions will fail")
        if listen.socket_path is not None and config.socket_gid is None:
            log.warning(
                "PIVAULT_AGENT_SOCKET_GID is not set: the socket is root-only and the API "
                "container will not be able to connect"
            )
        serve(config, listen)
    except ConfigError as exc:
        print(f"pivault-agent: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
