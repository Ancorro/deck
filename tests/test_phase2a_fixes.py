import asyncio
import json
import re
import time

import pytest

from deck import computer_mcp, server
from deck.agents import bridges
from deck.api import identity
from deck.bridge import claude as claude_mod
from deck.bridge import pi as pi_mod
from deck.bridge.bridge import Bridge
from deck.core import auth, config, store
from deck.features import logins, session_info, sessions, shelf, tmux
from deck.hosts import host_list, site


def test_store_read_json_default_copy_and_trash_store(tmp_path):
    d = store.read_json(tmp_path / "missing.json", {})
    d["x"] = 1
    assert store.read_json(tmp_path / "missing.json", {}) == {}

    p = tmp_path / "items.json"
    old = time.time() - store.KEEP_DELETED - 1
    ts = store.TrashStore(lambda: p)
    ts.save([{"id": "a"}, {"id": "b", "deleted": time.time()}, {"id": "c", "deleted": old}])
    assert [x["id"] for x in ts.load()] == ["a", "b"]
    trash = store.TrashStore(lambda: p, all_trash=True)
    assert [x["id"] for x in trash.load()] == ["b"]


def test_bridge_fresh_restored_chat_reads_command_queue_from_zero(tmp_path):
    chat_dir = tmp_path / "chat"
    chat_dir.mkdir()
    (chat_dir / "s1.in.jsonl").write_text('{"t":"say","text":"hello"}\n', encoding="utf-8")
    (chat_dir / "s1.state").write_text(json.dumps({"resume": "c1", "fresh": True}), encoding="utf-8")
    b = Bridge(str(chat_dir), "s1")
    assert b.command_pos == 0 and b.started_before is False
    b.out.close()


def test_claude_acp_consumes_model_effort_and_strips_session_vars(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "parent-leak")
    b = Bridge(str(tmp_path), "cl")
    b.prefs["model"] = "sonnet"
    seen = {}
    monkeypatch.setattr("deck.bridge.util.resolve", lambda cmd: [cmd])
    monkeypatch.setattr("deck.bridge.util.popen", lambda argv, cwd, **kw: seen.update(argv=argv, env=kw.get("env") or {}))
    c = claude_mod.Claude(b, ["--model", "opus", "--effort", "high"], False, str(tmp_path))
    assert seen["argv"] == ["claude-agent-acp"]
    assert c.model == "sonnet" and c.effort == "high"
    assert "CLAUDE_CODE_SESSION_ID" not in seen["env"]
    b.out.close()


def test_pi_scan_conversations_reads_head_and_tail_streaming(tmp_path, monkeypatch):
    b = Bridge(str(tmp_path), "pi")
    monkeypatch.setattr("deck.bridge.util.resolve", lambda cmd: [cmd])
    monkeypatch.setattr(pi_mod.Pi, "start", lambda *_: None)
    p = pi_mod.Pi(b, [], False, str(tmp_path))
    agent_dir = tmp_path / "pi-agent"
    sess_dir = agent_dir / "sessions" / ("--" + re.sub(r"[/\\:]", "-", re.sub(r"^[/\\]", "", str(tmp_path))) + "--")
    sess_dir.mkdir(parents=True)
    big = sess_dir / "conv1.jsonl"
    with open(big, "wb") as f:
        f.write(b'{"type":"message","message":{"role":"user","content":"Hello Pi"}}\n')
        f.write((b'{"type":"junk","x":"' + b"a" * 2048 + b'"}\n') * 700)
        f.write(b'{"type":"session_info","name":"Tail Name"}\n')
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(agent_dir))
    convs = p.conversations()
    assert len(convs) == 1 and "Tail Name" in convs[0][0]
    b.out.close()


def test_logins_opencode_key_checks_credential_count(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(logins, "find", lambda tool: "/bin/opencode" if tool == "opencode" else "")
    monkeypatch.setattr(logins, "_signed_in", lambda tool, path: False)
    key = logins.login_key("opencode")
    assert "grep -Eq" in key["text"] and "credential" in key["text"]


def test_shelf_forever_delete_sweeps_and_utf8_boundary_is_text(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    doc = shelf.add({"kind": "doc", "text": "body", "title": "f.txt"})
    saved = shelf.put_file(doc["id"], "f.txt", "text/plain", b"body")
    assert (tmp_path / "shelf-files" / doc["id"]).exists()
    shelf.delete(saved["id"], forever=True)
    assert not (tmp_path / "shelf-files" / doc["id"]).exists()

    boundary = tmp_path / "utf8_boundary.txt"
    boundary.write_bytes(b"a" * 65535 + "é".encode() + b"tail")
    assert shelf._link_type(boundary) == "text/plain"


def test_computer_mcp_guard_respects_monitor_origin():
    class Backend:
        def origin(self):
            return 1920, 0
        def mouse(self):
            return 1921, 1

    c = computer_mcp.Computer.__new__(computer_mcp.Computer)
    c.be = Backend()
    with pytest.raises(computer_mcp.Stopped):
        c.guard()

    class Far:
        def origin(self):
            return 1920, 0
        def mouse(self):
            return 2000, 100

    c2 = computer_mcp.Computer.__new__(computer_mcp.Computer)
    c2.be = Far()
    c2.guard()


def test_bridges_starting_flag_and_kill_session_keeps_files(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "CHAT_DIR", tmp_path / "chat")
    (tmp_path / "chat").mkdir()
    seen_json = {}

    def fake_run(argv, **_kw):
        seen_json["data"] = bridges.meta("s1")
        return bridges.subprocess.CompletedProcess(argv, 0, "4321\n", "")

    monkeypatch.setattr(bridges.subprocess, "run", fake_run)
    monkeypatch.setattr(bridges, "alive", lambda n: False)
    bridges.start("s1", ["echo"], "/work", type="claude", label="Claude")
    assert seen_json["data"]["starting"] is True
    assert bridges.meta("s1").get("pid") == 4321 and "starting" not in bridges.meta("s1")

    bridges.store.write_json(bridges._path("s2", ".json"), {"starting": True, "created": int(time.time())}, indent=None)
    assert bridges.starting("s2") is True

    for fname in ("s1.statusline", "s1-context.md", "s1-opencode-context.md"):
        (tmp_path / "chat" / fname).write_text("x")
    (tmp_path / "s1-context.md").write_text("x")
    (tmp_path / "s1-opencode-context.md").write_text("x")
    up = tmp_path / "chat" / "s1.uploads"
    up.mkdir()
    (up / "a.png").write_bytes(b"png")
    monkeypatch.setattr(bridges, "stop", lambda name: None)
    monkeypatch.setattr(tmux, "run", lambda *a: type("R", (), {"returncode": 0, "stdout": ""})())
    (tmp_path / "chat" / "s1.jsonl").write_text("chat")
    (tmp_path / "runs" / "s1.files").mkdir(parents=True)
    (tmp_path / "runs" / "s1.log").write_text("log")
    sessions.kill_session("s1")
    assert not bridges.exists("s1")
    assert (tmp_path / "chat" / "s1.jsonl").read_text() == "chat"
    assert (tmp_path / "chat" / "s1.statusline").exists()
    assert (up / "a.png").read_bytes() == b"png"
    assert (tmp_path / "s1-context.md").exists() and (tmp_path / "s1-opencode-context.md").exists()
    assert (tmp_path / "runs" / "s1.log").exists() and (tmp_path / "runs" / "s1.files").is_dir()


def test_a_new_session_never_reuses_a_closed_sessions_files(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "CHAT_DIR", tmp_path / "chat")
    monkeypatch.setattr(session_info, "session_exists", lambda name: False)
    monkeypatch.setattr(sessions.time, "strftime", lambda *_a: "101112")
    base = f"{config.PREFIX}claude-101112"
    assert sessions.session_name({"label": "Claude"}) == base
    (tmp_path / "chat").mkdir()
    (tmp_path / "chat" / f"{base}.jsonl").write_text("old chat")
    assert sessions.session_name({"label": "Claude"}) == f"{base}-2"
    (tmp_path / "chat" / f"{base}-2.uploads").mkdir()
    assert sessions.session_name({"label": "Claude"}) == f"{base}-3"


async def test_peer_no_trailing_slash_logins_offline_and_ws_bad_json(aiohttp_client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "CHAT_DIR", tmp_path / "chat")
    (tmp_path / "chat").mkdir()
    monkeypatch.setattr(site, "_state", {"role": "writer", "rev": 0, "since": 0.0, "misses": {}, "last_seen": {},
                                        "caught_up": True, "synced_from": ""})
    async def idle(app):
        await asyncio.Event().wait()
    monkeypatch.setattr(site, "loop", idle)
    monkeypatch.setattr(identity, "is_local", lambda r: True)
    monkeypatch.setattr(auth, "host_key", lambda: "k-test")
    monkeypatch.setattr(host_list, "hosts", lambda: {"hosts": [
        {"name": config.HOST_NAME, "url": "http://me", "current": True},
        {"name": "there", "url": "http://127.0.0.1:9", "current": False},
    ]})
    monkeypatch.setattr(logins, "status", lambda fresh=False: [
        {"tool": "claude", "name": "Claude Code", "what": "Anthropic", "optional": False, "signedin": True},
    ])

    app = server.make_app()
    client = await aiohttp_client(app)

    assert (await client.get("/peer/there")).status == 404

    class OfflineHTTP:
        async def close(self): pass
        def get(self, url, **kw):
            raise OSError("offline")
    await client.app["peer_http"].close()
    client.app._state["peer_http"] = OfflineHTTP()
    r = await client.get("/api/logins?fresh=1")
    assert r.status == 200 and isinstance(await r.json(), list)

    monkeypatch.setattr(session_info, "session_exists", lambda n: False)
    ws = await client.ws_connect("/api/sessions/stream")
    await ws.receive()
    await ws.send_str("{bad json")
    await ws.close()
