import aiohttp
import pytest
from aiohttp import web

from deck import server
from deck.api import identity, mirror
from deck.core import auth
from deck.features import plugin_runtime

NAME = "pc.tail0.ts.net"


def serve_status(port):
    return {
        "Web": {f"{NAME}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8787"}}},
                f"{NAME}:8450": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{port}"}}}},
        "Foreground": {"x": {"Web": {f"{NAME}:9000": {"Handlers": {"/daily/": {"Path": "/srv/daily"}}}}}},
    }


@pytest.fixture
async def mirrored(aiohttp_client, aiohttp_server, tmp_path, monkeypatch):
    seen = []

    async def site(request):
        seen.append(request)
        if request.path == "/ws":
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            async for m in ws:
                await ws.send_str(f"echo {m.data}")
            return ws
        r = web.Response(text=f'<a href="https://{NAME}:8450/a">a</a><a href="https://{NAME}:9000/daily/">d</a>'
                              f'<a href="https://{NAME}:7/x">x</a>', content_type="text/html")
        r.headers.add("Set-Cookie", "sid=1; Path=/; Secure; HttpOnly")
        return r

    up = web.Application()
    up.router.add_route("*", "/{tail:.*}", site)
    upstream = await aiohttp_server(up)
    monkeypatch.setattr(auth.config, "DATA", tmp_path)
    monkeypatch.setattr(identity, "via_tunnel", lambda r: True)
    served = mirror.parse_serve(serve_status(upstream.port))

    async def sites():
        return served
    monkeypatch.setattr(mirror, "sites", sites)
    monkeypatch.setattr(mirror, "_logins", {})
    monkeypatch.setattr(mirror, "_tickets", {})
    monkeypatch.setattr(auth, "device_for", lambda t, touch=True: {"id": "d", "name": "n"} if t == "good" else None)
    client = await aiohttp_client(server.make_app(), cookie_jar=aiohttp.DummyCookieJar())
    return client, seen, {"Cookie": f"{auth.COOKIE}=good"}


async def enter(client, deck, path="/mirror/8450/a?q=1"):
    base = f"127.0.0.1:{client.port}"
    r = await client.get(path, headers={**deck, "Host": base}, allow_redirects=False)
    assert r.status == 302
    to = r.headers["Location"]
    assert to.startswith(f"http://s8450.localhost:{client.port}{mirror.ENTER}?")
    host = {"Host": f"s8450.localhost:{client.port}"}
    r = await client.get(to.split(str(client.port), 1)[1], headers=host, allow_redirects=False)
    return r, host, to


def test_parse_serve_skips_deck_and_reads_foreground_sites():
    got = mirror.parse_serve(serve_status(5000))
    assert set(got) == {8450, 9000}
    assert mirror.target(got[9000], "/daily/x") == f"https://{NAME}:9000/daily/x"
    assert mirror.target(got[9000], "/other") is None and mirror.target(got[9000], "/dailyx") is None


async def test_paired_device_opens_a_site_with_links_kept_on_the_mirror(mirrored):
    client, seen, deck = mirrored
    r, host, to = await enter(client, deck)
    assert r.status == 302 and r.headers["Location"] == "/a?q=1"
    cookie = r.headers["Set-Cookie"].split(";")[0]
    r = await client.get("/a?q=1", headers={**host, "Cookie": f"{cookie}; sid=1"})
    text = await r.text()
    assert f"http://s8450.localhost:{client.port}/a" in text
    assert f"http://127.0.0.1:{client.port}/mirror/9000/daily/" in text and f"https://{NAME}:7/x" in text
    assert r.headers["Set-Cookie"] == "sid=1; Path=/; HttpOnly"
    up = seen[-1]
    assert up.path_qs == "/a?q=1" and up.headers["Cookie"] == "sid=1" and up.host == f"{NAME}:8450"
    assert up.headers["X-Forwarded-For"] == "192.0.2.1"
    r = await client.get(to.split(str(client.port), 1)[1], headers=host, allow_redirects=False)
    assert r.status == 403
    async with client.ws_connect("/ws", headers={**host, "Cookie": cookie}) as ws:
        await ws.send_str("hi")
        assert (await ws.receive_str()) == "echo hi"


async def test_mirrors_refuse_unpaired_foreign_and_non_tunnel_requests(mirrored, monkeypatch):
    client, seen, deck = mirrored
    r = await client.get("/mirror/8450/?again=1", headers={"Host": f"127.0.0.1:{client.port}"})
    assert r.status == 401
    r, host, _ = await enter(client, deck)
    cookie = r.headers["Set-Cookie"].split(";")[0]
    r = await client.get("/a", headers={**host, "Sec-Fetch-Dest": "image"})
    assert r.status == 401
    r = await client.get("/a", headers={"Host": f"s9000.localhost:{client.port}", "Cookie": cookie}, allow_redirects=False)
    assert r.status == 302
    r = await client.post("/a", headers={**host, "Cookie": cookie, "Origin": "http://evil.test"})
    assert r.status == 403
    r = await client.get("/api/settings", headers={**host, "Cookie": cookie})
    assert "a href" in await r.text()
    before = len(seen)
    monkeypatch.setattr(auth, "device_for", lambda t, touch=True: None)
    r = await client.get("/a", headers={**host, "Cookie": cookie}, allow_redirects=False)
    assert r.status == 302
    monkeypatch.setattr(identity, "via_tunnel", lambda r: False)
    r = await client.get("/a", headers={**host, "Cookie": cookie})
    assert r.status == 403 and len(seen) == before


async def test_a_framed_mirror_gets_a_partitioned_cookie(mirrored):
    client, _, deck = mirrored
    base = f"127.0.0.1:{client.port}"
    r = await client.get("/mirror/8450/", headers={**deck, "Host": base}, allow_redirects=False)
    to = r.headers["Location"].split(str(client.port), 1)[1]
    host = {"Host": f"s8450.localhost:{client.port}"}
    r = await client.get(to, headers={**host, "Sec-Fetch-Dest": "iframe"}, allow_redirects=False)
    cookie = r.headers["Set-Cookie"]
    assert all(part in cookie for part in ("HttpOnly", "Secure", "SameSite=None", "Partitioned"))
    r = await client.get("/a", headers={**host, "Cookie": cookie.split(";")[0]})
    assert r.status == 200


async def test_a_plugin_web_app_opens_at_its_mirror_on_the_tunnel(mirrored, monkeypatch):
    client, _, deck = mirrored
    url = f"https://{NAME}:8450/?a=1"

    async def opened(*_a, **_k):
        return {"plugin": {}, "webApp": url}
    monkeypatch.setattr(plugin_runtime, "open_plugin_ui", opened)

    async def web_app(**extra):
        headers = {**deck, "Host": f"127.0.0.1:{client.port}", **extra}
        return (await (await client.post("/api/plugins/x/open", json={}, headers=headers)).json())["webApp"]
    assert await web_app() == {"url": "/mirror/8450/?a=1", "origin": f"http://s8450.localhost:{client.port}"}
    direct = {"url": url, "origin": f"https://{NAME}:8450"}
    monkeypatch.setattr(identity, "via_tunnel", lambda r: False)
    assert await web_app() == direct
    monkeypatch.setattr(identity, "via_tunnel", lambda r: True)
    url = "https://elsewhere.test:8450/"
    assert await web_app() == {"url": url, "origin": "https://elsewhere.test:8450"}
