import json
import sys
from pathlib import Path

from deck.agents import agent_programs
from deck.bridge.acp import Acp
from deck.bridge.bridge import Bridge
from deck.bridge.protocol import Abort, Answer, Say
from deck.core import settings


def _events(b: Bridge) -> list[dict]:
    return [json.loads(line) for line in b.out_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_acp_full_protocol_turn_tools_plan_permission_fs(tmp_path):
    b = Bridge(str(tmp_path / "chat"), "acp-test")
    (tmp_path / "sample.txt").write_text("hello world\n", encoding="utf-8")

    a = Acp(b, ["--acp-cmd", f"{sys.executable} -V", "--yolo"], False, str(tmp_path))
    sent = []
    a.send = lambda obj: sent.append(obj)

    a.request("initialize", {"protocolVersion": 1}, a._on_init, a._on_init_err)
    init_id = sent[-1]["id"]
    a.event({"jsonrpc": "2.0", "id": init_id, "result": {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}})

    assert sent[-1]["method"] == "session/new"
    sess_id_req = sent[-1]["id"]
    a.event({
        "jsonrpc": "2.0", "id": sess_id_req,
        "result": {
            "sessionId": "acp-sess-42",
            "models": {"currentModelId": "demo-model", "availableModels": [{"modelId": "demo-model", "name": "Demo"}]},
            "modes": {"currentModeId": "code", "availableModes": [{"id": "code", "name": "Code"}]},
        },
    })
    assert a.session_id == "acp-sess-42"
    assert a.ready

    a.command(Say("Inspect sample.txt"))
    prompt_req = sent[-1]
    assert prompt_req["method"] == "session/prompt"
    assert prompt_req["params"]["sessionId"] == "acp-sess-42"

    a.event({"jsonrpc": "2.0", "id": "fs1", "method": "fs/read_text_file", "params": {"path": "sample.txt"}})
    assert sent[-1] == {"jsonrpc": "2.0", "id": "fs1", "result": {"content": "hello world\n"}}

    a.event({"jsonrpc": "2.0", "id": "fs2", "method": "fs/read_text_file", "params": {"path": "../escape.txt"}})
    assert "error" in sent[-1]

    a.event({
        "jsonrpc": "2.0", "id": "p1", "method": "session/request_permission",
        "params": {"toolCall": {"title": "Run tests"}, "options": [{"optionId": "allow_once", "kind": "allow_once", "name": "Allow"}]},
    })
    assert sent[-1]["result"]["outcome"] == {"outcome": "selected", "optionId": "allow_once"}

    a.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "Checking file"}}}})
    a.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "plan", "entries": [{"content": "Read file", "status": "completed"}, {"content": "Reply", "status": "in_progress"}]}}})
    a.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "Read", "rawInput": {"path": "sample.txt"}}}})
    a.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed", "rawOutput": {"output": "hello world"}}}})
    a.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "All good."}}}})
    a.event({"jsonrpc": "2.0", "id": prompt_req["id"], "result": {"stopReason": "end_turn"}})

    evs = _events(b)
    assert any(e.get("t") == "steps" and len(e.get("items", [])) == 2 for e in evs)
    assert any(e.get("t") == "tool_end" and e.get("id") == "t1" and e.get("out") == "hello world" for e in evs)
    assert any(e.get("t") == "msg" and any(blk.get("text") == "All good." for blk in e.get("blocks", [])) for e in evs)

    a.command(Abort())
    assert sent[-1] == {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "acp-sess-42"}}


def test_acp_interactive_permission_card_and_binary_discovery(tmp_path, monkeypatch):
    b = Bridge(str(tmp_path / "chat2"), "acp-perm")
    a = Acp(b, ["--acp-cmd", f"{sys.executable} -V"], False, str(tmp_path))
    sent = []
    a.send = lambda obj: sent.append(obj)

    a.event({
        "jsonrpc": "2.0", "id": "p2", "method": "session/request_permission",
        "params": {"toolCall": {"title": "Write config"}, "options": [
            {"optionId": "allow_once", "kind": "allow_once", "name": "Allow once"},
            {"optionId": "reject", "kind": "reject_once", "name": "Reject"},
        ]},
    })
    assert a.asking() is True
    ask_ev = next(e for e in _events(b) if e.get("t") == "ask")
    a.command(Answer(ask_ev["id"], "Allow once"))
    assert sent[-1] == {"jsonrpc": "2.0", "id": "p2", "result": {"outcome": {"outcome": "selected", "optionId": "allow_once"}}}
    assert a.asking() is False

    monkeypatch.setattr(settings, "load_settings", dict)
    monkeypatch.delenv("DECK_ACP_CMD", raising=False)
    assert agent_programs.find_binary("acp") == ""

    monkeypatch.setattr(settings, "load_settings", lambda: {"acp_command": f'"{Path(sys.executable).as_posix()}" -c "pass"'})
    assert Path(agent_programs.find_binary("acp")).resolve() == Path(sys.executable).resolve()


def test_acp_slash_mode_clears_yolo_and_allow_all(tmp_path):
    b = Bridge(str(tmp_path / "chat3"), "acp-mode")
    a = Acp(b, ["--acp-cmd", f"{sys.executable} -V", "--yolo"], False, str(tmp_path))
    sent = []
    a.send = lambda obj: sent.append(obj)
    a.session_id, a.ready = "acp-sess-99", True
    a.available_modes = [("Ask", "ask"), ("Plan", "plan")]
    a.allow_all = True
    assert a.yolo is True

    a.slash_mode("plan")
    assert sent[-1]["method"] == "session/set_mode"
    assert sent[-1]["params"] == {"sessionId": "acp-sess-99", "modeId": "plan"}
    # Before confirmation, permissions are not falsely shown as downgraded.
    assert a.yolo is True
    a.event({"jsonrpc": "2.0", "id": sent[-1]["id"], "result": {}})
    assert a.yolo is False and a.allow_all is False and a.mode == "plan" and a.current_mode == "plan"
    assert b.prefs["mode"] == "plan" and b.prefs["yolo"] is False

    a.event({
        "jsonrpc": "2.0", "id": "p3", "method": "session/request_permission",
        "params": {"toolCall": {"title": "Run shell"}, "options": [{"optionId": "allow_once", "kind": "allow_once", "name": "Allow"}]},
    })
    assert a.asking() is True

    a.slash_mode("yolo")
    assert a.yolo is True and a.mode == "yolo" and b.prefs["yolo"] is True

    # Rejected mode switch keeps actual full-access mode and reports error.
    a.slash_mode("plan")
    rid = sent[-1]["id"]
    a.event({"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": "denied"}})
    assert a.yolo is True and a.mode == "yolo" and b.prefs["yolo"] is True
    assert [e for e in _events(b) if e.get("t") == "status"][-1]["mode"] == "yolo"
    assert any(e.get("t") == "note" and e.get("err") and "denied" in e.get("text", "") for e in _events(b))
    b.out.close()


def test_acp_failed_resume_does_not_start_fresh_or_send_queued_prompts(tmp_path):
    b = Bridge(str(tmp_path / "chat-resume"), "acp-resume")
    b.save(resume="old-sess")
    b.out.close()
    b = Bridge(str(tmp_path / "chat-resume"), "acp-resume")
    a = Acp(b, ["--acp-cmd", f"{sys.executable} -V"], True, str(tmp_path))
    sent = []
    a.send = sent.append
    a.queue.append("continue where we left off")

    a._on_init({"agentCapabilities": {"loadSession": True}})
    assert sent[-1]["method"] == "session/load"
    a.event({"jsonrpc": "2.0", "id": sent[-1]["id"], "error": {"message": "session missing"}})

    # Must NOT auto-open session/new or send queued instructions without context.
    assert [m["method"] for m in sent] == ["session/load"]
    assert a.queue == [] and not a.ready and a._resume_failed
    assert b.status["resume"] == "old-sess"
    evs = _events(b)
    assert any(e.get("t") == "note" and e.get("err") and "session missing" in e.get("text", "")
               and "1 queued message" in e.get("text", "") for e in evs)
    ask = [e for e in evs if e.get("t") == "ask"][-1]
    assert ask["options"] == ["Retry resume", "Start new conversation"]

    # Sending a message while resume is unresolved refuses instead of silently queueing.
    a.command(Say("do something"))
    assert [m["method"] for m in sent] == ["session/load"]

    # Choosing Retry resume retries session/load with the original session id.
    a.handle(Answer(ask["id"], "Retry resume"))
    assert sent[-1]["method"] == "session/load" and sent[-1]["params"]["sessionId"] == "old-sess"
    a.event({"jsonrpc": "2.0", "id": sent[-1]["id"], "error": {"message": "still gone"}})
    ask2 = [e for e in _events(b) if e.get("t") == "ask"][-1]

    # Choosing Start new conversation opens session/new without sending the dropped prompt.
    a.handle(Answer(ask2["id"], "Start new conversation"))
    assert sent[-1]["method"] == "session/new"
    a.event({"jsonrpc": "2.0", "id": sent[-1]["id"], "result": {"sessionId": "fresh-1"}})
    assert a.session_id == "fresh-1" and a.ready
    assert not any(m.get("method") == "session/prompt" for m in sent)
    b.out.close()


def test_acp_resume_without_load_capability_does_not_silently_start_new(tmp_path):
    b = Bridge(str(tmp_path / "chat-nocap"), "acp-nocap")
    b.save(resume="old-sess")
    b.out.close()
    b = Bridge(str(tmp_path / "chat-nocap"), "acp-nocap")
    a = Acp(b, ["--acp-cmd", f"{sys.executable} -V"], True, str(tmp_path))
    sent = []
    a.send = sent.append
    a.queue.append("continue")

    a._on_init({"agentCapabilities": {"loadSession": False}})
    assert sent == []
    assert a.queue == [] and a._resume_failed
    ask = [e for e in _events(b) if e.get("t") == "ask"][-1]
    assert ask["options"] == ["Start new conversation"]
    b.out.close()


def test_acp_usage_update_shows_context_and_cost_and_loads_mcp_config(tmp_path):
    mcp_file = tmp_path / "deck-mcp.json"
    mcp_file.write_text(json.dumps({"mcpServers": {"deck": {"command": sys.executable, "args": ["deck_mcp.py"]}}}), encoding="utf-8")
    b = Bridge(str(tmp_path / "chat4"), "acp-usage")
    a = Acp(b, ["--acp-cmd", f"{sys.executable} -V", "--mcp-config", str(mcp_file)], False, str(tmp_path))
    a.model = "demo-model"
    assert a.mcp_servers == [{"name": "deck", "command": sys.executable, "args": ["deck_mcp.py"], "env": []}]
    a.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "usage_update", "used": 25_000, "size": 100_000, "cost": {"amount": 0.123, "currency": "USD"},
    }}})
    status = [e for e in _events(b) if e.get("t") == "status"][-1]
    assert status["parts"] == ["demo-model", "Context 25% used", "$0.12"]
    b.out.close()


def test_acp_compaction_notice_and_goal_updates(tmp_path):
    b = Bridge(str(tmp_path / "chat5"), "acp-meta")
    a = Acp(b, ["--acp-cmd", f"{sys.executable} -V"], False, str(tmp_path))
    a.model = "demo-model"

    a.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "compaction_update", "status": "completed",
    }}})
    a.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "compaction_update", "status": "failed", "error": "Too large",
    }}})
    a.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "notice", "severity": "error", "title": "Auth", "description": "Expired",
    }}})
    a.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "session_info_update",
        "_meta": {"jetbrains": {"air": {"goal": {"objective": "finish migration", "status": "active"}}}},
    }}})
    evs = _events(b)
    assert any(e.get("t") == "note" and e.get("text") == "Conversation compacted" for e in evs)
    assert any(e.get("t") == "note" and e.get("err") and e.get("text") == "Too large" for e in evs)
    assert any(e.get("t") == "note" and e.get("err") and e.get("text") == "Auth: Expired" for e in evs)
    assert "Goal: finish migration" in [e for e in evs if e.get("t") == "status"][-1]["parts"]

    a.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "session_info_update",
        "_meta": {"jetbrains": {"air": {"goal": {"objective": "finish migration", "status": "complete"}}}},
    }}})
    evs = _events(b)
    assert any(e.get("t") == "note" and e.get("text") == "Goal met" for e in evs)
    assert a.goal == ""
    assert "Goal: finish migration" not in [e for e in evs if e.get("t") == "status"][-1]["parts"]
    b.out.close()


def test_acp_mid_turn_steering_and_fallbacks(tmp_path):
    b = Bridge(str(tmp_path / "chat6"), "acp-steer")
    a = Acp(b, ["--acp-cmd", f"{sys.executable} -V"], False, str(tmp_path))
    sent = []
    a.send = sent.append
    a.session_id, a.ready = "s-steer", True

    a._on_init({"agentCapabilities": {"loadSession": True}, "_meta": {"steering": {"supported": True}}})
    assert a.steering_supported is True

    a.command(Say("first"))
    assert sent[-1]["method"] == "session/prompt"
    assert a.active_turns == 1

    # Injected mid-turn steer does not increment active_turns.
    a.command(Say("nudge"))
    steer_req = sent[-1]
    assert steer_req["method"] == "_session/steering"
    assert steer_req["params"]["_meta"] == {"steering": {"idleBehavior": "promptRequired"}}
    a.event({"jsonrpc": "2.0", "id": steer_req["id"], "result": {"outcome": "injected"}})
    assert a.active_turns == 1
    assert len([m for m in sent if m.get("method") == "session/prompt"]) == 1

    # promptRequired / failed / RPC error fall back to session/prompt without duplicate b.user().
    for reply in ({"result": {"outcome": "promptRequired"}}, {"result": {"outcome": "failed"}},
                  {"error": {"code": -32601, "message": "nope"}}):
        users_before = sum(1 for e in _events(b) if e.get("t") == "user")
        prompts_before = sum(1 for m in sent if m.get("method") == "session/prompt")
        a.command(Say("follow-up"))
        rid = sent[-1]["id"]
        assert sent[-1]["method"] == "_session/steering"
        a.event({"jsonrpc": "2.0", "id": rid, **reply})
        assert sum(1 for e in _events(b) if e.get("t") == "user") == users_before + 1
        assert sum(1 for m in sent if m.get("method") == "session/prompt") == prompts_before + 1
    b.out.close()


def test_acp_terminal_output_meta_and_air_elicitation_note(tmp_path):
    from deck.bridge.acp import _parse_elicitation

    b = Bridge(str(tmp_path / "chat7"), "acp-meta2")
    a = Acp(b, ["--acp-cmd", f"{sys.executable} -V"], False, str(tmp_path))

    a.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "tool_call", "toolCallId": "cmd1", "title": "echo",
    }}})
    a.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "tool_call_update", "toolCallId": "cmd1",
        "_meta": {"terminal_output_delta": {"data": "hello "}},
    }}})
    a.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "tool_call_update", "toolCallId": "cmd1",
        "_meta": {"terminal_output_delta": {"data": "world"}},
    }}})
    a.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "tool_call_update", "toolCallId": "cmd1", "status": "completed",
    }}})
    a.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "tool_call", "toolCallId": "cmd2", "title": "ls", "status": "completed",
        "_meta": {"terminal_output": {"data": "a.py\nb.py"}},
    }}})
    tool_ends = [e for e in _events(b) if e.get("t") == "tool_end"]
    assert any(e.get("id") == "cmd1" and e.get("out") == "hello world" for e in tool_ends)
    assert any(e.get("id") == "cmd2" and e.get("out") == "a.py\nb.py" for e in tool_ends)

    specs = _parse_elicitation({
        "type": "object",
        "properties": {
            "choice": {"title": "Pick", "type": "string", "oneOf": [{"const": "a", "title": "A"}]},
            "choice_note": {"title": "Additional answer or note", "type": "string",
                            "_meta": {"jetbrains": {"air": {"customAnswer": True}}}},
        },
    })
    assert len(specs) == 1
    assert specs[0]["key"] == "choice" and specs[0]["other_key"] == "choice_note" and specs[0]["other"] is True
    b.out.close()


def _claude_form(*questions):
    """The form claude-agent-acp 0.119 sends for AskUserQuestion."""
    props = {}
    for i, (header, text, multi) in enumerate(questions):
        opts = [{"const": n, "title": n, "description": f"about {n}"} for n in ("One", "Two")]
        field = {"title": header, **({"description": text} if len(questions) > 1 else {})}
        props[f"question_{i}"] = {**field, **({"type": "array", "items": {"anyOf": opts}} if multi
                                              else {"type": "string", "oneOf": opts})}
        props[f"question_{i}_custom"] = {"type": "string", "title": "Other", "description": "Type your own answer"}
    message = questions[0][1] if len(questions) == 1 else "Please answer the following questions."
    return {"mode": "form", "message": message, "requestedSchema": {"type": "object", "properties": props}}


def test_claude_question_shows_its_text_and_option_details_as_one_card(tmp_path):
    from deck.bridge.protocol import Answer

    b = Bridge(str(tmp_path / "chat9"), "acp-ask")
    a = Acp(b, ["--acp-cmd", f"{sys.executable} -V"], False, str(tmp_path))
    sent = []
    a.send = sent.append

    def ask(rid, *questions):
        a.event({"jsonrpc": "2.0", "id": rid, "method": "elicitation/create", "params": _claude_form(*questions)})

    def card():
        return [e for e in _events(b) if e.get("t") == "ask"][-1]

    ask("q1", ("Header", "Which one?", False))
    assert card()["title"] == "Which one?" and card()["options"] == ["One", "Two"]
    assert card()["hints"] == ["about One", "about Two"] and card()["other"] is True
    a.handle(Answer(card()["id"], "Two"))
    assert sent[-1]["result"] == {"action": "accept", "content": {"question_0": "Two"}}

    ask("q2", ("Header", "Which one?", False))
    a.handle(Answer(card()["id"], {"other": "mine"}))
    assert sent[-1]["result"] == {"action": "accept", "content": {"question_0_custom": "mine"}}

    ask("q3", ("A", "First?", False), ("B", "Second?", True))
    assert card()["title"] == "First? (1 of 2)"
    a.handle(Answer(card()["id"], "One"))
    assert card()["title"] == "Second? (2 of 2)" and card()["multi"] is True
    a.handle(Answer(card()["id"], ["One", "Two", "extra"]))
    assert sent[-1]["result"] == {"action": "accept", "content": {
        "question_0": "One", "question_1": ["One", "Two"], "question_1_custom": "extra"}}

    def answer_two(rid, first, second):
        ask(rid, ("A", "First?", False), ("B", "Second?", False))
        a.handle(Answer(card()["id"], first))
        assert card()["title"] == "Second? (2 of 2)"
        a.handle(Answer(card()["id"], second))
        return sent[-1]["result"]

    assert answer_two("q4", "One", None) == {"action": "accept", "content": {"question_0": "One"}}
    assert answer_two("q5", None, "Two") == {"action": "accept", "content": {"question_1": "Two"}}
    assert answer_two("q6", None, None) == {"action": "decline"}
    b.out.close()


def test_acp_model_sync_and_slash_model_when_agent_advertises_no_models(tmp_path):
    b = Bridge(str(tmp_path / "chat8"), "acp-nomodels")
    a = Acp(b, ["--acp-cmd", f"{sys.executable} -V", "--model", "gemini-4-neon-medium"], False, str(tmp_path))
    sent = []
    a.send = sent.append

    # session/new returns no availableModels and no model configOption: Deck must still send session/set_model.
    a.session_ready({"sessionId": "s-empty"})
    assert len(sent) == 1
    assert sent[0]["method"] == "session/set_model"
    assert sent[0]["params"] == {"sessionId": "s-empty", "modelId": "gemini-4-neon-medium"}
    a.event({"jsonrpc": "2.0", "id": sent[0]["id"], "result": {}})
    assert a.ready is True

    # Bare /model still reports no selectable models.
    a.slash_model("")
    assert any(e.get("t") == "note" and "did not advertise selectable models" in e.get("text", "") for e in _events(b))

    # Explicit /model <id> sends session/set_model directly even without advertised models.
    a.slash_model("gemini-4-neon-high")
    assert sent[-1]["method"] == "session/set_model"
    assert sent[-1]["params"] == {"sessionId": "s-empty", "modelId": "gemini-4-neon-high"}
    assert a.model == "gemini-4-neon-high"

    # Rejected session/set_model reverts model and shows an error note.
    a.event({"jsonrpc": "2.0", "id": sent[-1]["id"], "error": {"code": -32000, "message": "unknown model"}})
    assert a.model == "gemini-4-neon-medium"
    assert b.prefs["model"] == "gemini-4-neon-medium"
    assert any(e.get("t") == "note" and e.get("err") and "unknown model" in e.get("text", "") for e in _events(b))

    # Model configOption with empty currentValue still populates available_models.
    a._apply_config_options([{
        "id": "model",
        "currentValue": "",
        "options": [{"value": "gemini-4-neon", "name": "Gemini Neon"}],
    }])
    assert a.available_models == [("Gemini Neon", "gemini-4-neon")]
    b.out.close()


def test_acp_startup_model_rejection_reverts_and_notes(tmp_path):
    b = Bridge(str(tmp_path / "chat9"), "acp-badmodel")
    a = Acp(b, ["--acp-cmd", f"{sys.executable} -V", "--model", "not-a-model"], False, str(tmp_path))
    sent = []
    a.send = sent.append
    a.session_ready({"sessionId": "s-bad", "models": {"currentModelId": "real-model"}})
    assert sent[0]["method"] == "session/set_model" and sent[0]["params"]["modelId"] == "not-a-model"
    a.event({"jsonrpc": "2.0", "id": sent[0]["id"], "error": {"code": -32000, "message": "unknown model"}})
    assert a.ready is True
    assert a.model == "real-model"
    assert any(e.get("t") == "note" and e.get("err") and "unknown model" in e.get("text", "") for e in _events(b))
    b.out.close()


def test_acp_persistent_suffix_and_model_before_effort_startup_sync(tmp_path):
    assert Acp.split_model_effort("gpt-6.3-astra-persistent") == ("gpt-6.3-astra", "persistent")

    # Switching from a model without persistent to gpt-6.3-astra must apply model first,
    # then check the refreshed reasoning_effort options and apply persistent.
    b = Bridge(str(tmp_path / "chat10"), "acp-persistent")
    a = Acp(b, ["--acp-cmd", f"{sys.executable} -V", "--model", "gpt-6.3-astra-persistent"], False, str(tmp_path))
    sent = []
    a.send = sent.append
    a.session_ready({
        "sessionId": "s-codex",
        "configOptions": [
            {"id": "model", "category": "model", "currentValue": "gpt-6.2-astra",
             "options": [{"value": "gpt-6.2-astra", "name": "GPT-6.2-Astra"},
                         {"value": "gpt-6.3-astra", "name": "GPT-6.3-Astra"}]},
            {"id": "reasoning_effort", "category": "thought_level", "currentValue": "high",
             "options": [{"value": "low"}, {"value": "medium"}, {"value": "high"}, {"value": "ultra"}]},
        ],
    })
    assert len(sent) == 1
    assert sent[0]["method"] == "session/set_config_option"
    assert sent[0]["params"] == {"sessionId": "s-codex", "configId": "model", "value": "gpt-6.3-astra"}

    a.event({"jsonrpc": "2.0", "id": sent[0]["id"], "result": {
        "configOptions": [
            {"id": "model", "category": "model", "currentValue": "gpt-6.3-astra",
             "options": [{"value": "gpt-6.2-astra"}, {"value": "gpt-6.3-astra"}]},
            {"id": "reasoning_effort", "category": "thought_level", "currentValue": "high",
             "options": [{"value": "low"}, {"value": "medium"}, {"value": "high"}, {"value": "ultra"}, {"value": "persistent"}]},
        ],
    }})
    assert len(sent) == 2
    assert sent[1]["method"] == "session/set_config_option"
    assert sent[1]["params"] == {"sessionId": "s-codex", "configId": "reasoning_effort", "value": "persistent"}

    a.event({"jsonrpc": "2.0", "id": sent[1]["id"], "result": {
        "configOptions": [
            {"id": "model", "category": "model", "currentValue": "gpt-6.3-astra", "options": [{"value": "gpt-6.3-astra"}]},
            {"id": "reasoning_effort", "category": "thought_level", "currentValue": "persistent",
             "options": [{"value": "low"}, {"value": "persistent"}]},
        ],
    }})
    assert a.ready is True and a.model == "gpt-6.3-astra" and a.effort == "persistent"
    b.out.close()

    # Unsupported effort on the chosen model is not sent and falls back to the model's current effort.
    b2 = Bridge(str(tmp_path / "chat11"), "acp-unsup-effort")
    a2 = Acp(b2, ["--acp-cmd", f"{sys.executable} -V", "--model", "gpt-6-luna", "--effort", "persistent"], False, str(tmp_path))
    sent2 = []
    a2.send = sent2.append
    a2.session_ready({
        "sessionId": "s-luna",
        "configOptions": [
            {"id": "model", "category": "model", "currentValue": "gpt-6-luna", "options": [{"value": "gpt-6-luna"}]},
            {"id": "reasoning_effort", "category": "thought_level", "currentValue": "medium",
             "options": [{"value": "low"}, {"value": "medium"}, {"value": "high"}, {"value": "max"}]},
        ],
    })
    assert sent2 == []
    assert a2.ready is True and a2.effort == "medium"
    b2.out.close()
