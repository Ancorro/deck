import asyncio
import json
import os
import sys

import pytest

from deck import server
from deck.api import assets, identity
from deck.api import screen as screen_api
from deck.core import config
from deck.features import buttons, screen, sessions
from deck.hosts import host_list


@pytest.fixture
async def client(aiohttp_client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setenv("DECK_ORIGINS", "https://good.example")
    return await aiohttp_client(server.make_app())


async def test_foreign_origin_rejected(client):
    r = await client.post("/api/buttons", json={"label": "x", "type": "claude"}, headers={"Origin": "https://evil.example"})
    assert r.status == 403
    r = await client.get("/ws/anything", headers={"Origin": "https://evil.example"})
    assert r.status == 403


async def test_unknown_host_rejected(client):
    assert (await client.get("/api/settings", headers={"Host": "evil.example:8787"})).status == 403
    for host in ("127.0.0.1:8787", "localhost", "[::1]:8787", "good.example", "pc.tail1.ts.net"):
        assert (await client.get("/api/settings", headers={"Host": host})).status == 200, host


async def test_peer_vnc_is_websocket_only_and_other_paths_stay_closed(client, monkeypatch):
    monkeypatch.setattr(host_list, "hosts", lambda: {"hosts": [{"name": "desk", "url": "https://desk.example", "current": False}]})
    assert (await client.get("/peer/desk/vnc/websockify")).status == 404
    assert (await client.get("/peer/desk/static/app/14-start.js")).status == 404


async def test_screen_over_iroh_shows_only_when_deck_serves_the_bridge(client, monkeypatch, tmp_path):
    vnc = tmp_path / "vnc.json"
    monkeypatch.setattr(config, "VNC_FILE", str(vnc))
    assert (await (await client.get("/api/screen")).json())["enabled"] is False
    vnc.write_text('{"password": "p", "path": "/vnc/websockify"}')
    assert (await (await client.get("/api/screen")).json())["enabled"] is True
    monkeypatch.setattr(identity, "via_tunnel", lambda r: True)
    monkeypatch.setattr(identity, "is_local", lambda r: True)
    assert (await (await client.get("/api/screen")).json())["enabled"] is False
    vnc.write_text('{"password": "p", "path": "/vnc/websockify", "bridge": "127.0.0.1:6080"}')
    assert (await (await client.get("/api/screen")).json())["enabled"] is True
    assert (await client.get("/vnc/websockify")).status == 404


async def test_hosts_carry_this_hosts_iroh_key(client, monkeypatch, tmp_path):
    from deck.hosts import links
    inv = tmp_path / "inventory.toml"
    inv.write_text('[hosts.desk]\ndeck_url = "https://desk.example"\n')
    monkeypatch.setattr(config, "INVENTORY", str(inv))
    monkeypatch.setattr(config, "HOST_NAME", "desk")
    monkeypatch.setattr(links, "iroh_id", lambda: "K1")
    assert (await (await client.get("/api/hosts")).json())["hosts"][0]["iroh"] == "K1"


async def test_a_run_passes_its_one_off_argument(client, monkeypatch):
    seen = []
    monkeypatch.setattr(buttons, "load_buttons", lambda: [buttons.clean_button({"id": "cu", "label": "cu", "type": "shell", "text": 'go "$1"'})])
    monkeypatch.setattr(sessions, "start_run", lambda b: seen.append(b) or "s1")
    r = await client.post("/api/run/cu", json={"arg": "open notepad"})
    assert r.status == 200 and seen[0]["args"] == ["open notepad"] and seen[0]["text"] == 'go "$1"'


async def test_a_run_passes_each_field_as_its_own_argument(client, monkeypatch):
    seen = []
    key = {"id": "xv", "label": "xv", "type": "shell", "text": 'dl "$1" "$2"', "fields": "Link, Size in MB"}
    monkeypatch.setattr(buttons, "load_buttons", lambda: [buttons.clean_button(key)])
    monkeypatch.setattr(sessions, "start_run", lambda b: seen.append(b) or "s1")
    r = await client.post("/api/run/xv", json={"args": ["https://x.com/a/status/1", " 8 "], "arg": "https://x.com/a/status/1"})
    assert r.status == 200 and seen[0]["args"] == ["https://x.com/a/status/1", "8"]
    assert seen[0]["fields"] == ["Link", "Size in MB"]


async def test_phone_screen_detaches_without_a_streaming_page(client, monkeypatch):
    calls = []
    monkeypatch.setattr(screen, "phone_screen", lambda action="status", w=0, h=0: calls.append(action) or {"on": action == "on"})
    monkeypatch.setattr(screen_api, "PHONE_IDLE", -1)
    app = client.server.app
    assert (await client.post("/api/screen/phone", json={"on": True, "w": 1080, "h": 1620})).status == 200
    assert app["phonestate"]["seen"] is not None
    assert (await client.post("/api/screen/phone", json={"keep": True})).status == 200
    sleeps = 0

    async def one_tick(_):
        nonlocal sleeps
        sleeps += 1
        if sleeps > 1:
            raise asyncio.CancelledError
    monkeypatch.setattr(asyncio, "sleep", one_tick)
    monkeypatch.setattr(screen, "phone_screen", lambda action="status", w=0, h=0: calls.append(action) or {"on": True})
    loop_app = {"phonestate": {"seen": None}}
    with pytest.raises(asyncio.CancelledError):
        await screen_api.phone_idle_loop(loop_app)
    assert calls[-1] == "off" and loop_app["phonestate"]["seen"] is None


async def test_stamp_names_the_device_behind_a_trusted_tailnet_address(monkeypatch):
    from aiohttp.test_utils import make_mocked_request
    monkeypatch.setenv("DECK_LOCAL_IPS", "100.1.1.1,100.2.2.2")
    monkeypatch.setattr(config, "HOST_NAME", "host-a")
    monkeypatch.setattr(identity, "via_tunnel", lambda r: False)
    monkeypatch.setattr(identity, "tailnet_device", lambda ip: {"100.1.1.1": "host-a", "100.2.2.2": "host-b"}.get(ip, ""))

    def req(**headers):
        r = make_mocked_request("POST", "/api/x", headers=headers)
        r._transport_peername = ("127.0.0.1", 5)
        monkeypatch.setattr(type(r), "remote", property(lambda self: "127.0.0.1"), raising=False)
        return r
    assert await identity.asender(req(**{"X-Forwarded-For": "100.2.2.2"}), "PC browser") == "host-b, PC browser"
    assert await identity.asender(req(**{"X-Forwarded-For": "100.1.1.1"}), "PC browser") == "this PC, PC browser"
    assert await identity.asender(req(), "PC browser") == "this PC, PC browser"
    assert await identity.asender(req(**{"X-Forwarded-For": "100.9.9.9"}), "PC browser") == "PC browser"


def test_copying_the_phone_app_in_does_not_reload_open_pages(monkeypatch, tmp_path):
    monkeypatch.setattr(assets, "STATIC", tmp_path)
    monkeypatch.setattr(assets, "APP_PARTS", tmp_path / "app")
    monkeypatch.setattr(assets, "PLUGIN_PAGES", {})

    def version_with(name, mtime):
        (tmp_path / name).write_bytes(b"x")
        os.utime(tmp_path / name, (mtime, mtime))
        monkeypatch.setattr(assets, "_assets", (0.0, ""))
        return assets.assets_version()

    assert version_with("style.css", 1000) == "1000"
    assert version_with("deck.apk.part", 2000) == "1000"
    assert version_with("deck.apk", 3000) == "1000"
    assert version_with("style.css", 4000) == "4000"


async def test_app_link_opens_the_apk_to_an_unpaired_browser_for_a_while(aiohttp_client, monkeypatch, tmp_path):
    monkeypatch.setattr(identity, "is_local", lambda r: False)
    monkeypatch.setattr(identity, "via_tunnel", lambda r: True)
    apk = tmp_path / "static" / "deck.apk"
    apk.parent.mkdir()
    apk.write_bytes(b"apk")
    monkeypatch.setattr(assets, "STATIC", apk.parent)
    client = await aiohttp_client(server.make_app())
    assert (await client.get("/static/deck.apk")).status == 401
    assert (await client.get("/static/DECK.APK")).status == 401
    assert (await client.get("/static/deck.apk?t=guess")).status == 401
    assert (await client.post("/api/app/link")).status == 401
    monkeypatch.setattr(identity, "is_local", lambda r: True)
    link = await (await client.post("/api/app/link")).json()
    assert link["url"].startswith("http://") and "/static/deck.apk?t=" in link["url"] and link["expires"] == 600
    monkeypatch.setattr(identity, "is_local", lambda r: False)
    token = link["url"].split("?t=")[1]
    assert (await client.get(f"/static/deck.apk?t={token}")).status == 200
    assert (await client.get(f"/static/deck.apk?t={token}")).status == 200
    assert token not in str(assets._app_links)
    for h in assets._app_links:
        assets._app_links[h] = 0
    assert (await client.get(f"/static/deck.apk?t={token}")).status == 401
    assert not assets._app_links


async def test_vnc_server_stops_once_nobody_streams(monkeypatch):
    calls = []
    monkeypatch.setattr(screen, "vnc_bridge", lambda: "127.0.0.1:6080")
    monkeypatch.setattr(screen, "vnc_service", lambda state: calls.append(state) or True)
    monkeypatch.setattr(screen_api, "VNC_IDLE", 0)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda s: real_sleep(0))
    app = {"vncstate": {"streams": 1, "idle": 0.0}}
    loop = asyncio.ensure_future(screen_api.vnc_idle_loop(app))
    await real_sleep(0.01)
    assert calls == []
    app["vncstate"]["streams"] = 0
    await real_sleep(0.01)
    loop.cancel()
    assert calls == ["off"]


def test_vnc_json_hooks_start_and_stop_the_vnc_server(tmp_path, monkeypatch):
    out = tmp_path / "log"
    cfg = tmp_path / "vnc.json"
    cfg.write_text(json.dumps({"password": "x", "bridge": "127.0.0.1:6080",
                               "vnc_on": [sys.executable, "-c", f"open({str(out)!r}, 'a').write('on ')"],
                               "vnc_off": [sys.executable, "-c", f"open({str(out)!r}, 'a').write('off')"]}))
    monkeypatch.setattr(config, "VNC_FILE", str(cfg))
    assert screen.vnc_service("on") is True
    assert screen.vnc_service("off") is True
    assert out.read_text() == "on off"


def test_vnc_hook_must_be_an_argument_list(tmp_path, monkeypatch):
    cfg = tmp_path / "vnc.json"
    cfg.write_text(json.dumps({"vnc_on": "touch /tmp/should-not-run"}))
    monkeypatch.setattr(config, "VNC_FILE", str(cfg))
    monkeypatch.setattr(screen, "SCHTASKS", str(tmp_path / "no-schtasks.exe"))
    monkeypatch.setattr(config, "WINDOWS", False)
    assert screen.vnc_service("on") is False
