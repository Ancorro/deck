import asyncio
import os
import time
from typing import Any
from urllib.parse import quote, urlsplit

import aiohttp
from aiohttp import web

from ..agents import agent_catalog
from ..core import config
from ..hosts import host_list

URL = os.environ.get("DECK_NTFY", "").strip()
POLL = 10
WORKED = 20
WORDS = {"your_turn": "your turn", "needs_you": "needs you"}


def changes(seen: dict[str, tuple[str, float]], sessions: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    first = not seen
    out: list[dict[str, Any]] = []
    for s in sessions:
        if s["type"] not in agent_catalog.AGENTS:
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
                hosts = await loop.run_in_executor(None, host_list.hosts)
                empty: dict[str, Any] = {}
                me = next((h for h in hosts["hosts"] if h["current"]), empty)
                host_name = str(me.get("name") or config.HOST_NAME)
                click = me.get("url") or (f"deck://open?key={me['iroh']}&name={quote(host_name)}" if me.get("iroh") else None)
                for s in changes(seen, live, time.time()):
                    async with http.post(base, json=message(s, host_name, click)) as r:
                        await r.read()
            except (OSError, aiohttp.ClientError, TimeoutError, ValueError, RuntimeError) as e:
                print(f"alerts: {e!r}", flush=True)
            await asyncio.sleep(POLL)
