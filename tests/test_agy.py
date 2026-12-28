import contextlib
import io
import json
import sqlite3

import pytest

from deck.agents import agent_catalog, agent_context, agent_launch, agent_programs
from deck.bridge.adapter import Quiz
from deck.bridge.agy import Agy
from deck.bridge.bridge import Bridge, edited_path
from deck.bridge.protocol import Abort, Answer, Menu, Say
from deck.bridge.util import resolve
from deck.core import config
from deck.features import buttons

REAL_SPAWN = Agy.spawn


@pytest.fixture
def agy(tmp_path, monkeypatch):
    monkeypatch.setattr(Agy, "spawn", lambda self: None)
    monkeypatch.setattr(Agy, "usage", lambda self: None)
    b = Bridge(str(tmp_path), "agy-test")
    a = Agy(b, [], False, str(tmp_path))
    a.p = type("Process", (), {"stdin": io.BytesIO()})()
    yield a
    b.out.close()


def sent(a):
    return [json.loads(line) for line in a.p.stdin.getvalue().decode("utf-8").splitlines() if line.strip()]


def events(a):
    return [json.loads(line) for line in a.b.out_path.read_text(encoding="utf-8").splitlines()]


def ready_session(a, sid="session-1", *, model="gemini-4-neon", effort="high", mode="default",
                  efforts=("low", "medium", "high", "xhigh")):
    opts = [
        {"id": "model", "currentValue": model, "options": [
            {"value": "gemini-4-neon", "name": "Gemini 4 Neon"},
            {"value": "gemini-3.8-flash", "name": "Gemini 3.8 Flash"},
            {"value": "orchestrator", "name": "Orchestrator"},
        ]},
        {"id": "mode", "currentValue": mode, "options": [
            {"value": "default", "name": "Default"},
            {"value": "accept-edits", "name": "Accept edits"},
            {"value": "auto", "name": "Auto"},
            {"value": "plan", "name": "Plan"},
        ]},
    ]
    if efforts:
        opts.append({"id": "thought_level", "currentValue": effort,
                     "options": [{"value": e, "name": e.title()} for e in efforts]})
    a.session_ready({"sessionId": sid, "modes": {"currentModeId": mode}, "configOptions": opts})


def upd(a, update):
    a.event({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": a.session_id, "update": update}})


def test_streams_thinking_text_tools_usage_and_title(agy):
    a = agy
    ready_session(a)
    a.command(Say("Read a file"))
    reqs = sent(a)
    prompt_req = next(r for r in reqs if r.get("method") == "session/prompt")
    assert prompt_req["params"]["prompt"] == [{"type": "text", "text": "Read a file"}]
    assert a.busy

    upd(a, {"sessionUpdate": "session_info_update", "title": "File Inspection"})
    upd(a, {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "Checking "}})
    upd(a, {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "file."}})
    upd(a, {"sessionUpdate": "tool_call", "toolCallId": "tc-1", "name": "read_file",
            "status": "in_progress", "rawInput": {"Path": "sample.txt"}})
    upd(a, {"sessionUpdate": "tool_call_update", "toolCallId": "tc-1", "name": "read_file",
            "status": "completed", "rawInput": {"Path": "sample.txt"},
            "rawOutput": {"output": "Created At: 2026-11-14T09:00:00-08:00\nCompleted At: 2026-11-14T09:00:01-08:00\n"
                                    "Command exited with code 0.\n\nCommand output:\none\r\ntwo\r\n"}})
    upd(a, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Here "}})
    upd(a, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "it is."}})
    upd(a, {"sessionUpdate": "usage_update", "used": 20000, "size": 1000000})
    a.event({"jsonrpc": "2.0", "id": prompt_req["id"], "result": {"stopReason": "end_turn"}})

    assert not a.busy
    evs = events(a)
    assert any(e["t"] == "name" and e["text"] == "File Inspection" for e in evs)
    assert [e["d"] for e in evs if e["t"] == "delta" and e["kind"] == "think"] == ["Checking ", "file."]
    assert [e["d"] for e in evs if e["t"] == "delta" and e["kind"] == "text"] == ["Here ", "it is."]
    assert any(e.get("blocks") == [{"kind": "think", "text": "Checking file."}] for e in evs)
    assert any(e.get("blocks") == [{"kind": "text", "text": "Here it is."}] for e in evs)
    assert next(e for e in evs if e["t"] == "tool_end")["out"] == "one\ntwo"
    assert any(e["t"] == "status" and "Context 2% used" in e["parts"] for e in evs)


def test_session_load_replays_history_and_falls_back_on_error(agy):
    a = agy
    a.resume, a.session_id = True, "old-session"
    a._on_init({})
    load_req = next(r for r in sent(a) if r.get("method") == "session/load")
    assert load_req["params"]["sessionId"] == "old-session"
    assert a.replaying

    upd(a, {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "Hi"}})
    upd(a, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Hello!"}})
    a.event({"jsonrpc": "2.0", "id": load_req["id"], "result": {"sessionId": "old-session", "configOptions": []}})
    assert not a.replaying
    evs = events(a)
    assert [e["text"] for e in evs if e["t"] == "user"] == ["Hi"]
    assert any(e.get("blocks") == [{"kind": "text", "text": "Hello!"}] for e in evs)
    assert not any(e["t"] == "delta" for e in evs)

    a.p.stdin = io.BytesIO()
    a.resume, a.session_id = True, "missing-session"
    a._on_session_err({"code": -32002, "message": "not found"})
    assert sent(a) == []
    ask = [e for e in events(a) if e.get("t") == "ask"][-1]
    a.handle(Answer(ask["id"], "Start new conversation"))
    assert sent(a)[-1]["method"] == "session/new"


def test_stop_sends_session_cancel_without_restarting(agy):
    a = agy
    ready_session(a)
    a.command(Say("Write an essay"))
    prompt_req = next(r for r in sent(a) if r.get("method") == "session/prompt")
    killed = []
    a.kill = lambda: killed.append(True)
    a.command(Abort())
    assert not killed
    cancel = sent(a)[-1]
    assert cancel == {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "session-1"}}
    a.event({"jsonrpc": "2.0", "id": prompt_req["id"], "result": {"stopReason": "cancelled"}})
    assert not a.busy
    assert any(e["t"] == "note" and e["text"] == "Stopped" for e in events(a))


def test_error_returns_control_and_next_prompt_works(agy):
    a = agy
    ready_session(a)
    a.command(Say("First"))
    req1 = next(r for r in sent(a) if r.get("method") == "session/prompt")
    a.event({"jsonrpc": "2.0", "id": req1["id"], "error": {"code": -32000, "message": "Rate limited"}})
    assert not a.busy
    assert any(e.get("err") and e.get("text") == "Rate limited" for e in events(a))
    a.command(Say("Try again"))
    assert a.busy


def test_model_and_effort_switch_in_place_without_restart(agy):
    a = agy
    ready_session(a)
    killed = []
    a.kill = lambda: killed.append(True)
    a.handle(Menu("/effort", "effort-menu"))
    menu = next(e for e in events(a) if e.get("rid") == "effort-menu")
    assert menu["options"] == ["Low", "Medium", "High", "Xhigh"]
    a.handle(Answer(menu["id"], "Xhigh"))
    req = sent(a)[-1]
    assert req["method"] == "session/set_config_option"
    assert req["params"] == {"sessionId": "session-1", "configId": "thought_level", "value": "xhigh"}
    assert a.effort == a.b.prefs["effort"] == "xhigh" and not killed

    a.set_model("gemini-3.8-flash")
    req = sent(a)[-1]
    assert req["method"] == "session/set_config_option"
    assert req["params"] == {"sessionId": "session-1", "configId": "model", "value": "gemini-3.8-flash"}
    assert a.model == a.b.prefs["model"] == "gemini-3.8-flash" and not killed


def test_fixed_effort_model_explains_why_there_are_no_choices(agy):
    a = agy
    ready_session(a, model="gpt-oss-120b-medium", effort="", efforts=())
    a.handle(Menu("/effort", "fixed"))
    menu = next(e for e in events(a) if e.get("rid") == "fixed")
    assert menu["options"] == [] and "fixed reasoning effort" in menu["message"]

    upd(a, {"sessionUpdate": "config_option_update", "configOptions": [
        {"id": "model", "currentValue": "gemini-pro-orchestrator-neon", "options": []},
        {"id": "mode", "currentValue": "default", "options": []},
    ]})
    a.handle(Menu("/effort", "orch-effort"))
    menu2 = next(e for e in events(a) if e.get("rid") == "orch-effort")
    assert menu2["options"] == [] and "Planner" in menu2["message"] and "Executor" in menu2["message"]


def test_orchestrator_planner_executor_split_controls_and_cli_dir(agy, tmp_path, monkeypatch):
    app_data = tmp_path / "agy-app"
    app_data.mkdir()
    (app_data / "settings.json").write_text(json.dumps({"allowNonWorkspaceAccess": True}), encoding="utf-8")
    monkeypatch.setattr(Agy, "APP_DATA", property(lambda _self: app_data))

    a = agy
    a.session_ready({
        "sessionId": "session-orch",
        "models": {"availableModels": [
            {"modelId": "gemini-4-neon-high", "name": "Gemini 4 Neon (High)"},
            {"modelId": "gemini-4-neon-xhigh", "name": "Gemini 4 Neon (XHigh)"},
            {"modelId": "gemini-4-carbon-medium", "name": "Gemini 4 Carbon (Medium)"},
            {"modelId": "gemini-4-hydrogen-low", "name": "Gemini 4 Hydrogen (Low)"},
            {"modelId": "gemini-4-hydrogen-high", "name": "Gemini 4 Hydrogen (High)"},
            {"modelId": "gemini-pro-orchestrator-neon", "name": "Orchestrator (Neon)"},
        ]},
        "modes": {"currentModeId": "default"},
        "configOptions": [
            {"id": "model", "currentValue": "gemini-pro-orchestrator-neon", "options": [
                {"value": "gemini-4-neon", "name": "Gemini 4 Neon"},
                {"value": "gemini-pro-orchestrator-neon", "name": "Orchestrator (Neon)"},
            ]},
        ],
    })
    assert any(e["t"] == "status" and e.get("orchestrator") is True for e in events(a))

    killed = []
    a.kill = lambda: killed.append(True)
    a.handle(Menu("/planner", "plan-menu"))
    menu = next(e for e in events(a) if e.get("rid") == "plan-menu")
    assert "Gemini 4 Neon (XHigh)" in menu["options"]
    assert all("Orchestrator" not in o for o in menu["options"])
    a.handle(Answer(menu["id"], "Gemini 4 Neon (XHigh)"))
    assert a.orch_planner == "gemini-4-neon-xhigh"
    assert a.b.prefs["orchestrator"] == {"planner": "gemini-4-neon-xhigh"}
    assert a.restarting and len(killed) == 1

    a.restarting = False
    a.slash_executor("low")
    assert a.orch_executor == "gemini-4-hydrogen-low"
    assert a.b.prefs["orchestrator"] == {"planner": "gemini-4-neon-xhigh", "executor": "gemini-4-hydrogen-low"}
    assert any(e["t"] == "status" and any("plan:" in p for p in e["parts"]) and any("exec:" in p for p in e["parts"])
               for e in events(a))

    cli_args = a._cli_dir_args()
    assert cli_args[0] == "--cli_dir_name"
    overlay = json.loads((app_data / cli_args[1] / "settings.json").read_text(encoding="utf-8"))
    assert overlay["allowNonWorkspaceAccess"] is True
    assert overlay["orchestrator"] == {"planner": "gemini-4-neon-xhigh", "executor": "gemini-4-hydrogen-low"}

    a.restarting = False
    a.slash_planner("reset")
    a.slash_executor("reset")
    assert not a.orch_planner and not a.orch_executor and a._cli_dir_args() == []


def test_orchestrator_names_the_preset_models_when_none_are_picked(agy, tmp_path, monkeypatch):
    monkeypatch.setattr(Agy, "APP_DATA", property(lambda _self: tmp_path))
    (tmp_path / "conversations").mkdir()

    def add(sid, idx, label):
        with contextlib.closing(sqlite3.connect(tmp_path / "conversations" / f"{sid}.db")) as db, db:
            db.execute("create table if not exists gen_metadata (idx integer primary key, data blob)")
            db.execute("insert into gen_metadata values (?, ?)",
                       (idx, b"x" * 200 + b"\xaa\x01" + bytes([len(label)]) + label.encode()))

    def parts():
        agy.bar()
        return [e for e in events(agy) if e["t"] == "status"][-1]["parts"]

    ready_session(agy, model="gemini-pro-orchestrator-neon", effort="")
    assert "plan: Neon (Default)" in parts() and not any(p.startswith("exec:") for p in parts())
    add("session-1", 1, "Orchestrator (Neon)")
    assert not any(p.startswith("exec:") for p in parts())
    add("session-1", 2, "Gemini Helium (Orchestrator)")
    assert "exec: Helium (Default)" in parts()

    agy.session_id = "session-2"
    assert "exec: Helium (Default)" in parts(), "a new session shows the last executor seen"
    add("session-2", 1, "Gemini 4 Hydrogen (Orchestrator)")
    assert "exec: Hydrogen (Default)" in parts()
    agy.session_id = "session-3"
    assert "exec: Helium (Default)" in parts(), "an old session does not replace the remembered executor"

    agy.orch_executor = "gemini-4-carbon-low"
    assert "exec: gemini-4-carbon-low" in parts()


def test_update_steps_emits_checklist_events_not_raw_tool_calls(agy):
    a = agy
    ready_session(a)
    a.command(Say("Do the work"))
    upd(a, {
        "sessionUpdate": "tool_call", "toolCallId": "st-1", "name": "update_steps", "status": "in_progress",
        "rawInput": {"steps": [{"title": "Inspect", "status": "in_progress"}, {"title": "Patch", "status": "pending"}]},
    })
    upd(a, {
        "sessionUpdate": "tool_call_update", "toolCallId": "st-1", "name": "update_steps", "status": "completed",
        "rawInput": {"steps": [{"title": "Inspect", "status": "done"}, {"title": "Patch", "status": "in_progress"}]},
    })
    evs = events(a)
    step_evs = [e for e in evs if e["t"] == "steps"]
    assert step_evs[-1]["items"] == [{"title": "Inspect", "status": "done"}, {"title": "Patch", "status": "in_progress"}]
    step_msgs = [e for e in evs if e["t"] == "msg" and e["m"].startswith("steps-")]
    assert len(step_msgs) == 2 and step_msgs[0]["m"] == step_msgs[1]["m"]
    assert step_msgs[-1]["blocks"] == [{"kind": "steps", "items": step_evs[-1]["items"]}]
    assert not any(e["t"] == "msg" and any(b.get("name") == "update_steps" for b in e.get("blocks") or []) for e in evs)
    assert not any(e["t"] == "tool_end" and e["id"] == "st-1" for e in evs)


def test_computer_mcp_flag_passed_in_session_new_and_load(tmp_path, monkeypatch):
    monkeypatch.setattr(Agy, "spawn", lambda self: None)
    monkeypatch.setattr(Agy, "usage", lambda self: None)
    mcp_file = tmp_path / "computer-mcp.json"
    mcp_file.write_text(json.dumps({"mcpServers": {"computer": {"command": "/usr/bin/python3", "args": ["computer_mcp.py", "c.json"]}}}), encoding="utf-8")
    b = Bridge(str(tmp_path), "agy-comp")
    try:
        a = Agy(b, ["--computer-mcp", str(mcp_file)], False, str(tmp_path))
        a.p = type("Process", (), {"stdin": io.BytesIO()})()
        assert "--computer-mcp" not in a.args
        assert a.mcp_servers == [{"name": "computer", "command": "/usr/bin/python3", "args": ["computer_mcp.py", "c.json"], "env": []}]
        assert not a.instructions
        a._on_init({})
        req = sent(a)[-1]
        assert req["method"] == "session/new"
        assert req["params"]["mcpServers"] == a.mcp_servers
        assert req["params"]["_meta"] == {"antigravity": {"eagerMcpServers": ["computer"]}}
        a.resume, a.session_id = True, "conv-1"
        a._on_init({})
        req2 = sent(a)[-1]
        assert req2["method"] == "session/load"
        assert req2["params"]["mcpServers"] == a.mcp_servers
        assert req2["params"]["_meta"] == {"antigravity": {"eagerMcpServers": ["computer"]}}
        a._on_session_err({"code": -32002, "message": "not found"})
        ask = [e for e in events(a) if e.get("t") == "ask"][-1]
        a.handle(Answer(ask["id"], "Start new conversation"))
        req3 = sent(a)[-1]
        assert req3["method"] == "session/new"
        assert req3["params"]["mcpServers"] == a.mcp_servers
        assert req3["params"]["_meta"] == {"antigravity": {"eagerMcpServers": ["computer"]}}
        a.instructions = "Use computer tools."
        assert a._session_meta() == {
            "_meta": {"antigravity": {"systemPrompt": {"append": "Use computer tools."}, "eagerMcpServers": ["computer"]}}
        }
    finally:
        b.out.close()


def test_call_mcp_tool_unwraps_name_args_and_permission_prompt(agy):
    a = agy
    a.yolo = False
    ready_session(a)
    a.active_turns = 1

    upd(a, {
        "sessionUpdate": "tool_call", "toolCallId": "mcp-1", "name": "call_mcp_tool", "status": "in_progress",
        "rawInput": {"ServerName": "playwright", "ToolName": "browser_navigate", "Arguments": {"url": "https://example.com"}},
    })
    upd(a, {
        "sessionUpdate": "tool_call_update", "toolCallId": "mcp-1", "name": "call_mcp_tool",
        "status": "completed", "rawOutput": "Navigated",
    })
    evs = events(a)
    tool_msgs = [e for e in evs if e["t"] == "msg" and e["m"] == "tool-mcp-1"]
    assert len(tool_msgs) == 2
    for m in tool_msgs:
        assert m["blocks"] == [{"kind": "tool", "id": "mcp-1", "name": "playwright.browser_navigate",
                                "args": {"url": "https://example.com"}}]
    assert any(e["t"] == "tool_end" and e["id"] == "mcp-1" and e["out"] == "Navigated" for e in evs)

    a.event({
        "jsonrpc": "2.0", "id": "pm-1", "method": "session/request_permission",
        "params": {
            "sessionId": "session-1",
            "toolCall": {
                "name": "call_mcp_tool",
                "title": "MCP Tool click",
                "rawInput": {"ServerName": "computer", "ToolName": "click", "Arguments": {"x": 10, "y": 20}},
            },
            "options": [
                {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
            ],
        },
    })
    ask = next(e for e in events(a) if e["t"] == "ask")
    assert ask["title"].startswith("Allow computer.click?")


def test_native_permission_request_allow_and_allow_all(agy):
    a = agy
    a.yolo = False
    ready_session(a)
    a.active_turns = 1
    a.event({
        "jsonrpc": "2.0", "id": "p1", "method": "session/request_permission",
        "params": {
            "sessionId": "session-1",
            "toolCall": {"name": "run_command", "title": "git --version", "rawInput": {"CommandLine": "git --version"}},
            "options": [
                {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
            ],
        },
    })
    ask = next(e for e in events(a) if e["t"] == "ask")
    assert "git --version" in ask["title"]
    assert ask["options"] == ["Allow", "Deny", "Allow all for session"]
    a.handle(Answer(ask["id"], "Allow all for session"))
    assert sent(a)[-1] == {"jsonrpc": "2.0", "id": "p1", "result": {"outcome": {"outcome": "selected", "optionId": "allow"}}}
    assert a.allow_all

    a.event({
        "jsonrpc": "2.0", "id": "p2", "method": "session/request_permission",
        "params": {
            "sessionId": "session-1",
            "toolCall": {"name": "run_command", "title": "echo hi"},
            "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"}],
        },
    })
    assert sent(a)[-1] == {"jsonrpc": "2.0", "id": "p2", "result": {"outcome": {"outcome": "selected", "optionId": "allow"}}}


def test_native_permission_request_multi_edit_uses_kind_and_edit_count(agy):
    a = agy
    a.yolo = False
    ready_session(a)
    a.active_turns = 1
    a.event({
        "jsonrpc": "2.0", "id": "p3", "method": "session/request_permission",
        "params": {
            "sessionId": "session-1",
            "toolCall": {
                "kind": "edit",
                "title": "File /C:/proj/nums.py",
                "rawInput": {
                    "Path": "C:\\proj\\nums.py",
                    "Edits": [
                        {"Target": "alpha = 1", "Replacement": "alpha = 10"},
                        {"Target": "delta = 4", "Replacement": "delta = 40"},
                    ],
                },
            },
            "options": [
                {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
            ],
        },
    })
    ask = next(e for e in events(a) if e["t"] == "ask")
    assert ask["title"] == "Allow edit? C:\\proj\\nums.py (2 edits)"


def test_native_elicitation_single_and_multi_select(agy):
    a = agy
    ready_session(a)
    a.event({
        "jsonrpc": "2.0", "id": "e1", "method": "elicitation/create",
        "params": {
            "sessionId": "session-1", "mode": "form", "message": "2 questions",
            "requestedSchema": {
                "type": "object",
                "properties": {
                    "q1": {"type": "string", "title": "Colour?",
                           "oneOf": [{"const": "1", "title": "Red"}, {"const": "2", "title": "Blue"}]},
                    "q1_other": {"type": "string", "title": "Other"},
                    "q2": {"type": "array", "title": "Formats?",
                           "items": {"anyOf": [{"const": "1", "title": "JSON"}, {"const": "2", "title": "YAML"}]}},
                    "q2_other": {"type": "string", "title": "Other"},
                },
            },
        },
    })
    ask1 = [e for e in events(a) if e["t"] == "ask"][-1]
    assert ask1["options"] == ["Red", "Blue"] and not ask1["multi"]
    a.handle(Answer(ask1["id"], "Blue"))
    ask2 = [e for e in events(a) if e["t"] == "ask"][-1]
    assert ask2["options"] == ["JSON", "YAML"] and ask2["multi"]
    a.handle(Answer(ask2["id"], ["JSON", "YAML"]))
    assert sent(a)[-1] == {
        "jsonrpc": "2.0", "id": "e1",
        "result": {"action": "accept", "content": {"q1": "2", "q2": ["1", "2"]}},
    }


def test_mode_switch_in_place_and_restarts_when_leaving_yolo(agy):
    a = agy
    ready_session(a)
    killed = []
    a.kill = lambda: killed.append(True)
    a.handle(Menu("/mode", "mode"))
    menu = next(e for e in events(a) if e.get("rid") == "mode")
    a.handle(Answer(menu["id"], "Plan"))
    assert a.mode == a.b.prefs["mode"] == "plan" and not a.yolo and not killed
    assert sent(a)[-1]["method"] == "session/set_mode"
    assert sent(a)[-1]["params"] == {"sessionId": "session-1", "modeId": "plan"}

    a.yolo = True
    a.slash_mode("ask")
    assert not a.yolo and a.restarting and killed


def test_agy_auto_mode_stays_non_yolo_and_prompts_while_yolo_is_separate(agy):
    a = agy
    ready_session(a)
    killed = []
    a.kill = lambda: killed.append(True)

    a.yolo = True
    a.slash_mode("auto")
    assert a.mode == "auto" and not a.yolo and a.restarting and killed
    assert a.b.prefs["mode"] == "auto" and a.b.prefs["yolo"] is False

    a.restarting = False
    a.active_turns = 1
    a.event({
        "jsonrpc": "2.0", "id": "p-irrev", "method": "session/request_permission",
        "params": {
            "sessionId": "session-1",
            "toolCall": {"name": "run_command", "title": "rm -rf /tmp/x", "rawInput": {"CommandLine": "rm -rf /tmp/x"}},
            "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                        {"optionId": "deny", "name": "Deny", "kind": "reject_once"}],
        },
    })
    assert any(e["t"] == "ask" and "rm -rf /tmp/x" in e["title"] for e in events(a))

    a.current_mode = "plan"
    a.slash_mode("yolo")
    assert a.yolo and a.mode == "yolo"
    assert sent(a)[-1]["method"] == "session/set_mode"
    assert sent(a)[-1]["params"] == {"sessionId": "session-1", "modeId": "default"}


def test_compact_runs_natively_in_place(agy):
    a = agy
    ready_session(a)
    a.slash_compact("keep decisions")
    req = sent(a)[-1]
    assert req["method"] == "session/prompt"
    assert req["params"]["prompt"] == [{"type": "text", "text": "/compact keep decisions"}]
    assert a.busy


def test_native_info_slash_command_uses_print_call(agy, monkeypatch):
    import subprocess

    from deck.bridge import util
    a = agy
    monkeypatch.setattr(util, "resolve", lambda _: ["agy"])
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        return type("Result", (), {"stdout": json.dumps({"status": "SUCCESS", "response": "Available commands"})})()
    monkeypatch.setattr(subprocess, "run", run)
    a.handle(Say("/help"))
    assert calls[0][:3] == ["agy", "-p", "/help"]
    assert any(e.get("blocks") == [{"kind": "text", "text": "Available commands"}] for e in events(a))
    assert not a.busy


def test_spawn_uses_acp_stdio_and_passes_yolo_flag(agy, monkeypatch):
    from deck.bridge import util
    a = agy
    a.yolo, a.notes_synced = True, True
    monkeypatch.setattr(util, "resolve", lambda _: ["agy"])
    started = []
    monkeypatch.setattr(a, "start", started.append, raising=False)
    REAL_SPAWN(a)
    assert "acp" in started[0] and "--stdio" in started[0] and Agy.YOLO in started[0]


@pytest.mark.parametrize("windows", [False, True])
def test_default_install_found_without_updated_path(tmp_path, monkeypatch, windows):
    monkeypatch.setattr(config, "WINDOWS", windows)
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(agent_programs.shutil, "which", lambda _: None)
    binary = tmp_path / "local/agy/bin/agy.exe" if windows else tmp_path / ".local/bin/agy"
    assert not agent_programs.find_binary("agy")
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"")
    assert agent_programs.find_binary("agy") == str(binary)
    assert resolve("agy") == [str(binary)]


def test_agy_key_launches_chat_with_deck_context_and_supports_xhigh(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "NOTES", tmp_path / "notes")
    monkeypatch.setattr(config, "CHAT_DIR", tmp_path / "chat")
    monkeypatch.setattr(agent_context, "deck_context", lambda *_: "Deck context")
    assert "xhigh" in agent_catalog.SPECS["agy"].efforts and "max" in agent_catalog.SPECS["agy"].efforts
    key = buttons.clean_button({"label": "Antigravity", "type": "agy", "text": "Hello"})
    key.update(chat=True, session="agy-test", model="gemini-4-neon-high", effort="xhigh")
    argv = agent_launch.build_argv(key)
    assert "agy" in argv and "--deck-context" in argv
    assert "gemini-4-neon-xhigh" in argv
    assert (tmp_path / "agy-test-context.md").read_text(encoding="utf-8").strip() == "Deck context"


def test_agy_usage_matches_orchestrator_formats_used_and_shares_cache(tmp_path, monkeypatch):
    from deck.bridge import agy as agy_mod

    groups = [
        {
            "name": "Gemini Models",
            "description": "Models within this group: Gemini 4 Neon, Orchestrator (Neon), Orchestrator (Argon)",
            "buckets": [
                {"window": "weekly", "remaining_fraction": 0.27},
                {"window": "5h", "remaining_fraction": 0.78, "reset_time": "2026-12-25T03:45:50Z"},
            ],
        },
        {
            "name": "Claude and GPT models",
            "description": "Models within this group: Claude Opus 5.5, Claude Sonnet 5.5",
            "buckets": [
                {"window": "weekly", "remaining_fraction": 0.90},
                {"window": "5h", "remaining_fraction": 1.0},
            ],
        },
    ]
    assert agy_mod._format_usage_chips("gemini-4-neon", groups) == ["5h 22% used, resets 2026-12-25T03:45Z", "wk 73% used"]
    assert agy_mod._format_usage_chips("orchestrator-neon", groups) == ["5h 22% used, resets 2026-12-25T03:45Z", "wk 73% used"]
    assert agy_mod._format_usage_chips("claude-opus-5-5", groups) == ["5h 0% used", "wk 10% used"]

    monkeypatch.setattr(Agy, "spawn", lambda self: None)
    calls = []

    class FakeProc:
        stdout = json.dumps({"command": {"data": {"groups": groups}}})

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return FakeProc()

    monkeypatch.setattr(agy_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(agy_mod.util, "resolve", lambda cmd: [cmd])

    class SyncThread:
        def __init__(self, target, daemon=True):
            self._t = target

        def start(self):
            self._t()

    monkeypatch.setattr(agy_mod.threading, "Thread", SyncThread)

    b1 = Bridge(str(tmp_path), "agy-u1")
    a1 = Agy(b1, ["--model", "orchestrator-neon"], False, str(tmp_path))
    a1.usage()
    assert len(calls) == 1
    assert a1.limits == ["5h 22% used, resets 2026-12-25T03:45Z", "wk 73% used"]

    b2 = Bridge(str(tmp_path), "agy-u2")
    a2 = Agy(b2, ["--model", "claude-opus-5-5"], False, str(tmp_path))
    a2.usage()
    assert len(calls) == 1
    assert a2.limits == ["5h 0% used", "wk 10% used"]
    b1.out.close()
    b2.out.close()


def test_agy_abort_cancels_pending_asks_and_restart_emits_clear(agy, monkeypatch):
    agy.busy, agy.session_id = True, "c1"
    agy.asks["acp-perm-1"] = (99, {"Allow": "opt-allow"})
    agy.quiz = Quiz("qz1", [{"question": "Q", "options": ["A"]}], lambda _a: None)
    agy.command(Abort())
    reqs = sent(agy)
    assert any(r.get("id") == 99 and r["result"]["outcome"]["outcome"] == "cancelled" for r in reqs)
    assert any(r.get("method") == "session/cancel" for r in reqs)
    assert not agy.asks and agy.quiz is None

    monkeypatch.setattr(agy, "kill", lambda: None)
    turns = iter([0, 0])
    def fake_pump(_handler=None):
        code = next(turns)
        if agy.restarting is False and code == 0 and not any(e.get("t") == "clear" for e in events(agy)):
            agy.restart()
        return code
    monkeypatch.setattr(agy, "pump", fake_pump)
    monkeypatch.setattr(agy, "_init_acp", lambda: None)
    assert agy.run("") == 0
    assert any(e["t"] == "clear" for e in events(agy))


def test_agy_awaits_prefs_before_draining_queued_prompt(agy, monkeypatch):
    agy.ready = False
    order = []
    monkeypatch.setattr(agy, "request", lambda method, params, then=None, fail=None: order.append({"method": method, "params": params}) or (then and then({})))
    agy.handle(Say("queued first"))
    assert not order

    pending_done = []
    monkeypatch.setattr(agy, "_sync_session_prefs", lambda done: order.append({"method": "pref"}) or pending_done.append(done))
    agy.session_ready({"sessionId": "s1"})
    assert [x["method"] for x in order] == ["pref"] and agy.ready is False
    pending_done[0]()
    assert agy.ready is True and [x["method"] for x in order] == ["pref", "session/prompt"]


def test_agy_tool_call_fallback_ids_are_unique(agy):
    upd(agy, {"sessionUpdate": "tool_call", "title": "Bash", "rawInput": {"command": "ls"}})
    upd(agy, {"sessionUpdate": "tool_call", "title": "Bash", "rawInput": {"command": "pwd"}})
    tool_ids = [b["id"] for e in events(agy) if e["t"] == "msg"
                for b in e.get("blocks", []) if b.get("kind") == "tool"]
    assert len(tool_ids) == 2 and tool_ids[0] != tool_ids[1]


def test_edited_path_recognizes_agy_edit_and_write_tools():
    assert edited_path({"name": "edit_file", "args": {"Path": "/repo/app.py"}}) == "/repo/app.py"
    assert edited_path({"name": "write_file", "args": {"Path": "/repo/new.py"}}) == "/repo/new.py"


def test_default_model_consumed_once_and_session_pick_wins(agy):
    a = Agy(agy.b, ["--model", "gemini-test-high"], False, agy.cwd)
    assert a.model == "gemini-test-high" and "--model" not in a.args
    agy.b.prefs["model"] = "session-model"
    a = Agy(agy.b, ["--model", "gemini-test-high"], True, agy.cwd)
    assert a.model == "session-model"


def test_normalize_steps():
    from deck.bridge.bridge import normalize_steps

    assert normalize_steps([
        {"title": "Read", "status": "completed"},
        {"content": "Edit", "status": "inProgress"},
        {"step": "Skip me", "status": "skipped"},
        {"title": "Oops", "status": "failed"},
        {"title": "   ", "status": "pending"},
    ]) == [
        {"title": "Read", "status": "done"},
        {"title": "Edit", "status": "in_progress"},
        {"title": "Skip me", "status": "skipped"},
        {"title": "Oops", "status": "failed"},
    ]


def test_queued_initial_prompt_stays_working_until_turn_ends(agy):
    a = agy
    a.queue.append("Investigate the bug")
    ready_session(a)
    prompt_req = next(r for r in sent(a) if r.get("method") == "session/prompt")
    assert a.busy and a.active_turns == 1
    assert [e["s"] for e in events(a) if e["t"] == "state"] == ["working"]
    assert a.b.status["state"] == "working"

    a.event({"jsonrpc": "2.0", "id": prompt_req["id"], "result": {"stopReason": "end_turn"}})
    assert not a.busy and a.active_turns == 0
    assert [e["s"] for e in events(a) if e["t"] == "state"] == ["working", "your_turn"]
    assert a.b.status["state"] == "your_turn"


def test_agy_native_queue_dispatches_while_busy_and_abort_declines_quiz(agy):
    assert Agy.NATIVE_QUEUE is True
    ready_session(agy)
    agy.working(True)
    agy.handle(Say("follow up while background task runs"))
    prompts = [r for r in sent(agy) if r.get("method") == "session/prompt"]
    assert len(prompts) == 1 and "follow up while background task runs" in prompts[0]["params"]["prompt"][0]["text"]
    assert not agy.held

    declined = []
    agy.quiz = Quiz("qz1", [{"question": "Q", "options": ["A"]}], lambda ans: declined.append(ans))
    agy.command(Abort())
    assert declined == [None]
    assert agy.quiz is None


def test_idle_session_ready_without_initial_prompt_emits_your_turn(agy):
    a = agy
    ready_session(a)
    assert not a.busy and a.active_turns == 0
    assert [e["s"] for e in events(a) if e["t"] == "state"] == ["your_turn"]
    assert a.b.status["state"] == "your_turn"


def test_orchestrator_split_defers_restart_while_busy_and_applies_after_turn(agy):
    a = agy
    ready_session(a, model="gemini-pro-orchestrator-neon", effort="")
    killed = []
    a.kill = lambda: killed.append(True)

    a.command(Say("Hill climb on voice models"))
    prompt_req = next(r for r in sent(a) if r.get("method") == "session/prompt")
    assert a.active_turns == 1

    a.set_orchestrator_role("planner", "gemini-4-hydrogen-high")
    a.set_orchestrator_role("executor", "gemini-4-neon-high")
    assert not killed and not a.restarting
    assert a._pending_restart is True
    assert any(e["t"] == "note" and "applies after current turn" in e["text"] for e in events(a))

    a.event({"jsonrpc": "2.0", "id": prompt_req["id"], "result": {"stopReason": "end_turn"}})
    assert a.active_turns == 0
    assert a.restarting and len(killed) == 1
    assert a.b.prefs["orchestrator"] == {"planner": "gemini-4-hydrogen-high", "executor": "gemini-4-neon-high"}


def test_orchestrator_split_restarts_again_when_changed_while_not_ready(agy):
    a = agy
    ready_session(a, model="gemini-pro-orchestrator-neon", effort="")
    killed = []
    a.kill = lambda: killed.append(True)

    a.set_orchestrator_role("planner", "gemini-4-hydrogen-high")
    assert a.restarting and len(killed) == 1
    a.restarting = False
    a.ready = False
    a._spawned_orch = ("gemini-4-hydrogen-high", "")

    a.set_orchestrator_role("executor", "gemini-4-neon-high")
    assert a.restarting and len(killed) == 2
    assert a.b.prefs["orchestrator"] == {"planner": "gemini-4-hydrogen-high", "executor": "gemini-4-neon-high"}


def test_agy_usage_skips_mid_turn_and_deduplicates_concurrent_fetches(tmp_path, monkeypatch):
    from deck.bridge import agy as agy_mod

    monkeypatch.setattr(Agy, "spawn", lambda self: None)
    calls = []
    monkeypatch.setattr(agy_mod.util, "resolve", lambda cmd: [cmd])
    monkeypatch.setattr(agy_mod.threading, "Thread",
                        lambda target, daemon=True: type("T", (), {"start": lambda self: calls.append(target)})())

    b1 = Bridge(str(tmp_path), "agy-dedup-1")
    b2 = Bridge(str(tmp_path), "agy-dedup-2")
    try:
        a1 = Agy(b1, ["--model", "gemini-4-neon"], False, str(tmp_path))
        a2 = Agy(b2, ["--model", "gemini-4-neon"], False, str(tmp_path))
        a1._on_usage_update({"used": 5000, "size": 100000})
        assert len(calls) == 0

        a1.usage()
        assert len(calls) == 1
        a2.usage()
        assert len(calls) == 1
    finally:
        b1.out.close()
        b2.out.close()


def test_orchestrator_split_persists_to_next_session_and_respects_reset_and_clean(tmp_path, monkeypatch):
    app_data = tmp_path / "agy-app"
    app_data.mkdir()
    (app_data / "settings.json").write_text(
        json.dumps({"orchestrator": {"planner": "gemini-4-carbon-low"}}), encoding="utf-8"
    )
    monkeypatch.setattr(Agy, "APP_DATA", property(lambda _self: app_data))
    monkeypatch.setattr(Agy, "spawn", lambda self: None)

    b1 = Bridge(str(tmp_path), "agy-orch-1")
    b2 = Bridge(str(tmp_path), "agy-orch-2")
    b3 = Bridge(str(tmp_path), "agy-orch-3")
    b_clean = Bridge(str(tmp_path), "agy-orch-clean")
    b_clean.clean = True
    try:
        a1 = Agy(b1, ["--model", "gemini-pro-orchestrator-neon"], False, str(tmp_path))
        a1.kill = lambda: None
        assert a1.orch_planner == "gemini-4-carbon-low" and a1.orch_executor == ""

        a1.set_orchestrator_role("planner", "gemini-4-neon-xhigh")
        a1.restarting = False
        a1.set_orchestrator_role("executor", "gemini-4-hydrogen-low")

        a2 = Agy(b2, ["--model", "gemini-pro-orchestrator-neon"], False, str(tmp_path))
        a2.kill = lambda: None
        assert a2.orch_planner == "gemini-4-neon-xhigh"
        assert a2.orch_executor == "gemini-4-hydrogen-low"
        cli_args = a2._cli_dir_args()
        assert cli_args[0] == "--cli_dir_name"
        overlay = json.loads((app_data / cli_args[1] / "settings.json").read_text(encoding="utf-8"))
        assert overlay["orchestrator"] == {"planner": "gemini-4-neon-xhigh", "executor": "gemini-4-hydrogen-low"}

        a_clean = Agy(b_clean, ["--model", "gemini-pro-orchestrator-neon"], False, str(tmp_path))
        a_clean.kill = lambda: None
        assert a_clean.orch_planner == "gemini-4-carbon-low" and a_clean.orch_executor == ""
        a_clean.set_orchestrator_role("planner", "gemini-4-helium-medium")

        a2.slash_planner("reset")
        a2.restarting = False
        a2.slash_executor("reset")

        a3 = Agy(b3, ["--model", "gemini-pro-orchestrator-neon"], False, str(tmp_path))
        assert a3.orch_planner == "" and a3.orch_executor == "" and a3._cli_dir_args() == []
    finally:
        for br in (b1, b2, b3, b_clean):
            br.out.close()
