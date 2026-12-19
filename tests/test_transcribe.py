"""Tests for on-demand speech-to-text auto-start and recovery (DECK_TRANSCRIBE_CMD)."""
import asyncio
import socket
import sys

import pytest
from aiohttp import web

from deck import config, server, site
from deck.api import transcribe as stt_api


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
async def client(aiohttp_client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(site, "_state", {"role": "writer", "rev": 0, "since": 0.0, "misses": {}, "last_seen": {}})

    async def idle(app):
        await asyncio.Event().wait()

    monkeypatch.setattr(site, "loop", idle)
    return await aiohttp_client(server.make_app())


def test_split_transcribe_cmd_windows_and_posix(monkeypatch):
    monkeypatch.setattr(config, "WINDOWS", True)
    assert stt_api._split_transcribe_cmd(r'"C:\Program Files\stt\pythonw.exe" "C:\my dir\stt.py" --port 8792') == [
        r"C:\Program Files\stt\pythonw.exe",
        r"C:\my dir\stt.py",
        "--port",
        "8792",
    ]
    monkeypatch.setattr(config, "WINDOWS", False)
    assert stt_api._split_transcribe_cmd("'/opt/stt/bin/python' /opt/stt/server.py --port 8792") == [
        "/opt/stt/bin/python",
        "/opt/stt/server.py",
        "--port",
        "8792",
    ]


async def _start_mock_stt(port: int):
    app = web.Application()

    async def health(_):
        return web.json_response({"ok": True})

    async def models(_):
        return web.json_response({
            "gpu": False, "auto": "mock", "models": [{"id": "mock", "label": "Mock [1M · Streaming]"}],
        })

    app.router.add_get("/health", health)
    app.router.add_get("/models", models)

    async def post_transcribe(request):
        body = await request.read()
        return web.json_response({"text": f"heard {len(body)} bytes"})

    async def ws_handler(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"text": "live ok", "final": True})
        await ws.close()
        return ws

    app.router.add_post("/transcribe", post_transcribe)
    app.router.add_get("/ws", ws_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site_srv = web.TCPSite(runner, "127.0.0.1", port)
    await site_srv.start()
    return runner


async def test_transcribe_routes_auto_boot_stopped_stt_server(client, monkeypatch):
    port = _free_port()
    monkeypatch.setattr(config, "TRANSCRIBE_URL", f"http://127.0.0.1:{port}/transcribe")
    monkeypatch.setattr(config, "TRANSCRIBE_WS_URL", "")
    monkeypatch.setattr(config, "TRANSCRIBE_CMD", f'"{sys.executable}" -c "pass"')
    monkeypatch.setattr(stt_api, "STT_START_POLL", 0.05)
    monkeypatch.setattr(stt_api, "STT_START_WAIT", 3.0)
    monkeypatch.setattr(stt_api, "STT_START_COOLDOWN", 0.0)

    runners: list[web.AppRunner] = []
    spawns = 0
    loop = asyncio.get_running_loop()

    def fake_spawn():
        nonlocal spawns
        spawns += 1
        fut = asyncio.run_coroutine_threadsafe(_start_mock_stt(port), loop)
        runners.append(fut.result(timeout=3.0))
        return True

    monkeypatch.setattr(stt_api, "_spawn_transcribe_cmd", fake_spawn)
    try:
        # 1. Server is stopped -> /api/transcribe/models boots it and returns reachable=True
        r = await client.get("/api/transcribe/models")
        assert r.status == 200
        data = await r.json()
        assert data["reachable"] is True and data["models"][0]["id"] == "mock"
        assert spawns == 1

        # 2. Stop the STT server -> POST /api/transcribe reboots it and transcribes
        await runners.pop().cleanup()
        r = await client.post("/api/transcribe", data=b"12345", headers={"Content-Type": "audio/wav"})
        assert r.status == 200
        assert (await r.json())["text"] == "heard 5 bytes"
        assert spawns == 2

        # 3. Stop the STT server again -> /ws/transcribe reboots it and streams JSON
        await runners.pop().cleanup()
        async with client.ws_connect("/ws/transcribe") as ws:
            msg = await ws.receive_json()
            assert msg == {"text": "live ok", "final": True}
        assert spawns == 3
    finally:
        for rn in runners:
            await rn.cleanup()


async def test_transcribe_up_respects_lock_and_cooldown_on_failure(client, monkeypatch):
    port = _free_port()
    monkeypatch.setattr(config, "TRANSCRIBE_URL", f"http://127.0.0.1:{port}/transcribe")
    monkeypatch.setattr(config, "TRANSCRIBE_WS_URL", "")
    monkeypatch.setattr(config, "TRANSCRIBE_CMD", "fake-stt")
    monkeypatch.setattr(stt_api, "STT_START_POLL", 0.02)
    monkeypatch.setattr(stt_api, "STT_START_WAIT", 0.06)
    monkeypatch.setattr(stt_api, "STT_START_COOLDOWN", 60.0)

    spawns = 0

    def fake_spawn():
        nonlocal spawns
        spawns += 1
        return True

    monkeypatch.setattr(stt_api, "_spawn_transcribe_cmd", fake_spawn)

    # Concurrent calls on a dead command only spawn once and cleanly return 502 / reachable=False
    r1, r2 = await asyncio.gather(
        client.get("/api/transcribe/models"),
        client.post("/api/transcribe", data=b"abc", headers={"Content-Type": "audio/wav"}),
    )
    assert r1.status == 200 and (await r1.json())["reachable"] is False
    assert r2.status == 502
    assert spawns == 1


async def test_transcribe_up_does_not_cooldown_on_fresh_boot_uptime(client, monkeypatch):
    import types

    port = _free_port()
    monkeypatch.setattr(config, "TRANSCRIBE_URL", f"http://127.0.0.1:{port}/transcribe")
    monkeypatch.setattr(config, "TRANSCRIBE_WS_URL", "")
    monkeypatch.setattr(config, "TRANSCRIBE_CMD", "fake-stt")
    monkeypatch.setattr(stt_api, "STT_START_POLL", 0.01)
    monkeypatch.setattr(stt_api, "STT_START_WAIT", 0.03)
    monkeypatch.setattr(stt_api, "STT_START_COOLDOWN", 60.0)
    real_mono = stt_api.time.monotonic
    t0 = real_mono()
    monkeypatch.setattr(stt_api, "time", types.SimpleNamespace(monotonic=lambda: 1.0 + (real_mono() - t0)))
    client.app["sttstate"]["started"] = None

    spawns = 0

    def fake_spawn():
        nonlocal spawns
        spawns += 1
        return True

    monkeypatch.setattr(stt_api, "_spawn_transcribe_cmd", fake_spawn)
    r = await client.get("/api/transcribe/models")
    assert r.status == 200 and (await r.json())["reachable"] is False
    assert spawns == 1
