import asyncio
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

from aiohttp import web

from ..agents import agent_programs
from ..core import config

"""Update this host to the newest Deck and restart it."""

LAUNCHD_LABEL = "dev.deck.server"
_running_commit: str | None = None


def running_commit() -> str:
    global _running_commit
    if _running_commit is None:
        try:
            r = subprocess.run(["git", "-C", str(config.REPO), "rev-parse", "--short", "HEAD"], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=5, **config.OWN_CONSOLE)
            _running_commit = r.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            _running_commit = ""
    return _running_commit


async def update_deck(_request: web.Request) -> web.Response:
    async def git(*args: str) -> tuple[int | None, str]:
        p = await asyncio.create_subprocess_exec("git", "-C", str(config.REPO), *args, stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.STDOUT, **config.OWN_CONSOLE)
        out = (await p.communicate())[0].decode("utf-8", "replace").strip()
        return p.returncode, out

    old = _running_commit if _running_commit is not None else (await git("rev-parse", "--short", "HEAD"))[1]
    code, out = await git("pull", "--ff-only", "-q")
    if code:
        return web.json_response({"error": out or "git pull failed"}, status=500)
    new = (await git("rev-parse", "--short", "HEAD"))[1]
    body: dict[str, Any] = {"host": config.HOST_NAME, "old": old, "new": new, "restarting": new != old}
    if new != old:
        asyncio.get_running_loop().call_later(0.5, restart_windows if config.WINDOWS else restart_unix)
    elif installing := await asyncio.to_thread(agent_programs.ensure_acp_adapters_bg):
        body["installing_acp"] = installing
    return web.json_response(body)


def restart_unix() -> None:
    if os.environ.get("XPC_SERVICE_NAME") == LAUNCHD_LABEL:
        signal.raise_signal(signal.SIGINT)
    elif sys.platform != "win32" and shutil.which("systemctl"):
        subprocess.Popen(["systemctl", "--user", "restart", "deck"])


def restart_windows() -> None:
    if not os.environ.get("DECK_SUPERVISED"):
        uv = config.REPO.parent / "uv.exe"
        log_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "deck"
        log_dir.mkdir(parents=True, exist_ok=True)
        with open(log_dir / "server.log", "a", encoding="utf-8") as log:
            subprocess.Popen([str(uv) if uv.exists() else "uv", "run", "--no-project", "--python", "3.12", "--with",
                              "aiohttp", "--with", "qrcode", "--with", "pywinpty", "python", "-m", "deck.server"],
                             cwd=config.REPO, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             creationflags=config.NEW_GROUP)
    signal.raise_signal(signal.SIGINT)


def routes() -> list[web.AbstractRouteDef]:
    return [
        web.post("/api/update", update_deck),
    ]
