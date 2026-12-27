import asyncio
import os
import socket
import threading
import time
from typing import Any

from aiohttp import web

from .agents import agent_programs
from .api.app import make_app
from .api.update import restart_windows
from .core import config
from .features import session_restore, skills, tmux

__all__ = ["make_app", "bind", "main"]


def bind(addr: tuple[str, int]) -> socket.socket:
    for _ in range(60):
        try:
            return socket.create_server(addr)
        except OSError:
            time.sleep(0.25)
    return socket.create_server(addr)


async def restart_on_dead_listener(_app: web.Application) -> None:
    def handler(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        loop.default_exception_handler(context)
        if context.get("message") == "Accept failed on a socket":
            loop.set_exception_handler(None)
            restart_windows()
    asyncio.get_running_loop().set_exception_handler(handler)


async def start_skills_pull(_app: web.Application) -> None:
    threading.Thread(target=skills.pull_quietly, name="skills-pull", daemon=True).start()


async def start_restore_sessions(_app: web.Application) -> None:
    def _install_then_restore() -> None:
        if installed := agent_programs.ensure_acp_adapters():
            print(f"installed ACP adapters: {', '.join(installed)}", flush=True)
        if reopened := session_restore.restore_open_sessions():
            print(f"reopened {len(reopened)} session(s): {', '.join(reopened)}", flush=True)

    missing = await asyncio.to_thread(agent_programs.missing_acp_packages)
    if missing and await asyncio.to_thread(agent_programs.find_binary, "npm"):
        print(f"installing ACP adapters before restoring sessions: {', '.join(b for b, _ in missing)}", flush=True)
        threading.Thread(target=_install_then_restore, name="acp-install-restore", daemon=True).start()
        return
    reopened = await asyncio.to_thread(session_restore.restore_open_sessions)
    if reopened:
        print(f"reopened {len(reopened)} session(s): {', '.join(reopened)}", flush=True)


def main() -> None:
    tmux.start_server()
    socks = [bind((config.HOST, config.PORT)), bind(("127.0.0.1", config.TUNNEL_PORT))]
    app = make_app()
    app.on_startup.insert(0, start_restore_sessions)
    if os.environ.get("DECK_SUPERVISED"):
        app.on_startup.append(start_skills_pull)
    if config.WINDOWS:
        app.on_startup.append(restart_on_dead_listener)
    web.run_app(app, sock=socks, shutdown_timeout=2)


if __name__ == "__main__":
    main()
