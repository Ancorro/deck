"""The site's routes on a running server: snapshots, deprecated journal 410, handover replay, and follower forwarding."""
import asyncio
import json
import time

import pytest

from deck import auth, config, server, sessions, settings, shelf, site
from deck.api import access


@pytest.fixture
async def node(aiohttp_client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "CHAT_DIR", tmp_path / "chat")
    (tmp_path / "chat").mkdir()
    monkeypatch.setenv("DECK_ORIGINS", "https://good.example")
    monkeypatch.setattr(site, "_state", {"role": "follower", "rev": 0, "since": 0.0, "misses": {}, "last_seen": {},
                                        "caught_up": False, "synced_from": ""})

    async def idle(app):
        await asyncio.Event().wait()
    monkeypatch.setattr(site, "loop", idle)
    monkeypatch.setattr(auth, "host_key", lambda: "k-test")
    monkeypatch.setattr(auth, "is_host", lambda a: a == "Bearer k-test")
    monkeypatch.setattr(access, "is_local", lambda r: True)
    return await aiohttp_client(server.make_app()), tmp_path


HOST = {"Authorization": "Bearer k-test"}


async def test_snapshot_pull_and_push(node):
    client, data = node
    (data / "buttons.json").write_text("[]")
    site.bump("buttons.json")

    r = await client.get("/api/site/snapshot", headers=HOST)
    assert r.status == 200 and r.headers["Content-Type"].startswith("application/gzip")
    snap = await r.read()

    # A push from a writer overwrites follower state via POST /api/site/snapshot.
    (data / "shelf-files").mkdir()
    (data / "shelf-files" / "stale.txt").write_text("old")
    r = await client.post("/api/site/snapshot", data=snap, headers=HOST)
    assert r.status == 200 and (await r.json())["rev"] == 1
    assert not (data / "shelf-files" / "stale.txt").exists()


async def test_site_answer_for_the_page_and_a_writer_refuses_pushes(node):
    import io
    import tarfile

    client, _ = node
    r = await client.get("/api/site")
    s = await r.json()
    assert s["role"] == "follower" and s["me"] == config.HOST_NAME and "order" in s
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz"):
        pass
    empty_tar = buf.getvalue()
    assert (await client.post("/api/site/replay", data=empty_tar,
                              headers={**HOST, "Content-Type": "application/gzip"})).status == 409
    site.become_writer()
    assert (await (await client.get("/api/site")).json())["role"] == "writer"
    assert (await client.post("/api/site/snapshot", data=b"", headers=HOST)).status == 409
    assert (await client.post("/api/site/replay", data=empty_tar,
                              headers={**HOST, "Content-Type": "application/gzip"})).status == 200


async def test_a_follower_forwards_a_clients_write_to_the_writer(node, monkeypatch):
    client, data = node
    forwarded = []

    class R:
        status = 200
        headers = {"Content-Type": "application/json"}
        async def read(self): return b'{"forwarded": true}'
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

    class HTTP:
        async def close(self): pass
        def request(self, method, url, **kw):
            forwarded.append((method, url, dict(kw.get("headers") or {}), kw.get("data")))
            return R()

    monkeypatch.setattr(settings, "hosts", lambda: {"hosts": [{"name": "w", "url": "http://w", "current": False},
                                                          {"name": config.HOST_NAME, "url": "http://me", "current": True}]})
    site._state["last_seen"]["w"] = {"role": "writer", "ready": True, "at": time.time()}
    monkeypatch.setattr(site, "above", lambda name="": ["w"])
    await client.app["peer_http"].close()
    client.app._state["peer_http"] = HTTP()
    r = await client.put("/api/settings", json={"alias": "x"})
    assert r.status == 200 and (await r.json()) == {"forwarded": True}
    assert forwarded[0][:2] == ("PUT", "http://w/api/settings")
    assert not (data / "settings.json").exists()
    assert (await client.get("/api/sessions")).status == 200 and len(forwarded) == 1

    # Locked API contract: shelf-arrange, pair/claim, pair/decide forward to writer on followers.
    await client.post("/api/shelf-arrange", json={})
    await client.post("/api/pair/claim", json={"code": "1234", "name": "Phone"})
    await client.post("/api/pair/decide", json={"code": "1234", "allow": True})
    assert [u for _, u, _, _ in forwarded[1:]] == [
        "http://w/api/shelf-arrange", "http://w/api/pair/claim", "http://w/api/pair/decide"
    ]
    assert "X-Deck-Approver" in forwarded[-1][2]


async def test_follower_shelf_pin_enriches_meta_and_sets_local_session_project(node, monkeypatch):
    client, _ = node
    forwarded, proj_calls = [], []

    class R:
        status = 200
        headers = {"Content-Type": "application/json"}
        async def read(self): return b'{"id": "i1"}'
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

    class HTTP:
        async def close(self): pass
        def request(self, method, url, **kw):
            forwarded.append((url, json.loads(kw["data"])))
            return R()

    monkeypatch.setattr(settings, "hosts", lambda: {"hosts": [{"name": "w", "url": "http://w", "current": False},
                                                          {"name": config.HOST_NAME, "url": "http://me", "current": True}]})
    site._state["last_seen"]["w"] = {"role": "writer", "ready": True, "at": time.time()}
    monkeypatch.setattr(site, "above", lambda name="": ["w"])
    monkeypatch.setattr(sessions, "session_exists", lambda s: s == "deck-1")
    monkeypatch.setattr(sessions, "session_meta", lambda s: {"project": f"proj:{s}"} if s == "deck-1" else {})
    monkeypatch.setattr(sessions, "set_session_project", lambda s, folder="": proj_calls.append((s, folder)))
    await client.app["peer_http"].close()
    client.app._state["peer_http"] = HTTP()

    r = await client.post("/api/shelf/pin", json={
        "url": "https://example.com", "title": "Main", "main": True, "session": "deck-1", "folder": "/repo",
    })
    assert r.status == 200 and proj_calls == [("deck-1", "/repo")]
    assert len(forwarded) == 1 and forwarded[0][0] == "http://w/api/shelf/pin"
    assert forwarded[0][1]["meta"] == {"project": "proj:deck-1"}


async def test_writer_put_shelf_text_updates_shelf_json_metadata(node):
    client, data = node
    site.become_writer()
    doc = data / "local.md"
    doc.write_text("old", encoding="utf-8")
    it = shelf.link_file({"path": str(doc), "title": "Local"}, info={
        "file": {"name": "local.md", "type": "text/markdown", "size": 3, "path": str(doc), "mtime": 1.0,
                 "host": config.HOST_NAME, "linked": True},
        "text": "old",
    })
    r = await client.put(f"/api/shelf/{it['id']}/text", json={"text": "updated content"})
    assert r.status == 200
    assert doc.read_text(encoding="utf-8") == "updated content"
    stored = json.loads((data / "shelf.json").read_text(encoding="utf-8"))
    rec = next(x for x in stored if x["id"] == it["id"])
    assert rec["text"] == "updated content" and rec["file"]["size"] == len(b"updated content")


async def test_a_follower_with_no_writer_refuses_a_shared_write(node, monkeypatch):
    client, data = node
    monkeypatch.setattr(settings, "hosts", lambda: {"hosts": [{"name": "w", "url": "http://w", "current": False},
                                                          {"name": config.HOST_NAME, "url": "http://me", "current": True}]})
    site._state["last_seen"].pop("w", None)
    monkeypatch.setattr(site, "above", lambda name="": ["w"])
    r = await client.put("/api/settings", json={"alias": "x"})
    assert r.status == 503 and (await r.json())["retry"] is True
    assert not (data / "settings.json").exists()
    assert (await client.get("/api/sessions")).status == 200


async def test_a_followers_file_link_reaches_the_writer_with_the_file_read_here(node, monkeypatch, tmp_path):
    client, _ = node
    sent = []

    class R:
        status = 200
        headers = {"Content-Type": "application/json"}
        async def read(self): return b'{"forwarded": true}'
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

    class HTTP:
        async def close(self): pass
        def request(self, method, url, **kw):
            sent.append((url, json.loads(kw["data"])))
            return R()

    monkeypatch.setattr(settings, "hosts", lambda: {"hosts": [{"name": "w", "url": "http://w", "current": False},
                                                          {"name": config.HOST_NAME, "url": "http://me", "current": True}]})
    site._state["last_seen"]["w"] = {"role": "writer", "ready": True, "at": time.time()}
    monkeypatch.setattr(site, "above", lambda name="": ["w"])
    await client.app["peer_http"].close()
    client.app._state["peer_http"] = HTTP()
    doc = tmp_path / "paper" / "notes.md"
    doc.parent.mkdir()
    doc.write_text("# Notes\n")
    r = await client.post("/api/shelf/link", json={"path": str(doc), "title": "Notes"})
    assert r.status == 200 and len(sent) == 1
    url, body = sent[0]
    assert url == "http://w/api/shelf/link" and body["path"] == str(doc)
    assert body["info"]["file"] == {**body["info"]["file"], "host": config.HOST_NAME, "path": str(doc.resolve()),
                                    "linked": True, "type": "text/markdown"}
    assert body["info"]["text"] == "# Notes\n"
    r = await client.post("/api/shelf/link", json={"path": str(tmp_path / "gone.pdf")})
    assert r.status == 400 and len(sent) == 1
    site.become_writer()
    info = {"file": {"name": "paper.pdf", "type": "application/pdf", "size": 9, "host": "other-pc",
                     "path": "/elsewhere/paper.pdf", "mtime": 1.0}, "text": "(linked file)"}
    r = await client.post("/api/shelf/link", json={"path": "/elsewhere/paper.pdf", "title": "Paper", "info": info},
                          headers=HOST)
    it = await r.json()
    assert r.status == 200 and it["file"]["host"] == "other-pc" and it["file"]["linked"] and it["title"] == "Paper"
    again = await (await client.post("/api/shelf/link", json={"path": "/elsewhere/paper.pdf", "info": info},
                                     headers=HOST)).json()
    assert again["id"] == it["id"]
    assert (await client.post("/api/shelf/link", json={"path": "/elsewhere/paper.pdf", "info": info})).status == 400


async def test_removed_offer_and_goal_routes_are_404(node):
    client, _ = node
    site.become_writer()
    assert (await client.post("/api/site/offer", json={"entries": []}, headers=HOST)).status == 404
    assert (await client.get("/api/screen/goal")).status == 404
    assert (await client.get("/api/codex/models")).status == 404


async def test_follower_settings_split_per_node_and_forward_shared(node, monkeypatch):
    client, _ = node
    forwarded = []

    class R:
        status = 200
        headers = {"Content-Type": "application/json"}
        async def read(self): return b'{"alias": "Deck"}'
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

    class HTTP:
        async def close(self): pass
        def request(self, method, url, **kw):
            forwarded.append((url, json.loads(kw["data"])))
            return R()

    monkeypatch.setattr(settings, "hosts", lambda: {"hosts": [{"name": "w", "url": "http://w", "current": False},
                                                          {"name": config.HOST_NAME, "url": "http://me", "current": True}]})
    site._state["last_seen"]["w"] = {"role": "writer", "ready": True, "at": time.time()}
    monkeypatch.setattr(site, "above", lambda name="": ["w"])
    await client.app["peer_http"].close()
    client.app._state["peer_http"] = HTTP()

    r = await client.put("/api/settings", json={"led": "#112233", "hosting": False, "alias": "Deck"})
    assert r.status == 200
    local = settings.load_settings()
    assert local["led"] == "#112233" and local["hosting"] is False
    assert forwarded == [("http://w/api/settings", {"alias": "Deck"})]


async def test_pair_claim_sets_secure_cookie_from_forwarded_client_host(node, monkeypatch):
    client, _ = node
    captured = {}

    class R:
        status = 200
        headers = {"Content-Type": "application/json"}
        async def read(self): return b'{"ok": true}'
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

    class HTTP:
        async def close(self): pass
        def request(self, method, url, **kw):
            captured["url"] = url
            captured["headers"] = kw["headers"]
            return R()

    monkeypatch.setattr(settings, "hosts", lambda: {"hosts": [{"name": "w", "url": "http://w", "current": False},
                                                          {"name": config.HOST_NAME, "url": "http://me", "current": True}]})
    site._state["last_seen"]["w"] = {"role": "writer", "ready": True, "at": time.time()}
    monkeypatch.setattr(site, "above", lambda name="": ["w"])
    await client.app["peer_http"].close()
    client.app._state["peer_http"] = HTTP()

    r = await client.post("/api/pair/claim", json={"code": "1234", "name": "Phone"},
                          headers={"Host": "me.ts.net", "X-Forwarded-Proto": "https"})
    assert r.status == 200 and captured["url"] == "http://w/api/pair/claim"
    assert captured["headers"]["X-Deck-Client-Host"] == "me.ts.net"
    assert captured["headers"]["X-Forwarded-Proto"] == "https"

    # On the writer receiving the forwarded request from a follower, Secure uses the forwarded client host/proto.
    site.become_writer()
    code = auth.new_code("host")["code"]
    r2 = await client.post("/api/pair/claim", json={"code": code, "name": "Phone"},
                           headers={**HOST, "X-Deck-Client-Host": "me.ts.net", "X-Forwarded-Proto": "https"})
    assert r2.status == 200
    assert "Secure" in r2.headers.get("Set-Cookie", "")


async def test_follower_forwards_pair_start_and_plugin_toggle(node, monkeypatch):
    from deck import plugins as plugin_mgr
    client, _ = node
    seen_req = []

    class R:
        def __init__(self, body: bytes):
            self.status = 200
            self.headers = {"Content-Type": "application/json"}
            self._body = body
        async def read(self): return self._body
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

    class HTTP:
        async def close(self): pass
        def request(self, method, url, **kw):
            seen_req.append((method, url, kw.get("data")))
            if url.endswith("/api/pair/start"):
                return R(b'{"code": "9999", "expires": 300, "name": "writer-name"}')
            return R(b'{"plugin": {"id": "alpha", "enabled": false}}')

    monkeypatch.setattr(settings, "hosts", lambda: {"hosts": [{"name": "w", "url": "http://w", "current": False},
                                                          {"name": config.HOST_NAME, "url": "http://me", "current": True}]})
    site._state["last_seen"]["w"] = {"role": "writer", "ready": True, "at": time.time()}
    monkeypatch.setattr(site, "above", lambda name="": ["w"])
    await client.app["peer_http"].close()
    client.app._state["peer_http"] = HTTP()

    rp = await client.post("/api/pair/start")
    assert rp.status == 200
    pdata = await rp.json()
    assert pdata["code"] == "9999" and pdata["name"] == config.HOST_NAME
    assert any(u == "http://w/api/pair/start" for _, u, _ in seen_req)

    monkeypatch.setattr(plugin_mgr, "get_plugin", lambda _pid: {"id": "alpha", "enabled": True})
    rt = await client.post("/api/plugins/alpha/toggle", json={"enabled": False})
    assert rt.status == 200
    assert any(u == "http://w/api/plugins/alpha/toggle" for _, u, _ in seen_req)



async def test_corrupt_snapshot_or_replay_tar_returns_400(node):
    client, _ = node
    r_snap = await client.post("/api/site/snapshot", data=b"not-a-gzip-tar", headers=HOST)
    assert r_snap.status == 400

    site.become_writer()
    r_rep = await client.post(
        "/api/site/replay",
        data=b"not-a-gzip-tar",
        headers={**HOST, "Content-Type": "application/gzip"},
    )
    assert r_rep.status == 400
