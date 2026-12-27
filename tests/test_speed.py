"""Speed limits for the server. A slow host must not slow this one down."""
import asyncio
import statistics
import time

import pytest
from aiohttp import web

from deck import server
from deck.core import config
from deck.hosts import host_list, site

MAX_ANSWER_S = 0.1
MAX_FORWARD_S = 0.1


@pytest.fixture
async def client(aiohttp_client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(site, "_state", {"role": "writer", "rev": 0, "since": 0.0, "misses": {}, "last_seen": {}})

    async def idle(app):
        await asyncio.Event().wait()
    monkeypatch.setattr(site, "loop", idle)
    return await aiohttp_client(server.make_app())


async def _median(call, times=9):
    took = []
    for _ in range(times):
        t0 = time.perf_counter()
        await call()
        took.append(time.perf_counter() - t0)
    return statistics.median(took)


@pytest.mark.parametrize("path", ["/api/site", "/api/hosts", "/api/settings", "/api/sessions/all"])
async def test_the_calls_a_page_repeats_answer_quickly(client, path):
    async def call():
        async with client.get(path) as r:
            assert r.status == 200
            await r.read()
    await call()
    took = await _median(call)
    assert took < MAX_ANSWER_S, f"{path} took {took * 1000:.0f} ms, limit {MAX_ANSWER_S * 1000:.0f} ms"


async def test_a_chat_message_to_another_host_is_forwarded_quickly(client, aiohttp_server, monkeypatch):
    async def echo(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for m in ws:
            await ws.send_str(m.data)
        return ws

    app = web.Application()
    app.router.add_get("/{tail:.*}", echo)
    far = await aiohttp_server(app)
    peer = {"name": "far", "url": str(far.make_url("")).rstrip("/"), "current": False}
    monkeypatch.setattr(host_list, "peers", lambda: [peer])
    async with client.ws_connect("/peer/far/ws/deck-x?mode=chat") as ws:
        async def call():
            await ws.send_str("hello")
            assert await ws.receive_str(timeout=5) == "hello"
        await call()
        took = await _median(call)
    assert took < MAX_FORWARD_S, f"forwarding took {took * 1000:.0f} ms, limit {MAX_FORWARD_S * 1000:.0f} ms"
