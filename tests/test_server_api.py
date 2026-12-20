"""The API package as a whole: every route module registers, and the page's parts are served joined in order."""
import asyncio
import json
import re

import pytest

from deck import config, server, site
from deck.api import host as host_api
from deck.api import terminal as terminal_api
from deck.api.app import ROUTE_MODULES


@pytest.fixture
async def client(aiohttp_client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    # This node is the writer from the start: the site loop would make it one only a moment after the app starts (a
    # race), and on a host whose inventory lists other hosts, never; shared writes then answer 503 "retry"
    monkeypatch.setattr(site, "_state", {"role": "writer", "rev": 0, "since": 0.0, "misses": {}, "last_seen": {}})

    async def idle(app):
        await asyncio.Event().wait()
    monkeypatch.setattr(site, "loop", idle)
    return await aiohttp_client(server.make_app())


def test_every_route_module_registers_distinct_paths():
    seen = {}
    for m in ROUTE_MODULES:
        routes = m.routes()
        assert routes, m.__name__
        for r in routes:
            key = (getattr(r, "method", "STATIC"), getattr(r, "path", None) or r.prefix)
            assert key not in seen, f"{m.__name__} and {seen[key]} both register {key}"
            seen[key] = m.__name__
    # host must precede terminal so literal /ws/transcribe isn't shadowed on aiohttp 3.8, and no module after
    # host registers a conflicting /static route.
    host_idx = ROUTE_MODULES.index(host_api)
    assert host_idx < ROUTE_MODULES.index(terminal_api)
    assert not any(key[0] == "STATIC" and str(key[1]).startswith("/static")
                   for m in ROUTE_MODULES[host_idx + 1:] for key in seen if seen[key] == m.__name__)


async def test_page_settings_and_script_answer(client):
    assert (await client.get("/")).status == 200
    r = await client.get("/api/settings")
    assert r.status == 200 and "agent" in await r.json()
    r = await client.get("/static/app/14-start.js")
    assert r.status == 200
    assert (await client.get("/static/app.js")).status == 404


def test_script_parts_match_the_folder_and_load_as_es_modules():
    files = sorted(p.stem for p in host_api.APP_PARTS.glob("*.js"))
    assert files[0].endswith("core") and files[-1].endswith("start")
    assert all(re.fullmatch(r"\d\d-[a-z]+", f) for f in files)
    assert json.loads((host_api.APP_PARTS / "package.json").read_text(encoding="utf-8")) == {"type": "module"}
    index_html = (host_api.STATIC / "index.html").read_text(encoding="utf-8")
    assert '<script type="module" src="/static/app/14-start.js"></script>' in index_html


async def test_page_and_lists_go_gzipped(client):
    # "deck laggy to open": the script, style and lists went uncompressed on every open
    for path in ("/", "/static/app/07-chat.js", "/static/style.css", "/api/settings"):
        r = await client.get(path, headers={"Accept-Encoding": "gzip"})
        assert r.status == 200 and r.headers.get("Content-Encoding") == "gzip", path
        assert await r.read()  # decompressed by the client
    r = await client.get("/static/app/07-chat.js", headers={"Accept-Encoding": "identity"})  # not asked for: as is
    assert "Content-Encoding" not in r.headers and len(await r.read()) > 20_000
    r = await client.get("/static/icon.svg", headers={"Accept-Encoding": "gzip", "Range": "bytes=0-9"})
    assert "Content-Encoding" not in r.headers


async def test_shelf_list_cuts_every_long_text(client):
    long = "x" * 10_000
    from deck import shelf
    turn = shelf.add({"kind": "turn", "text": long}, {})
    short = shelf.add({"kind": "turn", "text": "hi"}, {})
    gone = shelf.add({"kind": "turn", "text": long}, {})
    shelf.delete(gone["id"], False)  # a trashed one too: it came whole before
    items = {it["id"]: it for it in await (await client.get("/api/shelf")).json()}
    for i in (turn["id"], gone["id"]):
        assert len(items[i]["text"]) == 3000 and items[i]["cut"] == 10_000
    assert items[short["id"]]["text"] == "hi" and "cut" not in items[short["id"]]
    assert (await (await client.get(f"/api/shelf/{turn['id']}")).json())["text"] == long



async def test_shelf_note_starts_empty_and_saves_its_text(client):
    # + Note (user 2026-12-11: "Let me add item to the shelf, Right now it does not open a text editor"): an empty
    # document with a title is a new note; the reader's editor saves its text through the shelf's text route
    r = await client.post("/api/shelf", json={"kind": "doc", "text": "", "title": "Note 2026-12-11 11.40.md"})
    assert r.status == 200
    note = await r.json()
    assert note["kind"] == "doc" and note["text"] == "" and "file" not in note
    r = await client.put(f"/api/shelf/{note['id']}/text", json={"text": "# Plan\n\nfirst line"})
    assert r.status == 200 and (await r.json())["text"] == "# Plan\n\nfirst line"
    got = await (await client.get(f"/api/shelf/{note['id']}")).json()
    assert got["text"] == "# Plan\n\nfirst line" and got["title"] == "Note 2026-12-11 11.40.md"
    # Still refused: an empty turn, and an empty document with no title
    assert (await client.post("/api/shelf", json={"kind": "turn", "text": ""})).status == 400
    assert (await client.post("/api/shelf", json={"kind": "doc", "text": "  "})).status == 400

async def test_board_posts_updates_by_key_and_removes(client):
    # A session posts cards; the same session and key update its card in place and bring it to the top
    r = await client.post("/api/board", json={"title": "Run 1", "text": "epoch 1", "kind": "status", "key": "run1",
                                               "session": "s1"})
    first = await r.json()
    assert r.status == 200 and first["kind"] == "status"
    await client.post("/api/board", json={"title": "Done", "kind": "note", "session": "s2"})
    r = await client.post("/api/board", json={"title": "Run 1", "text": "epoch 2", "kind": "status", "key": "run1",
                                               "session": "s1"})
    assert (await r.json())["id"] == first["id"]
    cards = await (await client.get("/api/board")).json()
    assert [c["text"] for c in cards] == ["epoch 2", ""] and cards[0]["first"] == first["at"]
    # another session's same key is its own card
    await client.post("/api/board", json={"title": "x", "key": "run1", "session": "s3"})
    assert len(await (await client.get("/api/board")).json()) == 3
    # a project's card (status-<repo>) is shared: another session in the project updates it
    proj = await (await client.post("/api/board", json={"title": "repo", "text": "a", "kind": "status",
                                                        "key": "status-repo", "session": "s1"})).json()
    r = await client.post("/api/board", json={"title": "repo", "text": "b", "kind": "status", "key": "status-repo",
                                               "session": "s4"})
    assert (await r.json())["id"] == proj["id"]
    await client.delete(f"/api/board/{proj['id']}?forever=1")
    for bad in ({}, {"title": "t", "kind": "loud"}, {"title": "t", "url": "javascript:alert(1)"}, {"kind": "link", "title": "t"}):
        assert (await client.post("/api/board", json=bad)).status == 400
    await client.delete(f"/api/board/{first['id']}")  # to the trash can, restorable
    trashed = next(c for c in await (await client.get("/api/board")).json() if c["id"] == first["id"])
    assert trashed["deleted"]
    await client.post(f"/api/board/{first['id']}/restore")
    assert "deleted" not in next(c for c in await (await client.get("/api/board")).json() if c["id"] == first["id"])
    await client.delete(f"/api/board/{first['id']}?forever=1")
    assert first["id"] not in [c["id"] for c in await (await client.get("/api/board")).json()]
    assert (await client.post("/api/board/clear")).status in (404, 405)  # persistent: no clear all (user)


async def test_board_cards_stay_where_pinned(client):
    card = await (await client.post("/api/board", json={"title": "t", "key": "k", "session": "s"})).json()
    assert (await client.put(f"/api/board/{card['id']}", json={"x": 400, "y": -5, "z": 3})).status == 200
    await client.post("/api/board", json={"title": "t2", "key": "k", "session": "s"})  # an update keeps its spot
    c = (await (await client.get("/api/board")).json())[0]
    assert (c["title"], c["x"], c["y"], c["z"]) == ("t2", 400, 0, 3)
    await client.put(f"/api/board/{card['id']}", json={"s": 0.1})  # pinched small: held to the smallest size
    c = (await (await client.get("/api/board")).json())[0]
    assert (c["s"], c["x"]) == (0.3, 400)


async def test_board_list_ticks_and_link_type(client):
    lst = await (await client.post("/api/board", json={"kind": "list", "title": "Todo", "text": "a\nb"})).json()
    await client.put(f"/api/board/{lst['id']}", json={"tick": 1})
    await client.put(f"/api/board/{lst['id']}", json={"tick": 9})  # out of range: nothing
    cards = await (await client.get("/api/board")).json()
    assert cards[0]["text"] == "a\n[x] b"
    await client.put(f"/api/board/{lst['id']}", json={"tick": 1})
    assert (await (await client.get("/api/board")).json())[0]["text"] == "a\nb"
    link = await (await client.post("/api/board", json={"url": "https://example.com/x"})).json()
    assert (link["kind"], link["title"]) == ("link", "example.com")
    assert (await client.post("/api/board", json={"kind": "result", "text": "r"})).status == 400


async def test_skills_list_read_and_save(client, tmp_path, monkeypatch):
    src = tmp_path / "skills" / "demo"
    src.mkdir(parents=True)
    (src / "SKILL.md").write_bytes(b"---\nname: demo\ndescription: A demo.\n---\nhi\n")
    monkeypatch.setattr(config, "SKILLS", tmp_path / "skills")
    got = await (await client.get("/api/skills")).json()
    assert got["skills"] == [{"name": "demo", "description": "A demo.", "files": ["SKILL.md"]}]
    r = await client.get("/api/skills/file", params={"path": "demo/SKILL.md"})
    assert (await r.json())["text"].endswith("hi\n")
    assert (await client.put("/api/skills/file", json={"path": "demo/SKILL.md", "text": "changed\n"})).status == 200
    assert (src / "SKILL.md").read_bytes() == b"changed\n"
    assert (await client.get("/api/skills/file", params={"path": "demo/../../x.md"})).status == 400
    assert (await client.put("/api/skills/file", json={"path": "../config.json", "text": "x"})).status == 400
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "AGENTS.md").write_bytes(b"# fleet rules\n")
    (notes / "secrets.enc.yaml").write_bytes(b"nope\n")
    monkeypatch.setattr(config, "NOTES", notes)
    got_notes = await (await client.get("/api/skills")).json()
    assert got_notes["notes"]["files"] == ["AGENTS.md"]
    r_agents = await client.get("/api/skills/file", params={"path": "@notes/AGENTS.md"})
    assert r_agents.status == 200 and (await r_agents.json())["text"] == "# fleet rules\n"
    assert (await client.get("/api/skills/stat", params={"path": "@notes/AGENTS.md"})).status == 200
    assert (await client.get("/api/skills/file", params={"path": "@notes/secrets.enc.yaml"})).status == 400


async def test_script_hands_files_to_the_device_that_pressed_it(client, tmp_path, monkeypatch):
    # A script key's DECK_OUT files: listed with its output, fetched as a download, and marked once a window saved one
    # (user 2026-11-23: the X video key "should try to go to the client machine, (drive if cant)")
    from deck import sessions
    monkeypatch.setattr(sessions, "session_exists", lambda name: True)
    monkeypatch.setattr(sessions, "session_output", lambda name: "done\n")
    assert await (await client.get("/api/sessions/deck-a/text")).json() == {"text": "done\n"}  # no folder: no files
    out = config.run_files("deck-a")
    out.mkdir(parents=True)
    (out / "clip 1.mp4").write_bytes(b"video")
    (out / ".clip 2.mp4.part").write_bytes(b"half")  # still being written: not offered
    (tmp_path / "secret.txt").write_bytes(b"x")
    r = await (await client.get("/api/sessions/deck-a/text")).json()
    assert r["files"] == [{"file": "clip 1.mp4", "size": 5}]
    r = await client.get("/api/sessions/deck-a/files/clip%201.mp4")
    assert r.status == 200 and await r.read() == b"video"
    assert r.headers["Content-Type"] == "application/octet-stream" and r.headers["Content-Disposition"].startswith("attachment")
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    for bad in ("..%2Fsecret.txt", ".clip%202.mp4.part", "nope.mp4", "%2E%2E"):
        assert (await client.get(f"/api/sessions/deck-a/files/{bad}")).status == 404, bad
    assert sessions.run_file("..", "deck-a.files") is None and sessions.run_file("a/b", "x") is None
    assert (await client.post("/api/sessions/deck-a/files/nope.mp4/saved")).status == 404
    assert (await client.post("/api/sessions/deck-a/files/clip%201.mp4/saved")).status == 200
    assert (out / ".clip 1.mp4.saved").exists()  # what the script waits for
    assert "files" not in await (await client.get("/api/sessions/deck-a/text")).json()  # saved: offered no more


async def test_origin_guard_checks_all_websocket_upgrades(client):
    evil = {"Origin": "https://evil.example"}
    ws_hdr = {"Upgrade": "websocket", "Connection": "Upgrade"}
    assert (await client.get("/vnc/websockify", headers={**evil, **ws_hdr})).status == 403
    assert (await client.get("/api/sessions/stream", headers={**evil, **ws_hdr})).status == 403


async def test_peer_proxy_blocks_traversal_internal_routes_and_preserves_headers(client, monkeypatch):
    from yarl import URL

    from deck import auth, settings
    monkeypatch.setattr(auth, "host_key", lambda: "k-test")
    monkeypatch.setattr(settings, "hosts", lambda: {"hosts": [
        {"name": config.HOST_NAME, "url": "http://me", "current": True},
        {"name": "p", "url": "http://peer.invalid", "current": False},
    ]})

    for bad in ("/peer/p/api/%2e%2e/api/site/snapshot", "/peer/p/api/..%5csecret"):
        assert (await client.get(URL(bad, encoded=True))).status == 404
    for internal in ("/peer/p/api/site/snapshot", "/peer/p/api/site/replay",
                     "/peer/p/api/move-in", "/peer/p/api/sessions/peer"):
        assert (await client.get(internal)).status == 403

    # Requests carrying X-Deck-Proxy cannot access host_only endpoints.
    assert (await client.get("/api/site/snapshot", headers={"Authorization": "Bearer k-test", "X-Deck-Proxy": "1"})).status == 403

    seen_req = {}

    class R:
        status = 200
        headers = {
            "Content-Type": "text/plain",
            "Content-Disposition": 'attachment; filename="out.txt"',
            "X-Content-Type-Options": "nosniff",
        }
        async def read(self): return b"hi"
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

    class HTTP:
        async def close(self): pass
        def request(self, method, url, **kw):
            seen_req.update(url=url, headers=kw["headers"])
            return R()

    await client.app["peer_http"].close()
    client.app._state["peer_http"] = HTTP()
    r = await client.get("/peer/p/api/sessions/s1/files/out.txt")
    assert r.status == 200 and seen_req["headers"].get("X-Deck-Proxy") == "1"
    assert r.headers["Content-Disposition"] == 'attachment; filename="out.txt"'
    assert r.headers["X-Content-Type-Options"] == "nosniff"


async def test_shelf_file_adds_sandbox_csp_and_forces_html_attachment(client, tmp_path):
    from deck import shelf
    f = tmp_path / "note.html"
    f.write_text("<script>alert(1)</script>", encoding="utf-8")
    it = shelf.link_file({"path": str(f), "title": "HTML"}, info={
        "file": {"name": "note.html", "type": "text/html", "size": 24, "path": str(f), "mtime": 1.0,
                 "host": config.HOST_NAME, "linked": True},
        "text": "",
    })
    r = await client.get(f"/api/shelf/{it['id']}/file")
    assert r.status == 200
    assert r.headers["Content-Security-Policy"] == "sandbox; default-src 'none'; frame-ancestors 'none'"
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["Content-Type"].startswith("application/octet-stream")
    assert r.headers["Content-Disposition"].startswith("attachment;")


async def test_hosting_false_blocks_logins_restore_and_move_in(client):
    from deck import settings
    settings.save_settings({"hosting": False})
    assert (await client.post("/api/logins/claude", json={})).status == 409
    assert (await client.post("/api/session-trash/x/restore", json={})).status == 409
    assert (await client.post("/api/move-in", data=b"{}")).status == 409


async def test_read_json_obj_rejects_malformed_or_non_dict_json(client):
    r1 = await client.put("/api/settings", data=b"{bad", headers={"Content-Type": "application/json"})
    assert r1.status == 400
    r2 = await client.put("/api/settings", data=b"[1, 2]", headers={"Content-Type": "application/json"})
    assert r2.status == 400


async def test_peer_proxy_blocks_obfuscated_internal_paths_and_uses_dummy_cookie_jar(client, monkeypatch):
    import aiohttp

    from deck import settings

    assert isinstance(client.app["peer_http"].cookie_jar, aiohttp.DummyCookieJar)
    monkeypatch.setattr(
        settings,
        "hosts",
        lambda: {"hosts": [{"name": "p", "url": "http://127.0.0.1:9", "current": False}]},
    )
    for bad in ("/peer/p/api/./site/snapshot", "/peer/p//api/host-key", "/peer/p/api/%2e/site/snapshot"):
        r = await client.get(bad)
        assert r.status in (403, 404)


async def test_session_routes_reject_traversal_and_backslash(client):
    for bad in ("%5Cevil", "..%5Cevil"):
        assert (await client.post(f"/api/sessions/{bad}/upload", data=b"x")).status == 404
        assert (await client.get(f"/ws/{bad}")).status == 404


async def test_shelf_file_csp_for_pdf_vs_docx_and_skill_shelf_stat(client, tmp_path):
    from deck import shelf

    pdf_f = tmp_path / "doc.pdf"
    pdf_f.write_bytes(b"%PDF-1.4\n")
    pdf_it = shelf.link_file({"path": str(pdf_f), "title": "PDF"}, info={
        "file": {"name": "doc.pdf", "type": "application/pdf", "size": 9, "path": str(pdf_f), "mtime": 1.0,
                 "host": config.HOST_NAME, "linked": True},
        "text": "",
    })
    r_pdf = await client.get(f"/api/shelf/{pdf_it['id']}/file")
    assert r_pdf.status == 200
    assert r_pdf.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert r_pdf.headers["Content-Security-Policy"] == "default-src 'none'; object-src 'self'; frame-ancestors 'self'"
    assert r_pdf.headers["Content-Disposition"] == "inline"

    docx_f = tmp_path / "doc.docx"
    docx_f.write_bytes(b"PK\x03\x04")
    docx_it = shelf.link_file({"path": str(docx_f), "title": "DOCX"}, info={
        "file": {"name": "doc.docx", "type": shelf.DOCX, "size": 4, "path": str(docx_f), "mtime": 1.0,
                 "host": config.HOST_NAME, "linked": True},
        "text": "",
    })
    r_docx = await client.get(f"/api/shelf/{docx_it['id']}/file")
    assert r_docx.status == 200
    assert r_docx.headers["Content-Type"].startswith("application/octet-stream")
    assert r_docx.headers["Content-Disposition"].startswith("attachment;")

    nl = shelf.add({"kind": "nl", "text": "hello world"})
    r_nl_mtime = await client.get(f"/api/shelf/{nl['id']}/mtime")
    assert r_nl_mtime.status == 200
    nl_stat = await r_nl_mtime.json()
    assert "mtime" in nl_stat and nl_stat["size"] == len(b"hello world")

    skills_dir = tmp_path / "skills"
    (skills_dir / "demo").mkdir(parents=True)
    (skills_dir / "demo" / "SKILL.md").write_text("---\nname: demo\n---\nbody\n", encoding="utf-8")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(config, "SKILLS", skills_dir)
        r_skill = await client.get("/api/skills/stat", params={"path": "demo/SKILL.md"})
        assert r_skill.status == 200
        sk_stat = await r_skill.json()
        assert sk_stat["mtime"] > 0 and sk_stat["size"] > 0


async def test_new_agent_accepts_model_effort_and_returns_row_and_swap_returns_row(client, tmp_path, monkeypatch):
    from deck import bridges, sessions

    started = []

    def fake_start_run(b):
        started.append(dict(b))
        name = "deck-claude-instant"
        bridges.folder().mkdir(parents=True, exist_ok=True)
        bridges.store.write_json(bridges._path(name, ".json"), {
            "name": name, "type": b["type"], "label": b["label"], "cwd": str(tmp_path), "created": 1,
        }, indent=None)
        return name

    monkeypatch.setattr(sessions, "start_run", fake_start_run)
    monkeypatch.setattr(bridges, "alive", lambda _n: True)
    r = await client.post("/api/agent", json={"agent": "claude", "text": "hi", "model": "sonnet", "effort": "high"})
    assert r.status == 200
    data = await r.json()
    assert data["session"] == "deck-claude-instant"
    assert data["row"]["name"] == "deck-claude-instant" and data["row"]["type"] == "claude"
    assert started[0]["model"] == "sonnet" and started[0]["effort"] == "high" and started[0]["text"] == "hi"
    monkeypatch.setattr(bridges, "stop", lambda _n: None)
    monkeypatch.setattr(bridges, "spawn", lambda _n, _a, _c: 9999)
    r2 = await client.post("/api/sessions/deck-claude-instant/swap", json={"agent": "codex"})
    assert r2.status == 200
    swapped = await r2.json()
    assert swapped["ok"] and swapped["type"] == "codex" and swapped["row"]["type"] == "codex"


async def test_agent_session_send_passes_now_and_plugin_ui_escapes_errors(client, monkeypatch):
    from deck import plugins as plugin_mgr
    from deck import sessions, settings

    monkeypatch.setattr(settings, "settings", lambda: {**settings.load_settings(), "sessionagents": True})
    monkeypatch.setattr(sessions, "session_exists", lambda _n: True)
    monkeypatch.setattr(sessions, "session_meta", lambda _n: {"agent": "codex"})
    monkeypatch.setattr(sessions, "list_sessions", lambda: [{"name": "s1", "state": "working"}])
    monkeypatch.setattr(sessions, "is_chat", lambda _n: True)
    cmds = []
    monkeypatch.setattr(sessions, "chat_command", lambda n, c: cmds.append((n, c)))

    r = await client.post("/api/agent/sessions/s1/send", json={"text": "ping", "from": "me/s0"})
    assert r.status == 200
    assert cmds == [("s1", {"t": "say", "text": "ping", "from": "agent in me/s0", "now": True})]

    r_bom = await client.post(
        "/api/agent/sessions/s1/send",
        data='\ufeff{"text": "bom ping", "from": "me/s0"}'.encode(),
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    assert r_bom.status == 200
    assert cmds[-1] == ("s1", {"t": "say", "text": "bom ping", "from": "agent in me/s0", "now": True})

    r_bad = await client.post("/api/agent/sessions/s1/send", data=b"{text: mangled}")
    assert r_bad.status == 400
    assert "ConvertTo-Json -Compress" in (await r_bad.json())["error"]

    r_board = await client.post(
        "/api/board",
        data='\ufeff{"kind": "note", "title": "BOM", "text": "ok"}'.encode(),
        headers={"Content-Type": "application/json"},
    )
    assert r_board.status == 200
    assert (await r_board.json())["title"] == "BOM"

    async def boom(*_a, **_kw):
        raise plugin_mgr.McpError("bad <script>alert(1)</script>")

    monkeypatch.setattr(plugin_mgr, "read_ui_html", boom)
    err = await client.get("/api/plugins/demo/ui")
    assert err.status == 502
    assert err.headers.get("Content-Security-Policy") == "sandbox; default-src 'none'; frame-ancestors 'self'"
    assert err.headers.get("X-Content-Type-Options") == "nosniff"
    text = await err.text()
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text and "<script>alert" not in text


def _make_docx_bytes() -> bytes:
    import io
    import zipfile

    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Report Title</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Hello world.</w:t></w:r></w:p>'
        '<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/></w:numPr></w:pPr><w:r><w:t>First item</w:t></w:r></w:p>'
        '<w:tbl>'
        '<w:tr><w:tc><w:p><w:r><w:t>Col A</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Col B</w:t></w:r></w:p></w:tc></w:tr>'
        '<w:tr><w:tc><w:p><w:r><w:t>1</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>2</w:t></w:r></w:p></w:tc></w:tr>'
        '</w:tbl>'
        '</w:body></w:document>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", xml)
    return buf.getvalue()


async def test_review_mode_shelf_images_docx_and_json_edit(client, tmp_path):
    from deck import shelf

    # 1. Raster image upload + inline serving; SVG stays rejected/non-inline for XSS safety.
    png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    doc = shelf.add({"kind": "doc", "title": "Chart", "text": "(image)"})
    r_up = await client.put(f"/api/shelf/{doc['id']}/file", params={"name": "chart.png", "type": "image/png"}, data=png_bytes)
    assert r_up.status == 200
    r_img = await client.get(f"/api/shelf/{doc['id']}/file")
    assert r_img.status == 200
    assert r_img.headers["Content-Type"].startswith("image/png")
    assert r_img.headers["Content-Disposition"] == "inline"
    assert r_img.headers["X-Content-Type-Options"] == "nosniff"
    assert r_img.headers["Content-Security-Policy"] == "sandbox; default-src 'none'; frame-ancestors 'none'"

    r_svg = await client.put(f"/api/shelf/{doc['id']}/file", params={"name": "bad.svg", "type": "image/svg+xml"},
                             data=b"<svg/>")
    assert r_svg.status == 400

    # Linking a local raster image works and sets image/webp.
    img_f = tmp_path / "shot.webp"
    img_f.write_bytes(b"RIFFxxxxWEBP")
    linked_img = shelf.link_file({"path": str(img_f), "title": "Shot"})
    assert linked_img["file"]["type"] == "image/webp"

    # 2. DOCX upload & link extract headings, paragraphs, list items, and tables to Markdown.
    docx_bytes = _make_docx_bytes()
    docx_doc = shelf.add({"kind": "doc", "title": "Spec", "text": "(word)"})
    r_docx = await client.put(f"/api/shelf/{docx_doc['id']}/file", params={"name": "spec.docx", "type": shelf.DOCX},
                              data=docx_bytes)
    assert r_docx.status == 200
    saved_docx = await r_docx.json()
    assert "# Report Title" in saved_docx["text"]
    assert "Hello world." in saved_docx["text"]
    assert "- First item" in saved_docx["text"]
    assert "| Col A | Col B |" in saved_docx["text"] and "| 1 | 2 |" in saved_docx["text"]

    docx_f = tmp_path / "linked.docx"
    docx_f.write_bytes(docx_bytes)
    linked_docx = shelf.link_file({"path": str(docx_f)})
    assert "# Report Title" in linked_docx["text"] and "| Col A | Col B |" in linked_docx["text"]

    # 3. PUT /api/shelf/{id}/text edits application/json shelf docs (both linked and uploaded).
    json_f = tmp_path / "config.json"
    json_f.write_text('{"a": 1}\n', encoding="utf-8")
    json_it = shelf.link_file({"path": str(json_f), "title": "Config"})
    assert json_it["file"]["type"] == "application/json"
    r_edit = await client.put(f"/api/shelf/{json_it['id']}/text", json={"text": '{"a": 2}\n'})
    assert r_edit.status == 200
    assert json_f.read_text(encoding="utf-8") == '{"a": 2}\n'
    assert shelf.edit_local_linked(json_it["id"], '{"a": 3}\n') is not None
    assert json_f.read_text(encoding="utf-8") == '{"a": 3}\n'


async def test_model_levels_settings_and_session_launch_endpoints(client, monkeypatch):
    from deck import buttons, sessions

    started = []
    monkeypatch.setattr(sessions, "start_run", lambda b: (started.append(dict(b)), "deck-run-1")[1])

    # Default empty map via GET /api/settings, then update and verify via PUT/GET.
    r0 = await client.get("/api/settings")
    assert r0.status == 200 and (await r0.json())["model_levels"] == {}

    r_put = await client.put("/api/settings", json={"model_levels": {
        "weak": {"agent": "claude", "model": "haiku"},
        "big": {"agent": "codex", "model": "gpt-5-codex", "effort": "high"},
    }})
    assert r_put.status == 200
    r_get = await client.get("/api/settings")
    assert (await r_get.json())["model_levels"] == {
        "weak": {"agent": "claude", "model": "haiku"},
        "big": {"agent": "codex", "model": "gpt-5-codex", "effort": "high"},
    }

    # POST /api/agent resolves agent, model, and effort from model_level when omitted.
    r1 = await client.post("/api/agent", json={"model_level": "big", "text": "deep dive"})
    assert r1.status == 200
    assert started[-1]["type"] == "codex"
    assert started[-1]["model"] == "gpt-5-codex"
    assert started[-1]["effort"] == "high"
    assert started[-1]["model_level"] == "big"

    # Explicit differing agent keeps the caller's agent without applying the other agent's model/effort.
    r2 = await client.post("/api/agent", json={"agent": "claude", "model_level": "big", "text": "stay claude"})
    assert r2.status == 200
    assert started[-1]["type"] == "claude"
    assert "model" not in started[-1] and "effort" not in started[-1]

    # Explicit model skips model_level resolution; invalid model_level returns 400.
    r3 = await client.post("/api/agent", json={"model_level": "big", "model": "sonnet", "text": "override"})
    assert r3.status == 200
    assert started[-1]["type"] == "claude" and started[-1]["model"] == "sonnet"
    assert (await client.post("/api/agent", json={"model_level": "huge", "text": "bad"})).status == 400

    # Saved button with model_level applies on POST /api/run/{id} and respects overrides.
    saved_btn = buttons.upsert_button({"id": "mlbtn", "label": "Workflow", "type": "claude",
                                       "text": "run", "model_level": "big", "bins": {"codex": "codex-custom"}})
    assert saved_btn["model_level"] == "big"
    assert (await client.post("/api/run/mlbtn", json={})).status == 200
    assert started[-1]["type"] == "codex" and started[-1]["model"] == "gpt-5-codex"
    assert started[-1]["effort"] == "high" and started[-1]["bin"] == "codex-custom"

    # Override model_level in POST /api/run/{id} body.
    assert (await client.post("/api/run/mlbtn", json={"model_level": "weak"})).status == 200
    assert started[-1]["type"] == "claude" and started[-1]["model"] == "haiku"
    assert "effort" not in started[-1] and "bin" not in started[-1]

    # Override model directly in POST /api/run/{id} body.
    assert (await client.post("/api/run/mlbtn", json={"model": "opus"})).status == 200
    assert started[-1]["type"] == "claude" and started[-1]["model"] == "opus"

    # Remote-style POST /api/run honors model_level too.
    r_run = await client.post("/api/run", json={"label": "Remote", "type": "claude", "text": "go", "model_level": "weak"})
    assert r_run.status == 200
    assert started[-1]["type"] == "claude" and started[-1]["model"] == "haiku"
