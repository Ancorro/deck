import asyncio
import os

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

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
        if request.path == "/api/tool":
            if request.content_length is None:
                return web.Response(status=400)
            return web.Response(body=await request.read())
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
    port = path.split("/")[2]
    base = f"127.0.0.1:{client.port}"
    r = await client.get(path, headers={**deck, "Host": base}, allow_redirects=False)
    assert r.status == 302
    to = r.headers["Location"]
    assert to.startswith(f"http://s{port}.localhost:{client.port}{mirror.ENTER}?")
    host = {"Host": f"s{port}.localhost:{client.port}"}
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


async def test_peer_host_cross_site_link_requests_a_new_ticket(mirrored, monkeypatch):
    client, _, deck = mirrored
    monkeypatch.setattr(mirror.config, "HOST_NAME", "peerbox")
    r, host, _ = await enter(client, deck)
    cookie = r.headers["Set-Cookie"].split(";")[0]
    token = cookie.split("=", 1)[1]
    monkeypatch.setitem(mirror._logins, token, (mirror.PEER_HOST, 8450))
    monkeypatch.setitem(mirror._peer_login_exp, token, float("inf"))
    r = await client.get("/", headers={**host, "Cookie": cookie})
    assert r.status == 200
    text = await r.text()
    assert f"http://127.0.0.1:{mirror.config.PORT}/peer/peerbox/mirror/9000/daily/" in text
    assert f"http://s8450.localhost:{client.port}/a" in text
    assert f"https://{NAME}:7/x" in text
    assert token not in text


async def test_mirror_preserves_fixed_length_post(mirrored):
    client, seen, deck = mirrored
    response, host, _ = await enter(client, deck)
    cookie = response.headers["Set-Cookie"].split(";")[0]
    payload = b'{"name":"app_refresh_dashboard","arguments":{}}'
    result = await client.post("/api/tool", data=payload, headers={
        **host, "Cookie": cookie, "Content-Type": "application/json",
    })
    assert result.status == 200
    assert seen[-1].content_length == len(payload)
    assert "Transfer-Encoding" not in seen[-1].headers
    assert await result.read() == payload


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


async def test_sites_json_static_dir_and_traversal_blocked(aiohttp_client, tmp_path, monkeypatch):
    static_dir = tmp_path / "daily"
    static_dir.mkdir()
    (static_dir / "index.html").write_text("<h1>Daily</h1>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    sites_file = tmp_path / "sites.json"
    sites_file.write_text(f'{{"8445": {{"path": "{static_dir.as_posix()}", "mount": "/daily/", "name": "Daily"}}}}', encoding="utf-8")
    monkeypatch.setattr(mirror.config, "DATA", tmp_path)
    monkeypatch.setattr(mirror.config, "SITES_FILE", sites_file)
    monkeypatch.setenv("DECK_MIRROR_TAILSCALE", "0")
    monkeypatch.setattr(mirror, "_ephemeral", {})
    monkeypatch.setattr(mirror, "_logins", {})
    monkeypatch.setattr(mirror, "_tickets", {})
    monkeypatch.setattr(mirror, "_sites", (0.0, {}))
    monkeypatch.setattr(identity, "via_tunnel", lambda r: True)
    monkeypatch.setattr(auth, "device_for", lambda t, touch=True: {"id": "d", "name": "n"} if t == "good" else None)

    client = await aiohttp_client(server.make_app(), cookie_jar=aiohttp.DummyCookieJar())
    r, host, _ = await enter(client, {"Cookie": f"{auth.COOKIE}=good"}, path="/mirror/8445/daily/")
    assert r.status == 302 and r.headers["Location"] == "/daily/"
    cookie = r.headers["Set-Cookie"].split(";")[0]
    ok = await client.get("/daily/", headers={**host, "Cookie": cookie})
    assert ok.status == 200 and "<h1>Daily</h1>" in await ok.text()
    bad = await client.get("/daily/../secret.txt", headers={**host, "Cookie": cookie}, allow_redirects=False)
    assert bad.status in (403, 404)


async def test_local_self_mirror_auth_csp_and_isolation(aiohttp_client, aiohttp_server, tmp_path, monkeypatch):
    async def upstream_handler(_request):
        return web.Response(text="<p>portal</p>", content_type="text/html")

    up_app = web.Application()
    up_app.router.add_get("/", upstream_handler)
    upstream = await aiohttp_server(up_app)
    sites_file = tmp_path / "sites.json"
    sites_file.write_text(f'{{"8450": {{"proxy": "http://127.0.0.1:{upstream.port}", "mount": "/"}}}}', encoding="utf-8")
    monkeypatch.setattr(mirror.config, "DATA", tmp_path)
    monkeypatch.setattr(mirror.config, "SITES_FILE", sites_file)
    monkeypatch.setenv("DECK_MIRROR_TAILSCALE", "0")
    monkeypatch.setattr(mirror, "_ephemeral", {})
    monkeypatch.setattr(mirror, "_logins", {})
    monkeypatch.setattr(mirror, "_tickets", {})
    monkeypatch.setattr(mirror, "_sites", (0.0, {}))
    monkeypatch.setattr(auth, "device_for", lambda t, touch=True: None)

    app = server.make_app(self_mirror_port=20353)
    client = await aiohttp_client(app, cookie_jar=aiohttp.DummyCookieJar())

    # Simulate requests arriving on SELF_MIRROR_PORT (without any device cookie).
    monkeypatch.setattr(identity, "on_self_mirror_port", lambda r: True)
    monkeypatch.setattr(identity, "is_self_mirror", lambda r: True)
    monkeypatch.setattr(identity, "via_tunnel", lambda r: False)

    redir = await client.get("/", allow_redirects=False)
    assert redir.status == 302 and redir.headers["Location"] == f"http://127.0.0.1:{mirror.config.PORT}/?pc"
    denied = await client.get("/api/settings")
    assert denied.status == 403

    base = f"127.0.0.1:{client.port}"
    r = await client.get("/mirror/8450/", headers={"Host": base}, allow_redirects=False)
    assert r.status == 302
    to = r.headers["Location"]
    host = {"Host": f"s8450.localhost:{client.port}"}
    enter_r = await client.get(to.split(str(client.port), 1)[1], headers=host, allow_redirects=False)
    assert enter_r.status == 302 and "frame-ancestors 'self'" in enter_r.headers["Content-Security-Policy"]
    cookie = enter_r.headers["Set-Cookie"].split(";")[0]
    page = await client.get("/", headers={**host, "Cookie": cookie})
    assert page.status == 200 and "<p>portal</p>" in await page.text()
    assert f"http://127.0.0.1:{mirror.config.PORT}" in page.headers["Content-Security-Policy"]

    # Local-self mirror cookie must NOT work when replayed over TUNNEL_PORT.
    monkeypatch.setattr(identity, "on_self_mirror_port", lambda r: False)
    monkeypatch.setattr(identity, "is_self_mirror", lambda r: False)
    monkeypatch.setattr(identity, "via_tunnel", lambda r: True)
    replay = await client.get("/", headers={**host, "Cookie": cookie, "Sec-Fetch-Dest": "image"})
    assert replay.status == 401


async def test_ephemeral_site_registration_and_dead_pid_pruning(aiohttp_client, tmp_path, monkeypatch):
    monkeypatch.setattr(mirror.config, "DATA", tmp_path)
    monkeypatch.setattr(mirror.config, "SITES_FILE", tmp_path / "sites.json")
    monkeypatch.setenv("DECK_MIRROR_TAILSCALE", "0")
    monkeypatch.setattr(mirror, "_ephemeral", {})
    monkeypatch.setattr(mirror, "_sites", (0.0, {}))
    monkeypatch.setattr(identity, "is_local", lambda r: True)
    monkeypatch.setattr(identity, "via_tunnel", lambda r: False)
    monkeypatch.setattr(identity, "is_self_mirror", lambda r: False)

    client = await aiohttp_client(server.make_app(self_mirror_port=20353))
    r = await client.post("/api/mirror/sites", json={"port": 8455, "proxy": "http://127.0.0.1:18455", "pid": 9999999})
    assert r.status == 200
    body = await r.json()
    assert body["url"] == "http://127.0.0.1:20353/mirror/8455/"
    monkeypatch.setattr(mirror, "_pid_alive", lambda pid: False)
    mirror._invalidate_sites()
    assert 8455 not in await mirror.sites()


async def test_self_mirror_rejects_forwarded_for_header(aiohttp_client, tmp_path, monkeypatch):
    monkeypatch.setattr(mirror.config, "DATA", tmp_path)
    monkeypatch.setattr(mirror.config, "SITES_FILE", tmp_path / "sites.json")
    monkeypatch.setenv("DECK_MIRROR_TAILSCALE", "0")
    monkeypatch.setattr(mirror, "_plugin_sites", {})
    monkeypatch.setattr(mirror, "_ephemeral", {})
    monkeypatch.setattr(mirror, "_sites", (0.0, {}))
    monkeypatch.setattr(identity, "on_self_mirror_port", lambda r: True)
    monkeypatch.setattr(identity, "via_tunnel", lambda r: False)

    client = await aiohttp_client(server.make_app(self_mirror_port=20353), cookie_jar=aiohttp.DummyCookieJar())
    xff = {"X-Forwarded-For": "10.0.0.1"}
    for path in ("/api/settings", "/", "/static/index.html", "/mirror/8450/"):
        r = await client.get(path, headers=xff, allow_redirects=False)
        assert r.status == 403, f"expected 403 for {path} with X-Forwarded-For, got {r.status}"


async def test_hosting_false_allows_self_mirror_and_static_unquote(aiohttp_client, aiohttp_server, tmp_path, monkeypatch):
    static_dir = tmp_path / "site"
    static_dir.mkdir()
    (static_dir / "my doc.html").write_text("<h1>Spaced</h1>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    sites_file = tmp_path / "sites.json"
    sites_file.write_text(f'{{"8445": {{"path": "{static_dir.as_posix()}", "mount": "/daily/"}}}}', encoding="utf-8")
    monkeypatch.setattr(mirror.config, "DATA", tmp_path)
    monkeypatch.setattr(mirror.config, "SITES_FILE", sites_file)
    monkeypatch.setenv("DECK_MIRROR_TAILSCALE", "0")
    monkeypatch.setattr(mirror, "_plugin_sites", {})
    monkeypatch.setattr(mirror, "_ephemeral", {})
    monkeypatch.setattr(mirror, "_logins", {})
    monkeypatch.setattr(mirror, "_tickets", {})
    monkeypatch.setattr(mirror, "_sites", (0.0, {}))
    monkeypatch.setattr(mirror.settings, "flag", lambda name, default=True: False if name == "hosting" else default)

    client = await aiohttp_client(server.make_app(self_mirror_port=20353), cookie_jar=aiohttp.DummyCookieJar())
    monkeypatch.setattr(identity, "on_self_mirror_port", lambda r: True)
    monkeypatch.setattr(identity, "via_tunnel", lambda r: False)
    r, host, _ = await enter(client, {}, path="/mirror/8445/daily/my%20doc.html")
    assert r.status == 302
    cookie = r.headers["Set-Cookie"].split(";")[0]
    ok = await client.get("/daily/my%20doc.html", headers={**host, "Cookie": cookie})
    assert ok.status == 200 and "<h1>Spaced</h1>" in await ok.text()
    bad = await client.get("/daily/%2e%2e/secret.txt", headers={**host, "Cookie": cookie}, allow_redirects=False)
    assert bad.status in (403, 404)
    method_bad = await client.post("/daily/my%20doc.html", headers={**host, "Cookie": cookie})
    assert method_bad.status == 405

    monkeypatch.setattr(identity, "on_self_mirror_port", lambda r: False)
    monkeypatch.setattr(identity, "via_tunnel", lambda r: True)
    blocked = await client.get("/daily/my%20doc.html", headers={**host, "Cookie": cookie})
    assert blocked.status == 403


async def test_static_dir_redirect_sanitizes_raw_path(aiohttp_client, tmp_path, monkeypatch):
    static_dir = tmp_path / "site"
    names = ["sub", "a#b", "a%20b"] + (["q?mark"] if os.name != "nt" else [])
    for name in names:
        d = static_dir / name
        d.mkdir(parents=True)
        (d / "index.html").write_text(f"<h1>{name}</h1>", encoding="utf-8")
    sites_file = tmp_path / "sites.json"
    sites_file.write_text(f'{{"8446": {{"path": "{static_dir.as_posix()}", "mount": "/"}}}}', encoding="utf-8")
    monkeypatch.setattr(mirror.config, "DATA", tmp_path)
    monkeypatch.setattr(mirror.config, "SITES_FILE", sites_file)
    monkeypatch.setenv("DECK_MIRROR_TAILSCALE", "0")
    monkeypatch.setattr(mirror, "_plugin_sites", {})
    monkeypatch.setattr(mirror, "_ephemeral", {})
    monkeypatch.setattr(mirror, "_logins", {})
    monkeypatch.setattr(mirror, "_tickets", {})
    monkeypatch.setattr(mirror, "_sites", (0.0, {}))
    monkeypatch.setattr(mirror.settings, "flag", lambda _name, default=True: True)

    client = await aiohttp_client(server.make_app(self_mirror_port=20353), cookie_jar=aiohttp.DummyCookieJar())
    monkeypatch.setattr(identity, "on_self_mirror_port", lambda r: True)
    monkeypatch.setattr(identity, "via_tunnel", lambda r: False)
    r, host, _ = await enter(client, {}, path="/mirror/8446/")
    assert r.status == 302
    cookie = r.headers["Set-Cookie"].split(";")[0]

    r_hash = await client.get("/a%23b?k=1", headers={**host, "Cookie": cookie}, allow_redirects=False)
    assert r_hash.status == 302 and r_hash.headers["Location"] == "/a%23b/?k=1"

    r_pct = await client.get("/a%2520b", headers={**host, "Cookie": cookie}, allow_redirects=False)
    assert r_pct.status == 302 and r_pct.headers["Location"] == "/a%2520b/"

    # Send raw wire request because aiohttp's TestClient parses "//sub" as a host URL.
    reader, writer = await asyncio.open_connection(client.host, client.port)
    writer.write(
        f"GET //sub HTTP/1.1\r\nHost: {host['Host']}\r\nCookie: {cookie}\r\nConnection: close\r\n\r\n".encode("ascii")
    )
    await writer.drain()
    raw_resp = (await reader.read()).decode("latin1")
    writer.close()
    await writer.wait_closed()
    resp_lines = raw_resp.split("\r\n\r\n", 1)[0].split("\r\n")
    assert resp_lines[0].startswith("HTTP/1.1 302")
    hdrs = {k.strip().lower(): v.strip() for line in resp_lines[1:] for k, _, v in [line.partition(":")]}
    assert hdrs["location"] == "/sub/"

    mocked = make_mocked_request("GET", "/q%3Fmark?x=1")
    r_q_unit = mirror._dir_redirect(mocked, self_mirror=True)
    assert r_q_unit.status == 302 and r_q_unit.headers["Location"] == "/q%3Fmark/?x=1"

    if os.name != "nt":
        r_q = await client.get("/q%3Fmark?x=1", headers={**host, "Cookie": cookie}, allow_redirects=False)
        assert r_q.status == 302 and r_q.headers["Location"] == "/q%3Fmark/?x=1"


async def test_auto_plugin_mirror_and_cross_host_ticket_flow(aiohttp_client, aiohttp_server, tmp_path, monkeypatch):
    from deck.core import store
    from deck.hosts import host_list

    monkeypatch.setattr(mirror.config, "DATA", tmp_path)
    monkeypatch.setattr(mirror.config, "SITES_FILE", tmp_path / "sites.json")
    store.write_bytes(auth.host_key_path(), b"shared-secret\n", mode=0o600)
    monkeypatch.setenv("DECK_MIRROR_TAILSCALE", "0")
    monkeypatch.setattr(mirror, "_plugin_sites", {})
    monkeypatch.setattr(mirror, "_ephemeral", {})
    monkeypatch.setattr(mirror, "_logins", {})
    monkeypatch.setattr(mirror, "_tickets", {})
    monkeypatch.setattr(mirror, "_peer_login_exp", {})
    monkeypatch.setattr(mirror, "_sites", (0.0, {}))
    monkeypatch.setattr(mirror.settings, "flag", lambda _name, default=True: True)
    monkeypatch.setattr(auth, "device_for", lambda t, touch=True: {"id": "d1", "name": "phone"} if t == "good" else None)

    async def plugin_page(_req):
        return web.Response(text="<b>plugin-ui</b>", content_type="text/html")

    plug_app = web.Application()
    plug_app.router.add_get("/", plugin_page)
    plug_srv = await aiohttp_server(plug_app)
    plug_url = f"http://127.0.0.1:{plug_srv.port}/"

    async def opened(*_a, **_k):
        return {"plugin": {"displayName": "Demo"}, "webApp": plug_url}

    monkeypatch.setattr(plugin_runtime, "open_plugin_ui", opened)
    peer_key = "e" * 64
    peer_srv = await aiohttp_server(server.make_app())
    peer_url = f"http://127.0.0.1:{peer_srv.port}"
    monkeypatch.setattr(
        host_list, "peers",
        lambda: [{"name": "peerbox", "url": peer_url, "via": "iroh", "iroh": peer_key, "current": False}],
    )

    # Local server proxies to peer_srv over loopback pretending to be an iroh tunnel.
    client = await aiohttp_client(server.make_app(), cookie_jar=aiohttp.DummyCookieJar())
    monkeypatch.setattr(identity, "via_tunnel", lambda r: False)
    monkeypatch.setattr(identity, "is_local", lambda r: True)

    blocked = await client.post("/peer/peerbox/api/mirror/ticket", json={"port": plug_srv.port})
    assert blocked.status == 403
    blocked_sites = await client.get("/peer/peerbox/api/mirror/sites")
    assert blocked_sites.status == 403

    r_open = await client.post("/peer/peerbox/api/plugins/demo/open", json={})
    assert r_open.status == 200
    wa = (await r_open.json())["webApp"]
    assert wa["peerKey"] == peer_key and wa["mirrorPort"] == plug_srv.port
    assert wa["origin"] == f"http://s{plug_srv.port}.localhost:{peer_srv.port}"
    assert wa["url"].startswith(wa["origin"] + mirror.ENTER + "?")
    assert wa["externalUrl"] == f"/peer/peerbox/mirror/{plug_srv.port}/"

    # Direct browser open of peer mirror redirects with a fresh ticket distinct from webApp.url.
    r_redir = await client.get(f"/peer/peerbox/mirror/{plug_srv.port}/", allow_redirects=False)
    assert r_redir.status == 302
    assert r_redir.headers["Location"].startswith(f"http://s{plug_srv.port}.localhost:{peer_srv.port}{mirror.ENTER}?")
    assert r_redir.headers["Location"] != wa["url"]

    # JSON ticket mode for Android Capacitor port resolution.
    r_json = await client.get(f"/peer/peerbox/mirror/{plug_srv.port}/?_deck_format=json")
    assert r_json.status == 200 and r_json.headers["Cache-Control"] == "no-store"
    jbody = await r_json.json()
    assert jbody["mirrorPort"] == plug_srv.port and jbody["peerKey"] == peer_key
    assert jbody["enterPath"].startswith(mirror.ENTER + "?")

    # Site's own ?format=... query parameter survives peer mirror redirection.
    r_csv = await client.get(f"/peer/peerbox/mirror/{plug_srv.port}/export?format=csv", allow_redirects=False)
    assert r_csv.status == 302
    csv_enter = r_csv.headers["Location"].split(str(peer_srv.port), 1)[1]
    monkeypatch.setattr(identity, "via_tunnel", lambda r: True)
    monkeypatch.setattr(identity, "is_local", lambda r: False)
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as sess, sess.get(
        f"{peer_url}{csv_enter}",
        headers={"Host": f"s{plug_srv.port}.localhost:{peer_srv.port}"},
        allow_redirects=False,
    ) as r_csv_ent:
        assert r_csv_ent.status == 302
        assert r_csv_ent.headers["Location"] == "/export?format=csv"
    monkeypatch.setattr(identity, "via_tunnel", lambda r: False)
    monkeypatch.setattr(identity, "is_local", lambda r: True)

    # Raw percent-encoded non-ASCII path and encoded ? survive round-trip without 500.
    r_enc = await client.get(
        f"/peer/peerbox/mirror/{plug_srv.port}/caf%C3%A9/my%20file%3Fv=1?a=2",
        allow_redirects=False,
    )
    assert r_enc.status == 302
    assert "caf%25C3%25A9" in r_enc.headers["Location"] or "caf%C3%A9" in r_enc.headers["Location"]
    enc_enter = r_enc.headers["Location"].split(str(peer_srv.port), 1)[1]
    monkeypatch.setattr(identity, "via_tunnel", lambda r: True)
    monkeypatch.setattr(identity, "is_local", lambda r: False)
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as sess, sess.get(
        f"{peer_url}{enc_enter}",
        headers={"Host": f"s{plug_srv.port}.localhost:{peer_srv.port}"},
        allow_redirects=False,
    ) as r_enc_ent:
        assert r_enc_ent.status == 302
        assert r_enc_ent.headers["Location"] == "/caf%C3%A9/my%20file%3Fv=1?a=2"
    monkeypatch.setattr(identity, "via_tunnel", lambda r: False)
    monkeypatch.setattr(identity, "is_local", lambda r: True)

    # Peer mirror list renders the auto-registered plugin site.
    r_list = await client.get("/peer/peerbox/mirror")
    assert r_list.status == 200 and "Demo" in await r_list.text()

    # Follow ticket on peer_srv as a tunneled request to confirm peer ticket works over tunnel.
    monkeypatch.setattr(identity, "via_tunnel", lambda r: True)
    monkeypatch.setattr(identity, "is_local", lambda r: False)
    enter_path = wa["enterPath"]
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as sess:
        async with sess.get(
            f"{peer_url}{enter_path}",
            headers={"Host": f"s{plug_srv.port}.localhost:{peer_srv.port}"},
            allow_redirects=False,
        ) as r_ent:
            assert r_ent.status == 302
            cookie = r_ent.headers["Set-Cookie"].split(";")[0]
        async with sess.get(
            f"{peer_url}/",
            headers={"Host": f"s{plug_srv.port}.localhost:{peer_srv.port}", "Cookie": cookie},
        ) as r_pg:
            assert r_pg.status == 200 and "<b>plugin-ui</b>" in await r_pg.text()


async def test_peer_mirror_device_token_revocation_and_unpaired_reload(
    aiohttp_client, aiohttp_server, tmp_path, monkeypatch,
):
    from deck.core import store
    from deck.hosts import host_list

    monkeypatch.setattr(mirror.config, "DATA", tmp_path)
    monkeypatch.setattr(mirror.config, "SITES_FILE", tmp_path / "sites.json")
    store.write_bytes(auth.host_key_path(), b"shared-secret\n", mode=0o600)
    monkeypatch.setenv("DECK_MIRROR_TAILSCALE", "0")
    monkeypatch.setattr(mirror, "_plugin_sites", {8450: {"host": "peerbox", "name": "Site", "mounts": {"/": "http://127.0.0.1:9"}}})
    monkeypatch.setattr(mirror, "_ephemeral", {})
    monkeypatch.setattr(mirror, "_logins", {})
    monkeypatch.setattr(mirror, "_tickets", {})
    monkeypatch.setattr(mirror, "_peer_login_exp", {})
    monkeypatch.setattr(mirror, "_sites", (0.0, {}))
    monkeypatch.setattr(mirror.settings, "flag", lambda _name, default=True: True)

    valid_devices = {"good": {"id": "d1", "name": "phone"}}
    monkeypatch.setattr(auth, "device_for", lambda t, touch=True: valid_devices.get(t))
    monkeypatch.setattr(auth, "devices", lambda: list(valid_devices.values()))

    peer_srv = await aiohttp_server(server.make_app())
    peer_url = f"http://127.0.0.1:{peer_srv.port}"
    monkeypatch.setattr(
        host_list, "peers",
        lambda: [{"name": "peerbox", "url": peer_url, "via": "iroh", "iroh": "e" * 64, "current": False}],
    )
    client = await aiohttp_client(server.make_app(), cookie_jar=aiohttp.DummyCookieJar())

    # Paired HTTPS caller (not via_tunnel, not is_local): unpaired reload page first.
    monkeypatch.setattr(identity, "via_tunnel", lambda r: False)
    monkeypatch.setattr(identity, "is_local", lambda r: False)
    r_reload = await client.get("/peer/peerbox/mirror/8450/")
    assert r_reload.status == 200 and "again=1" in await r_reload.text()
    r_denied = await client.get("/peer/peerbox/mirror/8450/?again=1")
    assert r_denied.status == 401 and "Pair this browser first" in await r_denied.text()

    # Unknown token rejected when peer has synced devices (B5).
    async with aiohttp.ClientSession() as sess, sess.post(
        f"{peer_url}/api/mirror/ticket",
        json={"port": 8450, "path": "/", "device_token": "revoked"},
        headers=auth.host_headers(),
    ) as r_bad:
        assert r_bad.status == 403

    # Paired HTTPS caller gets a device-bound ticket; revoking invalidates its cookie.
    r_ok = await client.get(
        "/peer/peerbox/mirror/8450/",
        headers={"Cookie": f"{auth.COOKIE}=good"},
        allow_redirects=False,
    )
    assert r_ok.status == 302
    ent = r_ok.headers["Location"].split(str(peer_srv.port), 1)[1]
    monkeypatch.setattr(identity, "via_tunnel", lambda r: True)
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as sess:
        async with sess.get(
            f"{peer_url}{ent}",
            headers={"Host": f"s8450.localhost:{peer_srv.port}"},
            allow_redirects=False,
        ) as r_ent:
            assert r_ent.status == 302
            cookie = r_ent.headers["Set-Cookie"].split(";")[0]
        valid_devices.clear()
        async with sess.get(
            f"{peer_url}/",
            headers={"Host": f"s8450.localhost:{peer_srv.port}", "Cookie": cookie, "Sec-Fetch-Dest": "image"},
        ) as r_revoked:
            assert r_revoked.status == 401


async def test_directory_unifies_sites_without_forwarding_targets(aiohttp_client, aiohttp_server, monkeypatch):
    from deck.api import site_index

    async def catalog(request):
        assert request.query["directory"] == "1"
        return web.json_response({"entries": [
            {"port": 8450, "mount": "/two words/", "name": "A & B", "up": True},
            {"port": 8451, "mount": "/", "name": "<offline>", "up": False},
        ]})

    async def page(request):
        return web.Response(text="<title>Zed &amp; Co</title>", content_type="text/html")

    peer = web.Application()
    peer.router.add_get("/api/mirror/sites", catalog)
    peer.router.add_get("/", page)
    upstream = await aiohttp_server(peer)
    url = str(upstream.make_url("/"))

    async def sites():
        return {8450: {"mounts": {"/": url.rstrip("/")}}}

    monkeypatch.setattr(mirror, "sites", sites)
    monkeypatch.setattr(site_index.host_list, "peers", lambda: [
        {"name": "box", "via": "iroh", "url": url},
        {"name": "absent", "via": "address", "url": url},
    ])
    async with aiohttp.ClientSession() as http:
        app = web.Application()
        app["peer_http"] = http
        app["self_mirror_port"] = 20353
        app.router.add_get("/", mirror.shortcut)
        client = await aiohttp_client(app)
        assert (await client.get("/")).status == 403
        headers = {"Host": "deck.localhost"}
        assert (await client.get("/api/settings", headers=headers)).status == 404
        response = await client.get("/", headers=headers)
        assert response.status == 200
        text = await response.text()
        assert text.index("A &amp; B") < text.index("Zed &amp; Co")
        assert "/peer/box/mirror/8450/two%20words/" in text
        assert "http://127.0.0.1:20353/mirror/8450/" in text
        assert "Could not reach absent" in text and "&lt;offline&gt;" in text
        assert url not in text and "<offline>" not in text


@pytest.mark.parametrize("setting,available", [(None, True), (None, False), ("0", True), ("1", True)])
async def test_directory_startup(monkeypatch, setting, available):
    if setting is None:
        monkeypatch.delenv("DECK_SITE_DIRECTORY", raising=False)
    else:
        monkeypatch.setenv("DECK_SITE_DIRECTORY", setting)
    calls = []
    real_site = web.TCPSite

    def bind(runner, host, port):
        calls.append((host, port))
        if not available:
            raise OSError("port unavailable")
        return real_site(runner, host, 0)

    monkeypatch.setattr(web, "TCPSite", bind)
    app = web.Application()
    async with aiohttp.ClientSession() as http:
        app["peer_http"] = http
        app["self_mirror_port"] = 20353
        await server.start_directory(app)
        try:
            assert calls == ([] if setting == "0" else [("127.0.0.1", 80)])
            assert ("directory_runner" in app) == (available and setting != "0")
            if "directory_runner" in app:
                runner = app["directory_runner"]
                assert runner.addresses
                assert {r.resource.canonical for r in runner.app.router.routes()} == {"/"}
        finally:
            await server.stop_directory(app)
        if "directory_runner" in app:
            assert not app["directory_runner"].addresses
