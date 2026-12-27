"""The longest list of an agent's models that any Deck host can load."""
import asyncio
import time
from typing import Any

import aiohttp

from ..agents import agent_catalog, agent_models
from ..core import auth
from . import host_list, site


async def agent_models_payload(kind: str, peer_http: Any, *, here: bool = False) -> tuple[dict[str, Any], int]:
    if kind not in agent_catalog.AGENTS:
        return {"error": f"unknown agent: {kind}"}, 400
    if here or not auth.host_key():
        res = await agent_models.local_models(kind)
        return ({"data": res}, 200) if res is not None else ({"error": f"Could not load {kind} models on this host"}, 503)
    agent_models.load_model_cache()
    hit = agent_models.model_cache.get(kind)
    if hit and time.time() - hit[0] < agent_models.MODELS_TTL:
        return {"data": hit[1], "host": hit[2]}, 200

    async def ask(name: str) -> list[dict[str, Any]] | None:
        h = site.host_of(name)
        if not h:
            return None
        if h.get("current"):
            return await agent_models.local_models(kind)
        try:
            async with peer_http.get(host_list.peer_url(h, f"/api/models/{kind}?here=1"), headers=auth.host_headers(),
                                     allow_redirects=False, timeout=aiohttp.ClientTimeout(total=40, sock_connect=3)) as r:
                return (await r.json()).get("data") or None if r.status == 200 else None
        except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
            return None

    names = site.order()
    got = [(len(r), -i, name, r) for i, (name, r) in enumerate(zip(names, await asyncio.gather(*map(ask, names)))) if r]
    if not got:
        if hit and hit[1]:
            return {"data": hit[1], "host": hit[2], "stale": True}, 200
        return {"error": f"Could not load {kind} models on any host"}, 503
    _, _, name, result = max(got, key=lambda g: g[:2])
    agent_models.model_cache[kind] = (time.time(), result, name)
    await asyncio.to_thread(agent_models.save_model_cache)
    return {"data": result, "host": name}, 200
