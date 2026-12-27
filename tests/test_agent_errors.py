import json

from deck.bridge import acp as acp_mod
from deck.bridge.bridge import Bridge
from deck.bridge.claude import Claude
from deck.bridge.codex import Codex
from deck.bridge.protocol import Rename


def _events(b: Bridge) -> list[dict]:
    return [json.loads(line) for line in b.out_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_claude_acp_errors_report_note_and_clear_working(tmp_path, monkeypatch):
    b = Bridge(str(tmp_path), "cl-err")
    monkeypatch.setattr("deck.bridge.util.resolve", lambda cmd: [cmd])
    monkeypatch.setattr(Claude, "spawn", lambda self: None)
    c = Claude(b, [], False, str(tmp_path))
    sent = []
    c.send = sent.append
    c.ready, c.session_id = True, "s1"

    c._send_prompt("hi")
    req_id = sent[-1]["id"]
    c.event({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32003, "message": "429: Too many requests"}})
    assert not c.busy
    evs = _events(b)
    assert any(e.get("t") == "note" and e.get("err") and "429" in e.get("text", "") for e in evs)
    assert evs[-1]["s"] == "your_turn"
    b.out.close()


def test_format_quota_pools_and_update_cache(tmp_path, monkeypatch):
    pools = [
        {"poolId": "credits", "meters": [{"meterId": "balance", "remaining": 0}]},
        {"poolId": "codex", "meters": [
            {"meterId": "primary", "window": "PT5H", "usedPercent": 12.4, "resetsAt": "2026-12-25T06:00:00.000Z"},
            {"meterId": "secondary", "window": "P7D", "usedPercent": 31.2},
        ]},
    ]
    assert acp_mod._format_quota_pools(pools) == ["5h 12% used, resets 2026-12-25T06:00Z", "wk 31% used"]

    monkeypatch.setattr(Codex, "spawn", lambda self: None)
    b = Bridge(str(tmp_path), "cx-q")
    c = Codex(b, [], False, str(tmp_path))
    c.capabilities = {"quota": {}, "sessionCapabilities": {"title": {}}}
    c.session_id, c.ready = "th-1", True
    sent = []
    c.send = sent.append

    c.event({"jsonrpc": "2.0", "method": "quota/status_update", "params": {"pools": pools}})
    status = [e for e in _events(b) if e.get("t") == "status"][-1]
    assert "5h 12% used, resets 2026-12-25T06:00Z" in status["parts"] and "wk 31% used" in status["parts"]
    assert (tmp_path / ".codex-limits.json").is_file()

    c.command(Rename("New Title"))
    assert sent[-1]["method"] == "session/set_title"
    assert sent[-1]["params"] == {"sessionId": "th-1", "title": "New Title"}
    b.out.close()


def test_claude_and_codex_modes_compact_and_plan(tmp_path, monkeypatch):
    monkeypatch.setattr(Claude, "spawn", lambda self: None)
    monkeypatch.setattr(Codex, "spawn", lambda self: None)

    b1 = Bridge(str(tmp_path), "cl-m")
    cl = Claude(b1, ["--dangerously-skip-permissions"], False, str(tmp_path))
    cl_sent = []
    cl.send = cl_sent.append
    cl.session_id, cl.ready = "cl-1", True
    assert cl.yolo and cl.mode == "bypassPermissions"

    cl.slash_mode("auto")
    assert cl_sent[-1]["params"] == {"sessionId": "cl-1", "modeId": "auto"}
    cl.event({"jsonrpc": "2.0", "id": cl_sent[-1]["id"], "result": {}})
    assert not cl.yolo and cl.mode == "auto"

    # Rejecting a mode switch keeps Claude's actual mode and bar honest.
    cl.slash_mode("bypassPermissions")
    cl.event({"jsonrpc": "2.0", "id": cl_sent[-1]["id"], "result": {}})
    assert cl.yolo and cl.current_mode == "bypassPermissions"
    cl.slash_mode("plan")
    cl.event({"jsonrpc": "2.0", "id": cl_sent[-1]["id"], "error": {"message": "mode switch rejected"}})
    assert cl.yolo and cl.mode == "bypassPermissions" and cl.current_mode == "bypassPermissions"
    assert [e for e in _events(b1) if e.get("t") == "status"][-1]["mode"] == "yolo"

    cl.slash_compact("keep tests")
    assert cl_sent[-1]["method"] == "session/prompt"
    assert cl_sent[-1]["params"]["prompt"] == [{"type": "text", "text": "/compact keep tests"}]
    b1.out.close()

    b2 = Bridge(str(tmp_path), "cx-m")
    cx = Codex(b2, [], False, str(tmp_path))
    cx_sent = []
    cx.send = cx_sent.append
    cx.session_id, cx.ready = "cx-1", True
    cx.config_options["collaboration_mode"] = {"id": "collaboration_mode", "currentValue": "default"}
    cx.slash_plan("design it")
    assert any(m.get("method") == "session/set_config_option" and m["params"]["value"] == "plan" for m in cx_sent)
    assert any(m.get("method") == "session/prompt" and m["params"]["prompt"] == [{"type": "text", "text": "design it"}] for m in cx_sent)

    cx.busy = False
    cx.slash_compact("")
    assert cx_sent[-1]["method"] == "session/prompt"
    assert cx_sent[-1]["params"]["prompt"] == [{"type": "text", "text": "/compact"}]
    assert any(e.get("t") == "note" and "Compacting" in e.get("text", "") for e in _events(b2))
    b2.out.close()


def test_codex_and_claude_goal_and_codex_config_override(tmp_path, monkeypatch):
    monkeypatch.setattr(Claude, "spawn", lambda self: None)
    monkeypatch.setattr(Codex, "spawn", lambda self: None)

    b1 = Bridge(str(tmp_path), "cx-goal")
    cx = Codex(b1, ["-c", 'sandbox_workspace_write.writable_roots=["/tmp/d"]'], False, str(tmp_path))
    env = cx._spawn_env([])
    assert env is not None
    assert json.loads(env["CODEX_CONFIG"]) == {"sandbox_workspace_write": {"writable_roots": ["/tmp/d"]}}
    assert cx.args == []

    cx_sent = []
    cx.send = cx_sent.append
    cx.session_id, cx.ready = "cx-g1", True

    cx.slash_goal("")
    assert any(e.get("t") == "note" and "No goal" in e.get("text", "") for e in _events(b1))

    cx.slash_goal("run tests")
    assert cx.goal == "Goal: run tests"
    assert cx_sent[-1]["method"] == "session/prompt"
    assert cx_sent[-1]["params"]["prompt"] == [{"type": "text", "text": "/goal run tests"}]
    cx.busy = False

    cx.slash_goal("pause")
    assert cx_sent[-1]["method"] == "_session/goal"
    assert cx_sent[-1]["params"] == {"sessionId": "cx-g1", "action": "pause"}
    cx.event({"jsonrpc": "2.0", "id": cx_sent[-1]["id"], "result": {}})
    assert cx.goal == "Goal paused: run tests"

    cx.slash_goal("resume")
    assert cx.goal == "Goal: run tests"
    assert cx_sent[-1]["method"] == "session/prompt"
    assert cx_sent[-1]["params"]["prompt"] == [{"type": "text", "text": "/goal resume"}]

    cx.slash_goal("clear")
    assert cx_sent[-1]["method"] == "_session/goal"
    assert cx_sent[-1]["params"] == {"sessionId": "cx-g1", "action": "clear"}
    cx.event({"jsonrpc": "2.0", "id": cx_sent[-1]["id"], "result": {}})
    assert cx.goal == ""

    cx.slash_goal("finish")
    cx.slash_goal("stop")
    assert cx_sent[-1]["method"] == "_session/goal"
    assert cx_sent[-1]["params"] == {"sessionId": "cx-g1", "action": "clear"}
    cx.event({"jsonrpc": "2.0", "id": cx_sent[-1]["id"], "result": {}})
    assert cx.goal == ""

    cx.set_goal({"objective": "x", "status": "active"})
    cx.set_goal({"objective": "x", "status": "complete"})
    assert cx.goal == ""
    assert any(e.get("t") == "note" and e.get("text") == "Goal met" for e in _events(b1))
    b1.out.close()

    b2 = Bridge(str(tmp_path), "cl-goal")
    cl = Claude(b2, [], False, str(tmp_path))
    cl_sent = []
    cl.send = cl_sent.append
    cl.session_id, cl.ready = "cl-g1", True

    cl.slash_goal("")
    assert any(e.get("t") == "note" and "No goal" in e.get("text", "") for e in _events(b2))

    cl.slash_goal("ship it")
    assert cl.goal == "Goal: ship it"
    assert cl_sent[-1]["method"] == "session/prompt"
    assert cl_sent[-1]["params"]["prompt"] == [{"type": "text", "text": "/goal ship it"}]

    cl.busy = True
    cl.slash_goal("ship faster")
    assert cl.goal == "Goal: ship faster"
    assert cl_sent[-1]["method"] == "_session/goal"
    assert cl_sent[-1]["params"] == {"sessionId": "cl-g1", "action": "set", "objective": "ship faster"}

    cl.slash_goal("stop")
    assert cl.goal == ""
    assert cl_sent[-1]["method"] == "_session/goal"
    assert cl_sent[-1]["params"] == {"sessionId": "cl-g1", "action": "clear"}

    cl.busy = False
    cl.slash_goal("clear")
    assert cl_sent[-1]["method"] == "session/prompt"
    assert cl_sent[-1]["params"]["prompt"] == [{"type": "text", "text": "/goal clear"}]
    b2.out.close()


def test_codex_air_goal_push_and_claude_transcript_goal_sync(tmp_path, monkeypatch):
    from pathlib import Path

    from deck.bridge import util

    monkeypatch.setattr(Claude, "spawn", lambda self: None)
    monkeypatch.setattr(Codex, "spawn", lambda self: None)
    assert Codex.CLIENT_CAPS["_meta"]["terminal_output_delta"] is True
    assert Codex.CLIENT_CAPS["_meta"]["jetbrains"]["air"] == {"version": 1, "capabilities": []}
    assert "_meta" not in Claude.CLIENT_CAPS

    b1 = Bridge(str(tmp_path), "cx-air")
    cx = Codex(b1, [], False, str(tmp_path))
    cx.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "session_info_update",
        "_meta": {"jetbrains": {"air": {"goal": {"objective": "ship v2", "status": "active"}}}},
    }}})
    assert cx._goal_objective == "ship v2" and cx.goal == "Goal: ship v2"
    cx.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "session_info_update",
        "_meta": {"jetbrains": {"air": {"goal": {"objective": "ship v2", "status": "complete"}}}},
    }}})
    assert cx._goal_objective == "" and cx.goal == ""
    assert any(e.get("t") == "note" and e.get("text") == "Goal met" for e in _events(b1))
    b1.out.close()

    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
    proj = tmp_path / ".claude" / "projects" / util.project_slug(str(tmp_path), "claude")
    proj.mkdir(parents=True)
    transcript = proj / "cl-t1.jsonl"

    b2 = Bridge(str(tmp_path), "cl-tr")
    cl = Claude(b2, [], False, str(tmp_path))
    cl.session_id, cl.ready = "cl-t1", True

    cl.set_goal("pass tests")
    transcript.write_text(json.dumps({
        "type": "attachment", "attachment": {"type": "goal_status", "condition": "pass tests", "met": True},
    }) + "\n", encoding="utf-8")
    cl._after_turn()
    assert cl.goal == ""
    assert any(e.get("t") == "note" and e.get("text") == "Goal met" for e in _events(b2))

    cl.set_goal("ship")
    transcript.write_text(json.dumps({"type": "active_goal", "value": None}) + "\n", encoding="utf-8")
    cl._after_turn()
    assert cl.goal == ""

    cl.set_goal("clean up")
    transcript.write_text(json.dumps({
        "type": "system", "subtype": "local_command",
        "content": "<local-command-stdout>Goal cleared</local-command-stdout>",
    }) + "\n", encoding="utf-8")
    cl._after_turn()
    assert cl.goal == ""
    b2.out.close()


def test_claude_sessions_carry_the_subagent_hook(tmp_path):
    from deck.bridge.claude import SUBAGENT_CONTEXT, Claude

    c = Claude.__new__(Claude)
    c.instructions = ""
    assert c._session_meta() == {}
    c.instructions = "context"
    hooks = c._session_meta()["_meta"]["claudeCode"]["options"]["settings"]["hooks"]["SubagentStart"]
    assert hooks[0]["hooks"][0]["args"] == [str(SUBAGENT_CONTEXT)] and SUBAGENT_CONTEXT.is_file()
