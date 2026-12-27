import asyncio
import contextlib
import io
import json
import socket

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from deck.agents import agent_models
from deck.api import host_proof, identity, live, sessions, site_peers
from deck.api.app import make_app
from deck.core import auth, config, store
from deck.features import git_workspace, session_move
from deck.hosts import host_list, linked_hosts, links, peer_models, site, temp_hosts

K = "a" * 64
K2 = "b" * 64


@pytest.fixture
def env(tmp_path, monkeypatch):
    inv = tmp_path / "inventory.toml"
    inv.write_text('[hosts.pc]\ndeck_url = "https://pc.ts.net"\n[hosts.Box]\ndeck_url = "https://box.ts.net"\n', encoding="utf-8")
    monkeypatch.setattr(config, "INVENTORY", str(inv))
    monkeypatch.setattr(config, "HOST_NAME", "pc")
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setattr(config, "TEMP", False)
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(auth, "enforced", lambda: False)
    monkeypatch.setattr(links, "_fwd", {})
    monkeypatch.setattr(links, "_route", {})
    monkeypatch.setattr(links, "iroh_id", lambda: "")
    monkeypatch.setattr(temp_hosts, "live", dict)
    monkeypatch.setattr(site_peers, "_VERIFY_RATE", {})
    monkeypatch.setattr(site, "_state", {**site._state, "role": "writer", "misses": {}, "last_seen": {}})
    linked_hosts._CACHE.clear()
    host_list._INV_CACHE.clear()
    return tmp_path


def test_linked_hosts_url_ssrf_reload_and_collisions(env):
    fixed = set(host_list.inventory_file_hosts())
    saved = linked_hosts.add(
        "office-pc", url="https://office-pc.ts.net:8787/", iroh=K, aka="Office", led="#12ab34",
        fixed_names=fixed, existing_hosts=host_list.inventory(), self_iroh=K2, self_urls={"https://pc.ts.net"},
    )
    assert saved["name"] == "office-pc"
    assert saved["deck_url"] == "https://office-pc.ts.net:8787"
    assert saved["linked"] is True
    assert "linked-hosts.json" in site.WHOLE

    merged = host_list.hosts()["hosts"]
    row = next(h for h in merged if h["name"] == "office-pc")
    assert row["linked"] is True and row["aka"] == "Office" and row["led"] == "#12ab34" and row["iroh"] == K

    for bad_name in ("box", "BOX", "pc", "../bad"):
        with pytest.raises(ValueError):
            linked_hosts.add(bad_name, url="https://ok.example", fixed_names=fixed)
    with pytest.raises(ValueError, match="itself"):
        linked_hosts.add("self1", url="https://pc.ts.net", self_urls={"https://pc.ts.net"})
    with pytest.raises(ValueError, match="itself"):
        linked_hosts.add("self2", iroh=K2, self_iroh=K2)
    with pytest.raises(ValueError, match="already configured"):
        linked_hosts.add("dup1", url="https://office-pc.ts.net:8787", existing_hosts=host_list.inventory())
    with pytest.raises(ValueError, match="already configured"):
        linked_hosts.add("dup2", iroh=K, existing_hosts=host_list.inventory())

    # ITEM-47: normalize_url strips default HTTPS port :443 so conflict checks match canonical_url_binding.
    assert linked_hosts.normalize_url("https://pc.ts.net:443") == "https://pc.ts.net"
    assert linked_hosts.normalize_url("pc.ts.net:443/") == "https://pc.ts.net"
    with pytest.raises(ValueError, match="itself"):
        linked_hosts.add("self443", url="https://pc.ts.net:443", self_urls={"https://pc.ts.net"})
    with pytest.raises(ValueError, match="already configured"):
        linked_hosts.add("dup443", url="https://box.ts.net:443", existing_hosts=host_list.inventory())

    for bad_url in (
        "http://office.ts.net",
        "https://@example.com",
        "https://:@example.com",
        "https://example.com:99999",
        "https://example.com:notaport",
        "javascript:alert(1)",
        "https://example.com\r\nX-Inject: 1",
        "https://evil.com;foo",
        "https://2852039166",
        "https://0xa9fea9fe",
        "https://0251.0376.0251.0376",
        "https://169.254.43518",
    ):
        with pytest.raises(ValueError):
            linked_hosts.normalize_url(bad_url)

    for blocked in (
        "https://169.254.169.254",
        "https://169.254.170.2",
        "https://[::ffff:169.254.169.254]",
        "https://[::ffff:a9fe:a9fe]",
        "https://[fd00:ec2::254]",
        "https://100.100.100.200",
        "https://metadata",
        "https://10.0.0.1",
        "https://127.0.0.1",
    ):
        assert linked_hosts.is_blocked_metadata_url(blocked), blocked
    assert not linked_hosts.is_blocked_metadata_url("https://100.64.0.48:8787")
    assert not linked_hosts.is_blocked_metadata_url("https://[fd7a:115c:a1e0::1]:8787")

    # ITEM-46: NAT64 RFC 6052 / RFC 8215 embedded IPv4 addresses are unwrapped.
    assert linked_hosts.is_metadata_ip("64:ff9b::169.254.169.254")
    assert linked_hosts.is_blocked_ip("64:ff9b::169.254.169.254")
    assert linked_hosts.is_blocked_ip("64:ff9b::127.0.0.1")
    assert linked_hosts.is_metadata_ip("64:ff9b:1::169.254.169.254")
    assert linked_hosts.is_blocked_metadata_url("https://[64:ff9b::169.254.169.254]")
    assert not linked_hosts.is_metadata_ip("64:ff9b::100.64.0.48")

    for bad_val in (True, False, 0, 123, ["a"], {"a": 1}):
        with pytest.raises(ValueError, match="string"):
            linked_hosts.add("typ", url=bad_val)

    assert linked_hosts.remove("office-pc")["removed"] is True
    assert linked_hosts.remove("office-pc")["removed"] is False

    (env / "data" / linked_hosts.FILE).write_text(json.dumps({
        "box": {"deck_url": "https://shadow.example"},
        "bad": {"deck_url": "http://169.254.169.254"},
        "hybrid": {"deck_url": "http://bad.example", "iroh": K},
    }), encoding="utf-8")
    linked_hosts._CACHE.clear()
    reloaded = linked_hosts.all_hosts()
    assert "bad" not in reloaded
    assert reloaded["hybrid"]["deck_url"] == "" and reloaded["hybrid"]["iroh"] == K
    assert host_list.inventory()["Box"]["deck_url"] == "https://box.ts.net"


@pytest.mark.asyncio
async def test_mutual_verify_both_transports_and_dns_pinning(env, monkeypatch):
    monkeypatch.setattr(config, "DATA", env / "data")
    key = "test-secret-'-\u2018-key"
    (env / "data" / "host-key").write_text(key + "\n", encoding="utf-8")
    monkeypatch.setattr(links, "iroh_exe", lambda: "fake-iroh")

    seen_auth: list[str | None] = []
    mode = {"kind": "ok"}

    async def fake_verify(request):
        seen_auth.append(request.headers.get("Authorization"))
        if mode["kind"] == "redirect":
            raise web.HTTPFound(location="http://169.254.169.254/latest/meta-data/")
        body = await request.json()
        binding = f"iroh:{K}" if body["channel"] == "iroh" else host_proof.canonical_url_binding(request.host)
        expected_client = host_proof.client_proof(key, body["nonce"], binding)
        assert body["client_proof"] == expected_client
        if mode["kind"] == "mismatch":
            return web.json_response({"ok": True, "proof": "0" * 64})
        return web.json_response({"ok": True, "proof": host_proof.server_proof(key, body["nonce"], binding)})

    peer_app = web.Application()
    peer_app.router.add_post("/api/site/verify", fake_verify)
    async with TestServer(peer_app) as peer_srv:
        peer_url = str(peer_srv.make_url("")).rstrip("/")

        @contextlib.asynccontextmanager
        async def fake_ephemeral(_k, wait=6.0):
            yield peer_url

        monkeypatch.setattr(links, "ephemeral_forward", fake_ephemeral)
        monkeypatch.setattr(temp_hosts, "live", lambda: {"temp1": {"iroh": K2}})

        app = make_app()
        async with TestClient(TestServer(app)) as client:
            r = await client.post("/api/hosts/test", json={"name": "peer1", "iroh": K})
            assert r.status == 200 and (await r.json()) == {"ok": True, "via": "iroh", "name": "peer1"}
            assert seen_auth == [None]
            assert links._route == {} and links._fwd == {}

            # ITEM-36: supplying BOTH valid iroh and unreachable url must NOT save unverified url.
            async def fail_dns(_host, _port, **_kw):
                raise OSError("nxdomain")

            monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", fail_dns)
            r_both = await client.post("/api/linked-hosts", json={"name": "bothbad", "iroh": K, "url": "https://evil.example"})
            assert r_both.status == 400
            assert "url" in (await r_both.json()).get("failed", [])
            assert "bothbad" not in linked_hosts.all_hosts()

            mode["kind"] = "mismatch"
            r = await client.post("/api/hosts/test", json={"name": "peer1", "iroh": K})
            assert (await r.json())["code"] == "auth_mismatch"
            r_save_fail = await client.post("/api/linked-hosts", json={"name": "peer1", "iroh": K})
            assert r_save_fail.status == 400
            assert "peer1" not in linked_hosts.all_hosts()

            mode["kind"] = "redirect"
            r = await client.post("/api/hosts/test", json={"name": "peer1", "iroh": K})
            assert (await r.json())["code"] == "unreachable"

            mode["kind"] = "ok"
            r_temp = await client.post("/api/linked-hosts", json={"name": "temp1", "iroh": K})
            assert r_temp.status == 400
            r_ok = await client.post("/api/linked-hosts", json={"name": "peer1", "iroh": K, "aka": "Peer One"})
            assert r_ok.status == 200 and (await r_ok.json())["ok"] is True

            for bad in ({"url": True}, {"iroh": 123}, {"name": ["x"]}):
                assert (await client.post("/api/hosts/test", json=bad)).status == 400
                assert (await client.post("/api/linked-hosts", json={"name": "p2", **bad})).status == 400

            # ITEM-38: DNS resolving to metadata IP rejected; public IP returns pinned entry.
            async def meta_dns(_host, _port, **_kw):
                return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("169.254.169.254", 443))]

            monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", meta_dns)
            assert (await client.post("/api/hosts/test", json={"name": "dnsbad", "url": "https://rebind.example"})).status == 400

            async def ts_dns(_host, _port, **_kw):
                return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("100.64.0.48", 443))]

            monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", ts_dns)
            pinned = await linked_hosts.resolve_and_check_url("https://good.ts.net")
            assert len(pinned) == 1 and pinned[0]["host"] == "100.64.0.48"
            pr = linked_hosts.PinnedResolver(pinned)
            assert (await pr.resolve("good.ts.net", 443))[0]["host"] == "100.64.0.48"
            with pytest.raises(OSError):
                await pr.resolve("other.ts.net", 443)

            # SafePeerResolver blocks metadata IP (including NAT64) even for non-linked peers.
            spr = linked_hosts.SafePeerResolver()
            monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", meta_dns)
            with pytest.raises(OSError, match="metadata"):
                await spr.resolve("rebind.example", 443)

            async def nat64_meta_dns(_host, _port, **_kw):
                return [(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("64:ff9b::169.254.169.254", 443, 0, 0))]

            monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", nat64_meta_dns)
            with pytest.raises(OSError, match="metadata"):
                await spr.resolve("nat64.example", 443)

            assert (await client.delete("/api/linked-hosts/BOX")).status == 400
            assert (await client.delete("/api/linked-hosts/peer1")).status == 200


@pytest.mark.asyncio
async def test_join_info_auth_enforced_verify_oracle_and_store_sid(env, monkeypatch):
    monkeypatch.setattr(config, "DATA", env / "data")
    weird_key = "secret-'-\u2018-test-key"
    (env / "data" / "host-key").write_text(weird_key + "\n", encoding="utf-8")
    (env / "data" / "iroh.id").write_text(K + "\n", encoding="utf-8")
    monkeypatch.setattr(config, "IROH_ID", env / "data" / "iroh.id")
    monkeypatch.setattr(links, "iroh_id", lambda: K)

    app = make_app()
    async with TestClient(TestServer(app)) as client:
        # ITEM-9 & ITEM-39: join-info returns no-store, no key by default, atomic temp+move commands on local.
        r = await client.post("/api/hosts/join-info", json={})
        assert r.status == 200 and r.headers["Cache-Control"] == "no-store"
        body = await r.json()
        assert body["commands"] == {} and weird_key not in json.dumps(body)

        r_key = await client.post("/api/hosts/join-info", json={"include_key": True})
        assert r_key.status == 200 and r_key.headers["Cache-Control"] == "no-store"
        cmds = (await r_key.json())["commands"]
        assert "umask 077" in cmds["unix"] and "mktemp" in cmds["unix"] and "mv -f" in cmds["unix"] and ";" not in cmds["unix"]
        assert "FromBase64String" in cmds["windows"] and "icacls.exe" in cmds["windows"]
        assert "Move-Item -Force" in cmds["windows"] and "$LASTEXITCODE" in cmds["windows"]
        assert weird_key not in cmds["windows"]

        # ITEM-37 & ITEM-44: /api/site/verify mutual HMAC + binding + uniform 403 + rate limit under auth.enforced() == True.
        monkeypatch.setattr(auth, "enforced", lambda: True)
        monkeypatch.setattr("deck.api.identity.is_local", lambda _req: False)
        monkeypatch.setattr(auth, "device_for", lambda tok, _touch=True: (
            {"id": "d1", "name": "Phone", "pending": False} if tok == "good"
            else {"id": "d2", "name": "Pending", "pending": True} if tok == "pend"
            else None
        ))

        # Unpaired -> 401, pending -> 403, paired -> allowed for /api/hosts/test & public join-info, 403 for include_key.
        assert (await client.post("/api/hosts/test", json={"iroh": K})).status == 401
        assert (await client.post("/api/hosts/test", json={"iroh": K}, cookies={auth.COOKIE: "pend"})).status == 403
        assert (await client.post("/api/hosts/join-info", json={}, cookies={auth.COOKIE: "good"})).status == 200
        assert (await client.post("/api/hosts/join-info", json={"include_key": True}, cookies={auth.COOKIE: "good"})).status == 403
        assert (await client.delete("/api/linked-hosts/nonexistent", cookies={auth.COOKIE: "good"})).status == 404

        # ITEM-45: channel="iroh" rejects non-tunnel loopback (e.g. tailscale serve on config.PORT).
        nonce = "c" * 48
        iroh_binding = f"iroh:{K}"
        cproof = host_proof.client_proof(weird_key, nonce, iroh_binding)
        monkeypatch.setattr(identity, "via_tunnel", lambda _req: False)
        r_iroh_http = await client.post("/api/site/verify", json={"nonce": nonce, "channel": "iroh", "client_proof": cproof})
        assert r_iroh_http.status == 403 and (await r_iroh_http.json()) == {"error": "verification failed"}

        # channel="iroh" succeeds over TUNNEL_PORT, while channel="url" is rejected over the tunnel.
        monkeypatch.setattr(identity, "via_tunnel", lambda _req: True)
        r_v = await client.post("/api/site/verify", json={"nonce": nonce, "channel": "iroh", "client_proof": cproof})
        assert r_v.status == 200 and r_v.headers["Cache-Control"] == "no-store"
        assert (await r_v.json())["proof"] == host_proof.server_proof(weird_key, nonce, iroh_binding)

        pc_binding = "url:pc.ts.net"
        pc_cproof = host_proof.client_proof(weird_key, nonce, pc_binding)
        r_url_tun = await client.post(
            "/api/site/verify", json={"nonce": nonce, "channel": "url", "client_proof": pc_cproof},
            headers={"Host": "pc.ts.net"},
        )
        assert r_url_tun.status == 403 and (await r_url_tun.json()) == {"error": "verification failed"}

        # channel="url" accepts only this host's own configured HTTPS URL/origin bindings.
        monkeypatch.setattr(identity, "via_tunnel", lambda _req: False)
        r_pc = await client.post(
            "/api/site/verify", json={"nonce": nonce, "channel": "url", "client_proof": pc_cproof},
            headers={"Host": "pc.ts.net"},
        )
        assert r_pc.status == 200 and (await r_pc.json())["proof"] == host_proof.server_proof(weird_key, nonce, pc_binding)

        r_pc443 = await client.post(
            "/api/site/verify", json={"nonce": nonce, "channel": "url", "client_proof": pc_cproof},
            headers={"Host": "pc.ts.net:443"},
        )
        assert r_pc443.status == 200

        for forged_host in ("attacker.ts.net", "100.1.2.3", "box.ts.net"):
            forged_binding = host_proof.canonical_url_binding(forged_host)
            forged_cproof = host_proof.client_proof(weird_key, nonce, forged_binding)
            r_forged = await client.post(
                "/api/site/verify", json={"nonce": nonce, "channel": "url", "client_proof": forged_cproof},
                headers={"Host": forged_host},
            )
            assert r_forged.status == 403 and (await r_forged.json()) == {"error": "verification failed"}

        monkeypatch.setenv("DECK_ORIGINS", "https://alt.example:8787")
        alt_binding = "url:alt.example:8787"
        alt_cproof = host_proof.client_proof(weird_key, nonce, alt_binding)
        r_alt = await client.post(
            "/api/site/verify", json={"nonce": nonce, "channel": "url", "client_proof": alt_cproof},
            headers={"Host": "alt.example:8787"},
        )
        assert r_alt.status == 200

        # Wrong binding / reflected request gets uniform 403 (even when host_key is absent).
        bad_cproof = host_proof.client_proof(weird_key, nonce, "url:attacker.example")
        r_bad = await client.post("/api/site/verify", json={"nonce": nonce, "channel": "url", "client_proof": bad_cproof})
        assert r_bad.status == 403 and (await r_bad.json()) == {"error": "verification failed"}

        # Rate limit isolates loopback reverse-proxy peers (rightmost XFF hop) and tunnel callers.
        site_peers._VERIFY_RATE.clear()
        for _ in range(site_peers._VERIFY_MAX):
            r_hit = await client.post(
                "/api/site/verify", json={"nonce": nonce, "channel": "url", "client_proof": pc_cproof},
                headers={"Host": "pc.ts.net", "X-Forwarded-For": "100.64.0.1"},
            )
            assert r_hit.status == 200
        assert (await client.post(
            "/api/site/verify", json={"nonce": nonce, "channel": "url", "client_proof": pc_cproof},
            headers={"Host": "pc.ts.net", "X-Forwarded-For": "100.64.0.1"},
        )).status == 429
        assert (await client.post(
            "/api/site/verify", json={"nonce": nonce, "channel": "url", "client_proof": pc_cproof},
            headers={"Host": "pc.ts.net", "X-Forwarded-For": "1.2.3.4, 100.64.0.1"},
        )).status == 429
        assert (await client.post(
            "/api/site/verify", json={"nonce": nonce, "channel": "url", "client_proof": pc_cproof},
            headers={"Host": "pc.ts.net", "X-Forwarded-For": "100.64.0.2"},
        )).status == 200
        monkeypatch.setattr(identity, "via_tunnel", lambda _req: True)
        assert (await client.post(
            "/api/site/verify", json={"nonce": nonce, "channel": "iroh", "client_proof": cproof},
        )).status == 200
        monkeypatch.setattr(identity, "via_tunnel", lambda _req: False)

        (env / "data" / "host-key").unlink()
        r_nokey = await client.post(
            "/api/site/verify", json={"nonce": nonce, "channel": "url", "client_proof": pc_cproof},
            headers={"Host": "pc.ts.net"},
        )
        assert r_nokey.status == 403 and (await r_nokey.json()) == {"error": "verification failed"}

        # Proxied & config.TEMP blocks remain 403.
        monkeypatch.setattr("deck.api.identity.is_local", lambda _req: True)
        for path in ("/api/hosts/join-info", "/api/hosts/test", "/api/linked-hosts", "/api/site/verify"):
            assert (await client.post(path, json={"nonce": nonce}, headers={"X-Deck-Proxy": "1"})).status == 403
        monkeypatch.setattr(config, "TEMP", True)
        for path in ("/api/hosts/join-info", "/api/hosts/test", "/api/linked-hosts", "/api/site/verify"):
            assert (await client.post(path, json={"nonce": nonce})).status == 403
        assert (await client.delete("/api/linked-hosts/peer1")).status == 403
        monkeypatch.setattr(site, "_state", {**site._state, "role": "follower"})
        assert (await client.post("/api/linked-hosts", json={"name": "x", "iroh": K})).status == 403

    # _PEER_INTERNAL blocks peer proxy access to host management and site/verify.
    for tail in ("api/site/verify", "api/hosts/test", "api/hosts/join-info", "api/linked-hosts", "api/linked-hosts/x"):
        assert site_peers._PEER_INTERNAL.match(tail), tail

    # ITEM-39: _win_user_principal does not cache empty/fallback strings permanently.
    import subprocess
    monkeypatch.setattr(store, "_win_principal", None)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a[0], 1, "", ""))
    monkeypatch.delenv("USERDOMAIN", raising=False)
    monkeypatch.delenv("USERNAME", raising=False)
    assert store._win_user_principal() == ""
    assert store._win_principal is None

    # links.record sanitizes newlines/control characters.
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        links._route[K] = 0
        for _ in range(links.ROUTE_OK):
            links.record(K, True, "bad\r\nname")
    assert "\r" not in buf.getvalue() and "badname" in buf.getvalue()


@pytest.mark.asyncio
async def test_peer_redirects_and_resolvers(env, monkeypatch):
    (env / "data" / "host-key").write_text("redirect-test-key\n", encoding="utf-8")
    hits = {"secret": 0}

    async def redir(_request):
        raise web.HTTPFound(location="/secret")

    async def secret(_request):
        hits["secret"] += 1
        return web.json_response({"ok": True})

    upstream = web.Application()
    upstream.router.add_get("/ws/test", redir)
    upstream.router.add_post("/api/sessions/peer", redir)
    upstream.router.add_get("/api/agent/sessions", redir)
    upstream.router.add_get("/api/models/claude", redir)
    upstream.router.add_post("/api/move-in", redir)
    upstream.router.add_post("/api/git/workspace/receive", redir)
    upstream.router.add_route("*", "/secret", secret)

    resolvers: list[object] = []
    real_connector = aiohttp.TCPConnector

    def spy_connector(*args, **kwargs):
        resolvers.append(kwargs.get("resolver"))
        return real_connector(*args, **kwargs)

    async with TestServer(upstream) as up_srv:
        up_url = str(up_srv.make_url("")).rstrip("/")
        peer_row = {"name": "Box", "url": up_url, "current": False}
        me_row = {"name": "pc", "url": "https://pc.ts.net", "current": True}
        monkeypatch.setattr(host_list, "peers", lambda: [peer_row])
        monkeypatch.setattr(host_list, "hosts", lambda: {"hosts": [me_row, peer_row]})
        monkeypatch.setattr(site, "order", lambda: ["Box"])
        monkeypatch.setattr(site, "host_of", lambda n: peer_row if n == "Box" else None)
        monkeypatch.setattr(sessions, "agent_sessions_gate", lambda: None)
        monkeypatch.setattr(sessions, "_current_sessions", lambda _app: asyncio.sleep(0, result=[]))
        monkeypatch.setattr(agent_models, "model_cache", {})
        monkeypatch.setattr(agent_models, "load_model_cache", lambda: None)

        async def no_local_models(_kind):
            return None

        monkeypatch.setattr(agent_models, "local_models", no_local_models)

        app = make_app()
        async with TestClient(TestServer(app)) as client:
            r_ws = await client.get("/peer/Box/ws/test", headers={"Upgrade": "websocket", "Connection": "Upgrade"})
            assert r_ws.status == 502

            await live.push_to_peers(app, [])
            r_agent = await client.get("/api/agent/sessions")
            assert r_agent.status == 200
            payload, status = await peer_models.agent_models_payload("claude", app["peer_http"])
            assert status == 503 and "error" in payload

            monkeypatch.setattr(aiohttp, "TCPConnector", spy_connector)
            resolvers.clear()
            with pytest.raises(ValueError):
                await session_move._post(f"{up_url}/api/move-in", b"x", "Box")
            with pytest.raises(ValueError):
                await git_workspace._post_workspace(peer_row, "Box", {}, b"x")
            assert len(resolvers) == 2
            assert all(isinstance(r, linked_hosts.SafePeerResolver) for r in resolvers)
            assert hits["secret"] == 0
