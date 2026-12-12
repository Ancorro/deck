"""Regression tests for Phase 2A backend, bridge, store, and router fixes."""
import asyncio
import json
import re
import sys
import time

import pytest

from deck import auth, bridges, computer_mcp, config, logins, server, sessions, settings, shelf, site, store
from deck.api import access
from deck.bridge import claude as claude_mod
from deck.bridge import hooks as hooks_mod
from deck.bridge import opencode as opencode_mod
from deck.bridge import pi as pi_mod
from deck.bridge.bridge import Bridge
from deck.bridge.protocol import Abort, Rename, Say


def test_store_read_json_default_copy_and_trash_store(tmp_path):
    d = store.read_json(tmp_path / "missing.json", {})
    d["x"] = 1
    assert store.read_json(tmp_path / "missing.json", {}) == {}

    p = tmp_path / "items.json"
    purged = []
    ts = store.TrashStore(lambda: p, keep=100)
    ts.save([{"id": "a", "v": 1}, {"id": "b", "v": 2}])
    ts.delete("a", forever=False)
    assert any(x["id"] == "a" and "deleted" in x for x in ts.load())
    ts.restore("a")
    assert all("deleted" not in x for x in ts.load())
    ts.delete("a", forever=True, on_purge=lambda kept: purged.append([x["id"] for x in kept]))
    assert purged == [["b"]] and [x["id"] for x in ts.load()] == ["b"]


def test_bridge_fresh_restored_chat_reads_command_queue_from_zero(tmp_path):
    chat_dir = tmp_path / "chat"
    chat_dir.mkdir()
    (chat_dir / "s1.in.jsonl").write_text('{"t":"say","text":"hello"}\n', encoding="utf-8")
    (chat_dir / "s1.state").write_text(json.dumps({"resume": "c1", "fresh": True}), encoding="utf-8")
    b = Bridge(str(chat_dir), "s1")
    assert b.command_pos == 0 and b.started_before is False
    b.out.close()


def test_hooks_statusline_uses_current_usage_and_pct_fallback(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        sys, "stdin",
        type("S", (), {"buffer": type("B", (), {"read": lambda self: json.dumps({
            "context_window": {
                "used_percentage": 25,
                "context_window_size": 200_000,
                "total_input_tokens": 999_000,
                "current_usage": {
                    "input_tokens": 10_000,
                    "cache_creation_input_tokens": 20_000,
                    "cache_read_input_tokens": 20_000,
                },
            },
        }).encode()})()})(),
    )
    assert hooks_mod.statusline_main(str(tmp_path), "s1") == 0
    out = capsys.readouterr().out.strip()
    assert "ctx 25% 50k/200k" in out and "999k" not in out

    monkeypatch.setattr(
        sys, "stdin",
        type("S", (), {"buffer": type("B", (), {"read": lambda self: json.dumps({
            "context_window": {"used_percentage": 10, "context_window_size": 200_000, "total_input_tokens": 500_000},
        }).encode()})()})(),
    )
    assert hooks_mod.statusline_main(str(tmp_path), "s2") == 0
    assert "ctx 10% 20k/200k" in capsys.readouterr().out.strip()

    # Rate limits include explicit "% used" and preserve 5h if a later statusline omits five_hour
    monkeypatch.setattr(
        sys, "stdin",
        type("S", (), {"buffer": type("B", (), {"read": lambda self: json.dumps({
            "context_window": {"used_percentage": 12, "context_window_size": 200_000},
            "rate_limits": {"five_hour": {"used_percentage": 16.4}, "seven_day": {"used_percentage": 24.1}},
        }).encode()})()})(),
    )
    assert hooks_mod.statusline_main(str(tmp_path), "s3") == 0
    out3 = capsys.readouterr().out.strip()
    assert "5h 16% used" in out3 and "wk 24% used" in out3

    monkeypatch.setattr(
        sys, "stdin",
        type("S", (), {"buffer": type("B", (), {"read": lambda self: json.dumps({
            "context_window": {"used_percentage": 14, "context_window_size": 200_000},
            "rate_limits": {"seven_day": {"used_percentage": 25.0}},
        }).encode()})()})(),
    )
    assert hooks_mod.statusline_main(str(tmp_path), "s3") == 0
    out4 = capsys.readouterr().out.strip()
    assert "5h 16% used" in out4 and "wk 25% used" in out4


def test_opencode_queues_commands_before_sid_is_ready(tmp_path, monkeypatch):
    b = Bridge(str(tmp_path), "oc")
    monkeypatch.setattr("deck.bridge.util.resolve", lambda cmd: [cmd])
    monkeypatch.setattr(opencode_mod.subprocess, "Popen", lambda *a, **kw: type("P", (), {})())
    oc = opencode_mod.OpenCode(b, [], False, str(tmp_path))
    assert oc.sid is None
    oc.command(Say("early msg"))
    oc.command(Rename("Early Title"))
    oc.command(Abort())
    assert [c.t for c in oc.queue] == ["say", "rename", "abort"]
    b.out.close()


def test_claude_fixes_model_asking_quiz_nine_plus_cache_and_stamp(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr("deck.bridge.claude.Path.home", lambda: tmp_path)
    (tmp_path / ".claude").mkdir()
    settings_file = tmp_path / ".claude" / "settings.json"
    settings_file.write_text('{"model": "opus"}', encoding="utf-8")
    claude_mod.Claude._settings_cache = {"key": None, "data": {}}
    assert claude_mod.Claude.settings()["model"] == "opus"

    b = Bridge(str(tmp_path), "cl")
    b.prefs["model"] = "sonnet"
    monkeypatch.setattr("deck.bridge.util.resolve", lambda cmd: [cmd])
    c = claude_mod.Claude(b, ["--model", "opus"], False, str(tmp_path))
    assert c.argv.count("--model") == 1 and c.argv[c.argv.index("--model") + 1] == "sonnet"

    # asking() detects perm- and dlg- keys as well as open_q
    c.asks["perm-1"] = claude_mod.KeyCard({"Allow": ["1"]})
    assert c.asking()
    c.asks.clear()
    c.asks["dlg-1"] = claude_mod.KeyCard({"Yes": ["\r"]})
    assert c.asking()
    c.asks.clear()

    # >8 options are kept and index 10 uses DOWN arrows rather than truncated digit keys
    opts = [{"label": f"Opt {i}"} for i in range(1, 12)]
    assert len(c.q_labels({"options": opts})) == 11
    c.open_q["q1"] = {"questions": [{"question": "Pick", "options": opts}]}
    c.qstep["q1"] = 0
    c.ask_step("q1")
    written = []
    c.write = written.append
    monkeypatch.setattr(claude_mod.time, "sleep", lambda _s: None)
    c.answer_q("q1#0", "Opt 10")
    assert written == [c.DOWN] * 9 + ["\r"]

    # SessionStart switch emits clear and clears title
    c.path = tmp_path / "old.jsonl"
    c.hook({"hook_event_name": "SessionStart", "transcript_path": str(tmp_path / "new.jsonl"), "session_id": "new-id"})
    assert b.status["name"] == ""

    # run() stamps initial prompt before launching Term
    c2 = claude_mod.Claude(b, [], False, str(tmp_path))
    seen_argv = []

    class FakeTerm:
        def __init__(self, argv, cwd, env):
            seen_argv.extend(argv)
        def read(self): return ""
        def write(self, _s): pass
        def wait(self): return 0

    monkeypatch.setattr(claude_mod, "Term", FakeTerm)
    c2.run("hello world")
    assert seen_argv[-1].startswith("[") and seen_argv[-1].endswith("hello world")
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
    # Build >1MB file with session_info at tail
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

    # A 2-byte UTF-8 sequence straddling byte 65536 must be recognized as valid UTF-8 text.
    boundary = tmp_path / "utf8_boundary.txt"
    boundary.write_bytes(b"a" * 65535 + "é".encode() + b"tail")
    assert shelf._link_type(boundary) == "text/plain"


def test_computer_mcp_guard_respects_monitor_origin():
    class Backend:
        def origin(self):
            return 1920, 0
        def mouse(self):
            return 1921, 1  # top-left of second monitor -> corner triggers stop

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


def test_bridges_starting_flag_and_kill_session_cleanup(tmp_path, monkeypatch):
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

    # Fake pre-spawn starting file with no pid yet
    bridges.store.write_json(bridges._path("s2", ".json"), {"starting": True, "created": int(time.time())}, indent=None)
    assert bridges.starting("s2") is True

    # kill_session cleans statusline, uploads, and per-session context files
    for fname in ("s1.statusline", "s1-context.md", "s1-opencode-context.md"):
        (tmp_path / "chat" / fname).write_text("x")
    (tmp_path / "s1-context.md").write_text("x")
    (tmp_path / "s1-opencode-context.md").write_text("x")
    up = tmp_path / "chat" / "s1.uploads"
    up.mkdir()
    (up / "a.png").write_bytes(b"png")
    monkeypatch.setattr(bridges, "stop", lambda name: None)
    monkeypatch.setattr(sessions, "tmux", lambda *a: type("R", (), {"returncode": 0, "stdout": ""})())
    sessions.kill_session("s1")
    assert not (tmp_path / "chat" / "s1.statusline").exists()
    assert not up.exists()
    assert not (tmp_path / "s1-context.md").exists()
    assert not (tmp_path / "s1-opencode-context.md").exists()


async def test_peer_no_trailing_slash_logins_offline_and_ws_bad_json(aiohttp_client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "CHAT_DIR", tmp_path / "chat")
    (tmp_path / "chat").mkdir()
    monkeypatch.setattr(site, "_state", {"role": "writer", "rev": 0, "since": 0.0, "misses": {}, "last_seen": {},
                                        "caught_up": True, "synced_from": ""})
    async def idle(app):
        await asyncio.Event().wait()
    monkeypatch.setattr(site, "loop", idle)
    monkeypatch.setattr(access, "is_local", lambda r: True)
    monkeypatch.setattr(auth, "host_key", lambda: "k-test")
    monkeypatch.setattr(settings, "hosts", lambda: {"hosts": [
        {"name": config.HOST_NAME, "url": "http://me", "current": True},
        {"name": "there", "url": "http://127.0.0.1:9", "current": False},
    ]})
    monkeypatch.setattr(logins, "status", lambda fresh=False: [
        {"tool": "claude", "name": "Claude Code", "what": "Anthropic", "optional": False, "signedin": True},
    ])

    app = server.make_app()
    client = await aiohttp_client(app)

    # /peer/there without trailing slash must return 404 (never 500)
    assert (await client.get("/peer/there")).status == 404

    # GET /api/logins returns a valid list safely even when peer request fails
    class OfflineHTTP:
        async def close(self): pass
        def get(self, url, **kw):
            raise OSError("offline")
    await client.app["peer_http"].close()
    client.app._state["peer_http"] = OfflineHTTP()
    r = await client.get("/api/logins?fresh=1")
    assert r.status == 200 and isinstance(await r.json(), list)

    # Bad JSON sent on /ws/shell must not crash or fail the loop (or /ws/terminal when tmux mocked)
    monkeypatch.setattr(sessions, "session_exists", lambda n: False)
    ws = await client.ws_connect("/api/sessions/stream")
    await ws.receive()
    await ws.send_str("{bad json")
    await ws.close()
