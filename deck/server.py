"""Deck's web server: `python -m deck.server` serves the API (deck/api) on this host's port and the tunnel's."""
import asyncio
import os
import socket
import threading
import time
from typing import Any

from aiohttp import web

from . import config, sessions, skills
from .api.app import make_app
from .api.host import restart_windows

__all__ = ["make_app", "bind", "main"]


def bind(addr: tuple[str, int]) -> socket.socket:
    """A listening socket, retried for a while: after an update the old server may still be letting go of it."""
    for _ in range(60):
        try:
            return socket.create_server(addr)
        except OSError:
            time.sleep(0.25)
    return socket.create_server(addr)


async def restart_on_dead_listener(_app: web.Application) -> None:
    """Windows' asyncio closes a listening socket on WinError 64; restart instead of answering nothing."""
    def handler(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        loop.default_exception_handler(context)
        if context.get("message") == "Accept failed on a socket":
            loop.set_exception_handler(None)
            restart_windows()
    asyncio.get_running_loop().set_exception_handler(handler)


async def start_skills_pull(_app: web.Application) -> None:
    threading.Thread(target=skills.pull_quietly, name="skills-pull", daemon=True).start()


def main() -> None:
    sessions.start_tmux()
    socks = [bind((config.HOST, config.PORT)), bind(("127.0.0.1", config.TUNNEL_PORT))]
    app = make_app()
    if os.environ.get("DECK_SUPERVISED"):
        app.on_startup.append(start_skills_pull)
    if config.WINDOWS:
        app.on_startup.append(restart_on_dead_listener)
    web.run_app(app, sock=socks, shutdown_timeout=2)


if __name__ == "__main__":
    main()
