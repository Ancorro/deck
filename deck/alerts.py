"""Phone alerts: when an agent session stops after working a while (your turn or needs you), post to ntfy."""
import asyncio
import logging
import os
import time
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

from . import agents, config, settings

URL = os.environ.get("DECK_NTFY", "").strip()
POLL = 10  # seconds between looks at the sessions
WORKED = 20  # seconds of work before its end is worth a ping (skips quick blips)
WORDS = {"your_turn": "your turn", "needs_you": "needs you"}
log = logging.getLogger(__name__)


def changes(seen: dict[str, tuple[str, float]], sessions: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """Agent sessions that just went waiting, updating seen ({name: (state, since)}). The first look only records."""
    first = not seen
    out: list[dict[str, Any]] = []
    for s in sessions:
        if s["type"] not in agents.AGENTS:
            continue
        state, (prev, since) = str(s["state"]), seen.get(str(s["name"]), ("", now))
        if state != prev:
            seen[str(s["name"])] = (state, now)
            if not first and state in WORDS and prev == "working" and now - since >= WORKED:
                out.append(s)
    for name in set(seen) - {str(s["name"]) for s in sessions}:
        del seen[name]
    return out


def message(s: dict[str, Any], host: str, click: str | None) -> dict[str, Any]:
    """The ntfy JSON publish body for session s."""
    parts = urlsplit(URL)
    body: dict[str, Any] = {
        "topic": parts.path.strip("/"),
        "title": f"{s.get('title') or s['label']}: {WORDS[s['state']]}",
        "message": f"{s['label']} on {host}",
        "tags": ["white_check_mark"],
        "priority": 3,
    }
    if click:
        body["click"] = click
    return body


async def watch(app: web.Application) -> None:
    """Runs for the server's life (started in make_app) when DECK_NTFY is set."""
    if not URL:
        return
    loop = asyncio.get_running_loop()
    seen: dict[str, tuple[str, float]] = {}
    parts = urlsplit(URL)
    base = f"{parts.scheme}://{parts.netloc}/"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as http:
        while True:
            try:
                live = list(app["livestate"]["sessions"])
                hosts = await loop.run_in_executor(None, settings.hosts)
                empty: dict[str, Any] = {}
                me = next((h for h in hosts["hosts"] if h["current"]), empty)
                for s in changes(seen, live, time.time()):
                    async with http.post(base, json=message(s, str(me.get("name") or config.HOST_NAME), me.get("url"))) as r:
                        await r.read()
            except (OSError, aiohttp.ClientError, TimeoutError, ValueError, RuntimeError):
                log.exception("phone alert")
            await asyncio.sleep(POLL)
