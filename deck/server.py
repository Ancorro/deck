import asyncio
import os
import socket
import threading
import time
from typing import Any

from aiohttp import web

from .agents import agent_programs
from .api import mirror
from .api.app import make_app
from .api.update import restart_windows
from .core import config
from .features import session_restore, skills, tmux
from .hosts import links

__all__ = ["make_app", "bind", "main"]


def _resolve_self_mirror_port() -> int:
    raw = os.environ.get("DECK_SELF_MIRROR_PORT")
    if raw is not None and raw.strip() != "":
        try:
            port = int(raw.strip())
        except ValueError:
            return 0
        return port if 0 <= port <= 65535 else 0
    return links.preferred_port(links.iroh_id()) or 0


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


async def start_directory(app: web.Application) -> None:
    if os.environ.get("DECK_SITE_DIRECTORY", "1") != "1":
        return
    # A separate loopback listener exposes only the directory, never Deck's API.
    index = web.Application()
    index["peer_http"] = app["peer_http"]
    index["self_mirror_port"] = app["self_mirror_port"]
    index.router.add_get("/", mirror.shortcut)
    runner = web.AppRunner(index)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 80).start()
    except OSError as exc:
        await runner.cleanup()
        print(f"deck.localhost unavailable ({exc}), use /mirror/ instead", flush=True)
        return
    app["directory_runner"] = runner


async def stop_directory(app: web.Application) -> None:
    if runner := app.get("directory_runner"):
        await runner.cleanup()


def main() -> None:
    tmux.start_server()
    socks = [bind((config.HOST, config.PORT)), bind(("127.0.0.1", config.TUNNEL_PORT))]
    self_mirror_port = _resolve_self_mirror_port()
    if self_mirror_port and self_mirror_port not in (config.PORT, config.TUNNEL_PORT):
        try:
            socks.append(socket.create_server(("127.0.0.1", self_mirror_port)))
        except OSError as e:
            print(f"mirror: self-mirror port {self_mirror_port} unavailable ({e})", flush=True)
            self_mirror_port = 0
    else:
        self_mirror_port = 0
    app = make_app(self_mirror_port=self_mirror_port)
    app.on_startup.append(start_directory)
    app.on_shutdown.append(stop_directory)
    app.on_startup.insert(0, start_restore_sessions)
    if os.environ.get("DECK_SUPERVISED"):
        app.on_startup.append(start_skills_pull)
    if config.WINDOWS:
        app.on_startup.append(restart_on_dead_listener)
    web.run_app(app, sock=socks, shutdown_timeout=2)


if __name__ == "__main__":
    main()
