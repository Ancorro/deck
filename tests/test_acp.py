"""Tests for the generic ACP (Agent Client Protocol) stdio adapter (deck/bridge/acp.py)."""
import json
import sys
from pathlib import Path

from deck import agents, settings
from deck.bridge.acp import Acp
from deck.bridge.bridge import Bridge
from deck.bridge.protocol import Abort, Answer, Say


def _events(b: Bridge) -> list[dict]:
    return [json.loads(line) for line in b.out_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_acp_full_protocol_turn_tools_plan_permission_fs(tmp_path):
    """Drive Acp with a fake JSON-RPC stdio server and verify handshake, streaming, plan, fs, and permissions."""
    b = Bridge(str(tmp_path / "chat"), "acp-test")
    (tmp_path / "sample.txt").write_text("hello world\n", encoding="utf-8")

    a = Acp(b, ["--acp-cmd", f"{sys.executable} -V", "--yolo"], False, str(tmp_path))
    sent = []
    a.send = lambda obj: sent.append(obj)

    # Simulate initialize -> session/new -> ready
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
    assert a.ready.is_set()

    # User sends prompt
    a.command(Say("Inspect sample.txt"))
    prompt_req = sent[-1]
    assert prompt_req["method"] == "session/prompt"
    assert prompt_req["params"]["sessionId"] == "acp-sess-42"

    # Server requests fs/read_text_file inside workspace and outside workspace
    a.event({"jsonrpc": "2.0", "id": "fs1", "method": "fs/read_text_file", "params": {"path": "sample.txt"}})
    assert sent[-1] == {"jsonrpc": "2.0", "id": "fs1", "result": {"content": "hello world\n"}}

    a.event({"jsonrpc": "2.0", "id": "fs2", "method": "fs/read_text_file", "params": {"path": "../escape.txt"}})
    assert "error" in sent[-1]

    # Server requests permission in YOLO mode -> auto-selected
    a.event({
        "jsonrpc": "2.0", "id": "p1", "method": "session/request_permission",
        "params": {"toolCall": {"title": "Run tests"}, "options": [{"optionId": "allow_once", "kind": "allow_once", "name": "Allow"}]},
    })
    assert sent[-1]["result"]["outcome"] == {"outcome": "selected", "optionId": "allow_once"}

    # Streaming thought, plan checklist, tool call, message chunk, and prompt completion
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

    # Abort emits session/cancel notification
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

    # Binary discovery stays hidden until acp_command is configured
    monkeypatch.setattr(settings, "load_settings", lambda: {})
    monkeypatch.delenv("DECK_ACP_CMD", raising=False)
    assert agents.find_binary("acp") == ""

    monkeypatch.setattr(settings, "load_settings", lambda: {"acp_command": f'"{Path(sys.executable).as_posix()}" -c "pass"'})
    assert Path(agents.find_binary("acp")).resolve() == Path(sys.executable).resolve()


def test_acp_slash_mode_clears_yolo_and_allow_all(tmp_path):
    b = Bridge(str(tmp_path / "chat3"), "acp-mode")
    a = Acp(b, ["--acp-cmd", f"{sys.executable} -V", "--yolo"], False, str(tmp_path))
    sent = []
    a.send = lambda obj: sent.append(obj)
    a.session_id = "acp-sess-99"
    a.available_modes = [{"id": "ask", "name": "Ask"}, {"id": "plan", "name": "Plan"}]
    a.allow_all = True
    assert a.yolo is True

    # Switching to a stricter mode must disable yolo and allow_all so subsequent requests prompt.
    a.slash_mode("plan")
    assert a.yolo is False and a.allow_all is False and a.mode == "plan"
    assert b.prefs["mode"] == "plan" and b.prefs["yolo"] is False
    assert sent[-1]["method"] == "session/set_mode"
    assert sent[-1]["params"] == {"sessionId": "acp-sess-99", "modeId": "plan"}

    a.event({
        "jsonrpc": "2.0", "id": "p3", "method": "session/request_permission",
        "params": {"toolCall": {"title": "Run shell"}, "options": [{"optionId": "allow_once", "kind": "allow_once", "name": "Allow"}]},
    })
    assert a.asking() is True

    # Switching back to YOLO re-enables auto-approval.
    a.slash_mode("yolo")
    assert a.yolo is True and a.mode == "yolo" and b.prefs["yolo"] is True
    b.out.close()
