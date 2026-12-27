import io
import json

import pytest

from deck.agents import agent_catalog, agent_context, agent_launch, agent_programs
from deck.bridge import adapter as adapter_mod
from deck.bridge import codex as codex_mod
from deck.bridge import util
from deck.bridge.bridge import Bridge
from deck.bridge.codex import Codex
from deck.bridge.opencode import OpenCode
from deck.bridge.pi import Pi
from deck.bridge.protocol import Abort, Answer, Menu, Rename, Say
from deck.core import config
from deck.features import buttons


def events(b):
    return [json.loads(line) for line in b.out_path.read_text(encoding="utf-8").splitlines()]


def sent(a):
    return [json.loads(line) for line in a.p.stdin.getvalue().splitlines()]


class Proc:
    def __init__(self):
        self.stdin, self.stdout = io.BytesIO(), io.BytesIO()

    def poll(self):
        return 0

    def wait(self):
        return 0


@pytest.fixture
def bridge(tmp_path):
    b = Bridge(str(tmp_path), "adapter-test")
    yield b
    b.out.close()


@pytest.fixture
def offline(monkeypatch, tmp_path):
    monkeypatch.setattr(util, "resolve", lambda cmd: [cmd])
    monkeypatch.setattr(codex_mod, "live_models", lambda args: None)
    monkeypatch.setattr(codex_mod, "_newer_native_codex", lambda acp_argv: None)
    monkeypatch.setattr(adapter_mod.Adapter, "start", lambda self, argv, **kw: setattr(self, "p", Proc()) or
                        setattr(self, "argv_started", argv) or setattr(self, "env_started", kw.get("env")))


@pytest.fixture
def pi(offline, bridge, tmp_path):
    return Pi(bridge, [], False, str(tmp_path))


def test_pi_prompt_steer_abort_and_rename(pi):
    pi.command(Say("hello"))
    pi.event({"type": "agent_start"})
    pi.command(Say("also this"))
    pi.command(Abort())
    pi.command(Rename("My chat"))
    s = sent(pi)
    assert s[0] == {"type": "prompt", "message": "hello"}
    assert s[1] == {"type": "prompt", "message": "also this", "streamingBehavior": "steer"}
    assert s[2] == {"type": "abort"}
    assert s[3]["type"] == "set_session_name" and s[3]["name"] == "My chat"


def test_pi_stream_state_and_tools(pi):
    b = pi.b
    pi.event({"type": "agent_start"})
    pi.event({"type": "message_start", "message": {"role": "assistant"}})
    pi.event({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "Hi", "contentIndex": 0}})
    pi.event({"type": "message_end", "message": {"role": "assistant", "content": [
        {"type": "text", "text": "Hi there"}, {"type": "toolCall", "id": "t1", "name": "read", "arguments": {"path": "x"}}]}})
    pi.event({"type": "tool_execution_end", "toolCallId": "t1", "result": {"content": [{"type": "text", "text": "data"}]}})
    pi.event({"type": "agent_settled"})
    pi.event({"type": "response", "command": "get_state", "success": True, "data": {
        "model": {"provider": "anthropic", "id": "claude-x", "name": "Claude X"}, "thinkingLevel": "high",
        "sessionName": "Named", "sessionFile": "/s/a.jsonl"}})
    ev = events(b)
    assert [e["s"] for e in ev if e["t"] == "state"] == ["working", "your_turn"]
    assert any(e["t"] == "delta" and e["d"] == "Hi" for e in ev)
    msg = [e for e in ev if e["t"] == "msg"][-1]
    assert msg["blocks"][0] == {"kind": "text", "text": "Hi there"} and msg["blocks"][1]["name"] == "read"
    assert next(e for e in ev if e["t"] == "tool_end")["out"] == "data"
    assert ev[-2]["parts"] == ["Claude X", "high"] if ev[-2]["t"] == "status" else any(
        e.get("parts") == ["Claude X", "high"] for e in ev)
    assert b.status["name"] == "Named" and b.status["resume"] == "/s/a.jsonl"
    assert sent(pi)[-1] == {"type": "get_state"}


def test_pi_aborted_and_error_turns_say_so(pi):
    pi.event({"type": "message_end", "message": {"role": "assistant", "content": [], "stopReason": "aborted"}})
    pi.event({"type": "message_end", "message": {"role": "assistant", "content": [], "stopReason": "error",
                                                 "errorMessage": "overloaded"}})
    notes = [(e["text"], e["err"]) for e in events(pi.b) if e["t"] == "note"]
    assert notes == [("Stopped", False), ("overloaded", True)]


def test_pi_extension_questions_round_trip(pi):
    pi.event({"type": "extension_ui_request", "id": "q1", "method": "select", "title": "Pick", "options": ["a", "b"]})
    pi.event({"type": "extension_ui_request", "id": "q2", "method": "confirm", "title": "Sure?"})
    ev = events(pi.b)
    assert [e["options"] for e in ev if e["t"] == "ask"] == [["a", "b"], ["Yes", "No"]]
    pi.handle(Answer("q1", "b"))
    pi.handle(Answer("q2", "Yes"))
    pi.event({"type": "extension_ui_request", "id": "q3", "method": "input", "title": "Name?"})
    pi.handle(Say("Ada"))
    s = sent(pi)
    assert s[0] == {"type": "extension_ui_response", "id": "q1", "value": "b"}
    assert s[1] == {"type": "extension_ui_response", "id": "q2", "confirmed": True}
    assert s[2] == {"type": "extension_ui_response", "id": "q3", "value": "Ada"}


def test_pi_model_and_thinking_picks_are_kept(pi):
    def reply(data):
        rid = sent(pi)[-1]["id"]
        pi.event({"type": "response", "id": rid, "success": True, "data": data})
    pi.slash_model("sonnet")
    reply({"models": [{"provider": "anthropic", "id": "sonnet", "name": "Sonnet"},
                      {"provider": "openai", "id": "gpt", "name": "GPT"}]})
    assert sent(pi)[-1]["type"] == "set_model" and sent(pi)[-1]["modelId"] == "sonnet"
    reply({})
    pi.slash_thinking("low")
    reply({})
    assert pi.b.prefs == {"model": {"provider": "anthropic", "id": "sonnet"}, "effort": "low"}
    pi.slash_model("nothing-like-it")
    reply({"models": [{"provider": "anthropic", "id": "sonnet"}]})
    assert events(pi.b)[-1] == {**events(pi.b)[-1], "t": "note", "err": True}


def test_pi_conversations_list_named_and_first_message(pi, tmp_path, monkeypatch):
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "agent"))
    import re
    d = tmp_path / "agent" / "sessions" / ("--" + re.sub(r"[/\\:]", "-", re.sub(r"^[/\\]", "", pi.cwd)) + "--")
    d.mkdir(parents=True)
    (d / "a.jsonl").write_text(json.dumps({"type": "session_info", "name": "Named one"}) + "\n", encoding="utf-8")
    user = {"type": "message", "message": {"role": "user", "content": "first words"}}
    (d / "b.jsonl").write_text(json.dumps(user, separators=(",", ":")) + "\n", encoding="utf-8")
    labels = sorted(label.split("  ", 1)[1] for label, _ in pi.conversations())
    assert labels == ["Named one", "first words"]


@pytest.fixture
def codex(offline, bridge, tmp_path):
    return Codex(bridge, [], False, str(tmp_path))


def respond(c, result):
    rid = [x for x in sent(c) if "method" in x and "id" in x][-1]["id"]
    c.event({"jsonrpc": "2.0", "id": rid, "result": result})


def test_codex_start_queues_until_session_then_turns_and_cancels(codex):
    codex.run("first message")
    respond(codex, {"agentCapabilities": {"loadSession": True, "quota": {}, "sessionCapabilities": {"systemPrompt": {}, "title": {}}}})
    assert sent(codex)[-1]["method"] == "session/new"
    respond(codex, {"sessionId": "th1", "models": {"currentModelId": "gpt-x", "availableModels": [{"modelId": "gpt-x", "name": "X"}]}})
    methods = [m.get("method") for m in sent(codex)]
    assert "quota/status" in methods
    prompt_req = next(m for m in sent(codex) if m.get("method") == "session/prompt")
    assert prompt_req["params"]["prompt"] == [{"type": "text", "text": "first message"}]
    codex.command(Abort())
    assert sent(codex)[-1] == {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "th1"}}
    assert codex.b.status["resume"] == "th1"


def test_codex_yolo_policy_and_system_prompt(offline, bridge, tmp_path):
    note = tmp_path / "ctx.md"
    note.write_text("Deck note", encoding="utf-8")
    c = Codex(bridge, ["--deck-context", str(note), Codex.YOLO], False, str(tmp_path))
    assert c.yolo and c.mode == "agent-full-access" and c.args == []
    c.capabilities = {"sessionCapabilities": {"systemPrompt": {}}}
    c._open_session(False)
    req = sent(c)[-1]
    assert req["method"] == "session/new"
    assert req["params"]["systemPrompt"] == {"mode": "append", "content": [{"type": "text", "text": "Deck note"}]}
    assert c._wrap_prompt("hello") == "hello"


def test_codex_slash_mode_persists_and_sends_set_mode(codex):
    codex.session_id, codex.ready = "th1", True
    codex.slash_mode("read-only")
    assert sent(codex)[-1] == {"jsonrpc": "2.0", "id": sent(codex)[-1]["id"], "method": "session/set_mode",
                               "params": {"sessionId": "th1", "modeId": "read-only"}}
    respond(codex, {})
    assert codex.mode == "read-only" and not codex.yolo and codex.current_mode == "read-only"
    assert codex.b.prefs == {"mode": "read-only", "yolo": False}

    codex.slash_mode("auto")
    assert sent(codex)[-1]["params"] == {"sessionId": "th1", "modeId": "agent"}
    respond(codex, {})
    assert codex.mode == "agent" and not codex.yolo

    codex.slash_mode("yolo")
    assert sent(codex)[-1]["params"] == {"sessionId": "th1", "modeId": "agent-full-access"}
    respond(codex, {})
    assert codex.mode == "agent-full-access" and codex.yolo
    assert [e for e in events(codex.b) if e.get("t") == "status"][-1]["mode"] == "yolo"

    # Rejecting a downgrade keeps Deck displaying full access (yolo), not read-only.
    codex.slash_mode("read-only")
    rid = sent(codex)[-1]["id"]
    codex.event({"jsonrpc": "2.0", "id": rid, "error": {"message": "policy forbids change"}})
    assert codex.yolo and codex.mode == "agent-full-access" and codex.current_mode == "agent-full-access"
    assert codex.b.prefs == {"mode": "agent-full-access", "yolo": True}
    assert [e for e in events(codex.b) if e.get("t") == "status"][-1]["mode"] == "yolo"
    assert any(e.get("t") == "note" and e.get("err") and "policy forbids change" in e.get("text", "")
               for e in events(codex.b))


def test_codex_startup_mode_rejection_shows_actual_full_access_and_holds_queue(offline, tmp_path):
    b = Bridge(str(tmp_path), "cx-mode-fail")
    b.pref(mode="read-only", yolo=False)
    c = Codex(b, [], False, str(tmp_path))
    c.run("inspect files")
    respond(c, {"agentCapabilities": {"loadSession": True}})
    assert sent(c)[-1]["method"] == "session/new"
    respond(c, {
        "sessionId": "th-full",
        "modes": {
            "currentModeId": "agent-full-access",
            "availableModes": [{"id": "read-only", "name": "Read-only"}, {"id": "agent-full-access", "name": "Full"}],
        },
    })
    assert sent(c)[-1]["method"] == "session/set_mode"
    assert sent(c)[-1]["params"] == {"sessionId": "th-full", "modeId": "read-only"}
    c.event({"jsonrpc": "2.0", "id": sent(c)[-1]["id"], "error": {"message": "mode locked"}})

    assert c.current_mode == "agent-full-access" and c.mode == "agent-full-access" and c.yolo is True
    assert [e for e in events(b) if e.get("t") == "status"][-1]["mode"] == "yolo"
    assert not any(m.get("method") == "session/prompt" for m in sent(c))
    assert any(e.get("t") == "note" and e.get("err") and "mode locked" in e.get("text", "")
               and "1 queued message" in e.get("text", "") for e in events(b))
    b.out.close()


def test_codex_restores_legacy_auto_pref_and_custom_bin_env(offline, tmp_path):
    b = Bridge(str(tmp_path), "cx-compat")
    b.pref(mode="auto", yolo=False)
    b.custom_bin = "rv-codex"
    c = Codex(b, [], False, str(tmp_path))
    assert c.mode == "agent" and c.yolo is False
    assert c.env_started is not None
    assert c.env_started["CODEX_PATH"] == "rv-codex"
    assert c.env_started["INITIAL_AGENT_MODE"] == "agent"

    c.session_ready({
        "sessionId": "th-auto",
        "modes": {"currentModeId": "workspace-write", "availableModes": [{"id": "agent"}, {"id": "workspace-write"}]},
    })
    assert sent(c)[-1]["method"] == "session/set_mode"
    assert sent(c)[-1]["params"] == {"sessionId": "th-auto", "modeId": "agent"}
    b.out.close()


def test_codex_unreopenable_session_asks_before_starting_new(offline, bridge, tmp_path):
    bridge.save(resume="gone")
    b = Bridge(str(tmp_path), "adapter-test")
    c = Codex(b, [], True, str(tmp_path))
    c.run("continue")
    respond(c, {"agentCapabilities": {"loadSession": True}})
    assert sent(c)[-1]["method"] == "session/load" and sent(c)[-1]["params"]["sessionId"] == "gone"
    c.event({"jsonrpc": "2.0", "id": sent(c)[-1]["id"], "error": {"message": "no rollout"}})
    assert [m["method"] for m in sent(c) if m.get("method") != "initialize"] == ["session/load"]
    assert not any(m.get("method") == "session/prompt" for m in sent(c))
    ask = [e for e in events(b) if e.get("t") == "ask"][-1]
    assert ask["options"] == ["Retry resume", "Start new conversation"]

    c.handle(Answer(ask["id"], "Start new conversation"))
    assert sent(c)[-1]["method"] == "session/new"
    n = len(sent(c))
    c.event({"jsonrpc": "2.0", "id": sent(c)[-1]["id"], "error": {"message": "no luck"}})
    assert len(sent(c)) == n and any("no luck" in (e.get("text") or "") for e in events(b))
    assert b.status["state"] == "failed"
    b.out.close()


def test_codex_model_and_reasoning_effort_config_options(codex):
    codex.session_id, codex.ready = "th", True
    codex.available_models = [("Big", "gpt-big"), ("Mini", "gpt-mini")]
    codex.config_options = {
        "model": {"id": "model", "category": "model", "currentValue": "gpt-big",
                  "options": [{"value": "gpt-big", "name": "Big"}, {"value": "gpt-mini", "name": "Mini"}]},
        "reasoning_effort": {"id": "reasoning_effort", "category": "thought_level", "currentValue": "high",
                             "options": [{"value": "low", "name": "Low"}, {"value": "high", "name": "High"}]},
    }
    codex._apply_config_options(list(codex.config_options.values()))
    codex.slash_model("mini")
    assert sent(codex)[-1]["params"] == {"sessionId": "th", "configId": "model", "value": "gpt-mini"}
    codex.slash_effort("low")
    assert sent(codex)[-1]["params"] == {"sessionId": "th", "configId": "reasoning_effort", "value": "low"}
    assert codex.b.prefs == {"model": "gpt-mini", "effort": "low"}


def test_live_codex_catalog_uses_current_account_and_skips_hidden(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "auth.json").write_text(json.dumps({"auth_mode": "chatgpt", "tokens": {
        "access_token": "test-token", "account_id": "test-account"}}))
    monkeypatch.setattr(codex_mod, "chat_codex_argv", lambda: ["codex"])
    monkeypatch.setattr(codex_mod.subprocess, "run", lambda *a, **k: type("Result", (), {"stdout": "codex-cli 1.2.3"})())
    requests = []
    class Opener:
        def open(self, request, timeout):
            requests.append(request)
            return io.BytesIO(json.dumps({"models": [
                {"slug": "new", "display_name": "New", "visibility": "list",
                 "supported_reasoning_levels": [{"effort": "high"}]},
                {"slug": "hidden", "visibility": "hide"}]}).encode())
    monkeypatch.setattr(codex_mod.urllib.request, "build_opener", lambda *_: Opener())
    result = codex_mod.live_models([])
    assert result["data"][0]["model"] == "new" and len(result["data"]) == 1
    assert result["data"][0]["supportedReasoningEfforts"] == [{"reasoningEffort": "high"}]
    assert requests[0].full_url.endswith("client_version=1.2.3")
    assert requests[0].get_header("Chatgpt-account-id") == "test-account"
    (tmp_path / "config.toml").write_text('model_provider = "custom"\n')
    assert codex_mod.live_models([]) is None and len(requests) == 1


def test_codex_chats_run_newer_native_codex_not_the_copy_bundled_with_codex_acp(monkeypatch, tmp_path):
    pkg = tmp_path / "lib" / "node_modules" / "@agentclientprotocol" / "codex-acp"
    (pkg / "dist").mkdir(parents=True)
    (pkg / "dist" / "index.js").write_text("", encoding="utf-8")
    (pkg / "package.json").write_text('{"name": "@agentclientprotocol/codex-acp"}', encoding="utf-8")
    bundled = pkg / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
    bundled.parent.mkdir(parents=True)
    bundled.write_text("", encoding="utf-8")
    (bundled.parent.parent / "package.json").write_text('{"name": "@openai/codex", "version": "0.178.0"}', encoding="utf-8")
    native = tmp_path / "bin" / "codex"
    native.parent.mkdir()
    native.write_text("", encoding="utf-8")
    entry = str(pkg / "dist" / "index.js")
    versions = {str(native): "codex-cli 0.180.0\n"}
    monkeypatch.setattr(codex_mod.util, "resolve", lambda cmd: ["node", entry])
    monkeypatch.setattr(codex_mod.util, "run_text", lambda argv, **kw: versions[argv[0]])
    monkeypatch.setattr(agent_programs, "find_binary", lambda cmd: str(native) if cmd == "codex" else "")
    monkeypatch.setattr(codex_mod.Path, "home", classmethod(lambda cls: tmp_path / "nohome"))
    monkeypatch.delenv("CODEX_PATH", raising=False)
    envs = []
    monkeypatch.setattr(codex_mod.Codex, "start", lambda self, argv, *, env=None: envs.append(env))

    def run(sid):
        b = Bridge(str(tmp_path), sid)
        codex_mod.Codex(b, [], False, str(tmp_path))
        b.out.close()
        return envs[-1]

    # No overrides, custom bin or mode: env used to be None, so codex-acp ran its own 0.178.0.
    assert run("cx-newer")["CODEX_PATH"] == str(native)
    assert codex_mod.chat_codex_argv() == [str(native)]
    # A declared minimumCodexVersion higher than native blocks overriding CODEX_PATH.
    (pkg / "package.json").write_text('{"name": "@agentclientprotocol/codex-acp", "minimumCodexVersion": "0.181.0"}',
                                      encoding="utf-8")
    assert run("cx-below-min") is None
    (pkg / "package.json").write_text('{"name": "@agentclientprotocol/codex-acp", "minimumCodexVersion": "0.166.0"}',
                                      encoding="utf-8")
    assert run("cx-above-min")["CODEX_PATH"] == str(native)
    versions[str(native)] = "codex-cli 0.178.0\n"
    assert run("cx-same") is None
    assert codex_mod.chat_codex_argv()[-1] == str(bundled)
    versions[str(native)] = "codex-cli 0.180.0\n"
    monkeypatch.setenv("CODEX_PATH", "/custom/codex")
    assert run("cx-explicit") is None
    assert codex_mod.chat_codex_argv() == ["/custom/codex"]


@pytest.fixture
def opencode(offline, bridge, tmp_path):
    o = OpenCode(bridge, [], False, str(tmp_path))
    o.session_id = "ses1"
    o.ready = True
    return o


def test_opencode_acp_prompt_and_abort(opencode):
    opencode.command(Say("hi"))
    opencode.command(Abort())
    s = sent(opencode)
    assert s[0]["method"] == "session/prompt"
    assert s[0]["params"] == {"sessionId": "ses1", "prompt": [{"type": "text", "text": "hi"}]}
    assert s[1] == {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "ses1"}}


def test_opencode_acp_permissions_ask_or_auto_allow(opencode):
    opencode.event({"jsonrpc": "2.0", "id": "p1", "method": "session/request_permission",
                    "params": {"toolCall": {"title": "Run ls"}, "options": [
                        {"optionId": "allow_once", "kind": "allow_once", "name": "Allow"},
                        {"optionId": "reject", "kind": "reject_once", "name": "Deny"},
                    ]}})
    ask = next(e for e in events(opencode.b) if e["t"] == "ask")
    opencode.handle(Answer(ask["id"], "Allow"))
    assert sent(opencode)[-1] == {"jsonrpc": "2.0", "id": "p1", "result": {"outcome": {"outcome": "selected", "optionId": "allow_once"}}}
    opencode.yolo = True
    opencode.event({"jsonrpc": "2.0", "id": "p2", "method": "session/request_permission",
                    "params": {"toolCall": {"title": "Run ls"}, "options": [{"optionId": "allow_once", "kind": "allow_once", "name": "Allow"}]}})
    assert sent(opencode)[-1] == {"jsonrpc": "2.0", "id": "p2", "result": {"outcome": {"outcome": "selected", "optionId": "allow_once"}}}


def test_opencode_non_yolo_injects_ask_permissions_and_supports_mode_and_plan(offline, bridge, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", json.dumps({"instructions": ["ctx.md"], "permission": {"read": {"*.env": "deny"}}}))
    o = OpenCode(bridge, [], False, str(tmp_path))
    assert o.argv_started[:3] == ["opencode", "acp", "--cwd"]
    assert o.mode == "ask" and not o.yolo
    cfg = json.loads(o.env_started["OPENCODE_CONFIG_CONTENT"])
    assert cfg["instructions"] == ["ctx.md"]
    assert cfg["permission"] == {"read": {"*.env": "deny"}, "bash": "ask", "edit": "ask"}

    killed = []
    o.kill = lambda: killed.append(True)
    o.session_id, o.ready = "ses1", True

    o.slash_plan("outline the refactor")
    assert o.mode == "plan" and not o.yolo and killed
    assert o.b.prefs == {"mode": "plan", "yolo": False}
    assert o.queue[-1] == "outline the refactor"

    o.restarting = False
    o.session_id, o.ready = "ses1", True
    o.slash_mode("accept-edits")
    assert o.mode == "accept-edits" and not o.yolo
    cfg2 = json.loads(o._serve_env()["OPENCODE_CONFIG_CONTENT"])
    assert cfg2["permission"]["bash"] == "ask" and cfg2["permission"]["edit"] == "allow"

    o.restarting = False
    o.slash_mode("yolo")
    assert o.mode == "yolo" and o.yolo and o._serve_env() is None


def test_opencode_acp_streams_chunks_and_tools(opencode):
    o = opencode
    o.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Hel"}}}})
    o.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "lo"}}}})
    o.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "tool_call", "toolCallId": "c1", "name": "bash", "rawInput": {"command": "ls"}}}})
    o.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed", "rawOutput": {"output": "a b"}}}})
    ev = events(o.b)
    assert any(e["t"] == "delta" and e["d"] == "Hel" for e in ev)
    assert any(e["t"] == "msg" and e["blocks"] == [{"kind": "text", "text": "Hello"}] for e in ev)
    assert next(e for e in ev if e["t"] == "tool_end")["out"] == "a b"


def test_opencode_sampling_refusal_skips_the_model_and_resends_once(opencode, tmp_path, monkeypatch):
    settings, skip = tmp_path / "settings.json", tmp_path / "skip.json"
    settings.write_text(json.dumps({"sampling": {"build": {"temperature": 0.3}}}))
    monkeypatch.setenv("DECK_SAMPLING", str(settings))
    monkeypatch.setenv("DECK_SAMPLING_SKIP", str(skip))
    o = opencode
    o.model = "p/m"
    o.command(Say("hello"))
    req_id = sent(o)[-1]["id"]
    err = {"code": -32000, "message": "temperature is not supported"}
    o.event({"jsonrpc": "2.0", "id": req_id, "error": err})
    req_id2 = sent(o)[-1]["id"]
    assert req_id2 != req_id
    o.event({"jsonrpc": "2.0", "id": req_id2, "error": err})
    assert json.loads(skip.read_text()) == ["p/m"]
    prompts = [m for m in sent(o) if m.get("method") == "session/prompt"]
    assert len(prompts) == 2
    assert not [e for e in events(o.b) if e["t"] == "note" and e["err"]]


def test_opencode_model_and_effort_picks(opencode):
    o = opencode
    o.available_models = [("P/m", "p/m"), ("P/n", "p/n")]
    o.config_options = {
        "model": {"id": "model", "currentValue": "p/n", "options": [{"value": "p/m", "name": "P/m"}, {"value": "p/n", "name": "P/n"}]},
        "thought_level": {"id": "thought_level", "currentValue": "low", "options": [{"value": "low"}, {"value": "high"}]},
    }
    o.slash_model("p/m")
    o.slash_effort("high")
    assert o.b.prefs == {"model": "p/m", "effort": "high"}
    o.slash_model("p/n")
    assert o.model == "p/n" and o.b.prefs["model"] == "p/n"

    o.slash_compact("focus on tests")
    assert sent(o)[-1]["method"] == "session/prompt"
    assert sent(o)[-1]["params"]["prompt"] == [{"type": "text", "text": "/compact focus on tests"}]


def test_pi_consumes_mcp_config_flag_into_env(offline, bridge, tmp_path):
    p = Pi(bridge, ["--mcp-config", "/tmp/deck-mcp.json", "-e", "/tmp/pi-mcp.ts"], False, str(tmp_path))
    assert "--mcp-config" not in p.argv_started
    assert p.env_started["DECK_MCP_CONFIG"] == "/tmp/deck-mcp.json"


ADAPTERS = {"pi": Pi, "codex": Codex, "opencode": OpenCode}


@pytest.fixture(params=list(ADAPTERS))
def any_adapter(request, offline, bridge, tmp_path):
    a = ADAPTERS[request.param](bridge, [], False, str(tmp_path))
    a.got = []
    a.command = a.got.append
    return a


def test_messages_get_the_stamp_and_lone_slash_is_dropped(any_adapter):
    a = any_adapter
    a.handle(Say("hello", "PC browser"))
    a.handle(Say("/"))
    assert len(a.got) == 1 and a.got[0].text.endswith("· PC browser] hello")
    assert "A lone / isn't a command" in [e for e in events(a.b) if e["t"] == "note"][-1]["text"]


@pytest.mark.parametrize("cls", [Pi, OpenCode])
def test_resume_pick_switches_conversation(offline, bridge, tmp_path, cls):
    a = cls(bridge, [], False, str(tmp_path))
    a.conversations = lambda: [("Oct 30  same", "id1"), ("Oct 30  same", "id2")]
    killed = []
    a.kill = lambda: killed.append(1)
    a.handle(Say("/resume"))
    ask = [e for e in events(a.b) if e["t"] == "ask"][-1]
    assert len(set(ask["options"])) == 2
    a.handle(Answer(ask["id"], ask["options"][1]))
    assert a.b.switch_to == "id2" and killed


def test_menu_request_with_no_command_answers_empty(any_adapter):
    any_adapter.handle(Menu("/nosuch", "r1"))
    assert events(any_adapter.b)[-1] == {**events(any_adapter.b)[-1], "t": "menu", "rid": "r1", "options": []}


@pytest.fixture
def launch(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "CHAT_DIR", tmp_path / "chat")
    monkeypatch.setattr(agent_context, "deck_context", lambda *_: "Deck context")


@pytest.mark.parametrize("kind", agent_catalog.AGENTS)
def test_every_agent_starts_as_a_chat_with_context_and_yolo(launch, tmp_path, kind):
    key = buttons.clean_button({"label": kind, "type": kind, "text": "Hello"})
    key.update(chat=True, session=f"{kind}-1", yolo=True)
    argv = agent_launch.build_argv(key)
    args = argv[argv.index("--") + 1:]
    assert argv[argv.index(str(agent_launch.CHAT_BRIDGE)) + 1] == kind and "Hello" in argv
    for flag in agent_catalog.SPECS[kind].yolo:
        assert flag in args
    expect = {"claude": "--deck-context", "pi": "--append-system-prompt", "codex": "--deck-context",
              "agy": "--deck-context"}.get(kind)
    if expect:
        assert expect in args
    session = key["session"]
    if kind == "opencode":
        cfg = next(a for a in argv if a.startswith("OPENCODE_CONFIG_CONTENT="))
        conf = json.loads(cfg.split("=", 1)[1])
        assert "\\" not in cfg and conf["instructions"][0].endswith(f"{session}-opencode-context.md")
    if kind in ("claude", "pi", "codex", "opencode"):
        name = f"{session}-opencode-context.md" if kind == "opencode" else f"{session}-context.md"
        assert (tmp_path / name).read_text(encoding="utf-8").startswith("Deck context")


@pytest.mark.parametrize("kind", [k for k in agent_catalog.AGENTS if agent_catalog.SPECS[k].efforts])
def test_effort_setting_reaches_the_agent(launch, kind, monkeypatch):
    monkeypatch.setattr(agent_launch, "effort_args", lambda k, *_: agent_catalog.SPECS[k].effort_args("high") if k == kind else [])
    key = buttons.clean_button({"label": kind, "type": kind, "text": "x"})
    key.update(chat=True, session="e")
    assert agent_catalog.SPECS[kind].effort_args("high")[-1] in agent_launch.build_argv(key)


@pytest.mark.parametrize("cls,default,expected", [
    (Codex, "gpt-test", "gpt-test"),
    (OpenCode, "openrouter/vendor/model", "openrouter/vendor/model"),
])
def test_protocol_model_default_is_not_a_server_flag(offline, bridge, tmp_path, cls, default, expected):
    a = cls(bridge, ["--model", default], False, str(tmp_path))
    assert a.model == expected
    assert "--model" not in a.args
    bridge.prefs["model"] = "session-model" if cls is Codex else {"providerID": "p", "modelID": "session"}
    a = cls(bridge, ["--model", default], True, str(tmp_path))
    assert a.model == ("session-model" if cls is Codex else "p/session")


def test_typed_answer_to_an_agents_question_shows_on_its_card(bridge):
    a = adapter_mod.Adapter(bridge, [], False, ".")
    got = []
    a.questions("k", [{"question": "Name?", "options": ["A"], "other": True}, {"question": "Sure?", "options": ["Yes"]}],
                got.append)
    a.handle(Say("Ada"))
    a.handle(Answer("k#1", "Yes"))
    bridge.out.flush()
    assert [(e["id"], e.get("choice")) for e in events(bridge) if e["t"] == "answered"] == [("k#0", "Ada"), ("k#1", "Yes")]
    assert got == [[["Ada"], ["Yes"]]]
