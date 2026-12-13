"""Tests for /btw ephemeral side questions across the bridge, server WebSocket, and all agent adapters."""
import io
import json
import threading
import time

import pytest

from deck import config, sessions
from deck.api import terminal as terminal_api
from deck.bridge import adapter as adapter_mod
from deck.bridge import agy as agy_mod
from deck.bridge import claude as claude_mod
from deck.bridge import codex as codex_mod
from deck.bridge import opencode as opencode_mod
from deck.bridge import util
from deck.bridge.acp import Acp
from deck.bridge.agy import Agy
from deck.bridge.bridge import Bridge
from deck.bridge.claude import Claude
from deck.bridge.codex import Codex
from deck.bridge.opencode import OpenCode
from deck.bridge.pi import Pi
from deck.bridge.protocol import BtwDismiss, Say


def events(b):
    return [json.loads(line) for line in b.out_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def sent(a):
    return [json.loads(line) for line in a.p.stdin.getvalue().splitlines() if line.strip()]


class _CaptureStdin(io.BytesIO):
    def __init__(self):
        super().__init__()
        self.written = b""

    def close(self):
        if not self.closed:
            self.written = self.getvalue()
        super().close()


class FakeProc:
    def __init__(self, stdout_lines=None, stderr_text="", returncode=0):
        self.stdin = _CaptureStdin()
        data = "".join(
            (json.dumps(x) + "\n") if isinstance(x, dict) else (str(x) + "\n")
            for x in (stdout_lines or [])
        ).encode("utf-8")
        self.stdout = io.BytesIO(data)
        self.stderr = io.BytesIO(stderr_text.encode("utf-8"))
        self.returncode = returncode
        self.killed = False

    def poll(self):
        return self.returncode

    def wait(self):
        return self.returncode

    def terminate(self):
        self.killed = True

    def kill(self):
        self.killed = True


@pytest.fixture
def bridge(tmp_path):
    b = Bridge(str(tmp_path), "btw-test")
    yield b
    b.out.close()


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setattr(util, "resolve", lambda cmd: [cmd])
    monkeypatch.setattr(codex_mod, "live_models", lambda args: None)
    monkeypatch.setattr(
        adapter_mod.Adapter,
        "start",
        lambda self, argv: setattr(self, "p", FakeProc()) or setattr(self, "argv_started", argv),
    )
    monkeypatch.setattr(opencode_mod.subprocess, "Popen", lambda argv, **k: FakeProc())


def wait_for(pred, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def test_adapter_btw_runs_while_busy_without_user_record_or_chat_text_pollution(bridge, tmp_path, monkeypatch):
    seen = []

    class Dummy(adapter_mod.Adapter):
        def command(self, c):
            seen.append(("cmd", c))

        def run_btw(self, btw_id, question):
            seen.append(("btw", btw_id, question))
            side = adapter_mod.Side(btw_id)
            side.add(self.b, "Quick ")
            side.add(self.b, "answer")
            side.finish(self.b)

    a = Dummy(bridge, [], False, str(tmp_path))
    a.working(True)
    bridge.user("Main prompt")
    bridge.msg("m1", [{"kind": "text", "text": "Main reply"}])

    a.handle(Say("/btw what config file?"))
    assert wait_for(lambda: any(e.get("t") == "btw" and e.get("status") == "done" for e in events(bridge)))
    # Main turn stayed busy, no user bubble or queued item was created for /btw
    assert a.busy is True
    evs = events(bridge)
    assert [e["text"] for e in evs if e["t"] == "user"] == ["Main prompt"]
    assert not any(e["t"] == "queued" for e in evs)
    assert any(e["t"] == "btw" and e.get("q") == "what config file?" and e["status"] == "working" for e in evs)
    assert [e["d"] for e in evs if e["t"] == "btw_delta"] == ["Quick ", "answer"]
    done_ev = [e for e in evs if e["t"] == "btw" and e["status"] == "done"][-1]
    assert done_ev["text"] == "Quick answer"

    # btw_dismiss emits dismiss event
    a.handle(BtwDismiss(done_ev["id"]))
    assert any(e["t"] == "btw_dismiss" and e["id"] == done_ev["id"] for e in events(bridge))

    # chat_text() completely excludes /btw events
    monkeypatch.setattr(config, "CHAT_DIR", tmp_path)
    txt = sessions.chat_text("btw-test")
    assert "Main prompt" in txt and "Main reply" in txt
    assert "what config file?" not in txt and "Quick answer" not in txt


def test_claude_btw_forks_session_streams_and_strips_session_vars(bridge, tmp_path, monkeypatch):
    monkeypatch.setattr(util, "resolve", lambda cmd: [cmd])
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "parent-leak")
    c = Claude(bridge, [], False, str(tmp_path))
    c.model = "claude-opus-4-6"
    c.projects().mkdir(parents=True, exist_ok=True)
    (c.projects() / "sess-123.jsonl").write_text("{}\n", encoding="utf-8")
    bridge.save(resume="sess-123")

    captured = {}
    fake = FakeProc(
        stdout_lines=[
            {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hello "}}},
            {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "world"}}},
            {"type": "result", "result": "Hello world", "is_error": False},
        ]
    )

    def fake_popen(argv, **kw):
        captured["argv"] = argv
        captured["env"] = kw.get("env") or {}
        return fake

    monkeypatch.setattr(claude_mod.subprocess, "Popen", fake_popen)
    c.run_btw("btw-1", "Where is config?")

    argv = captured["argv"]
    assert argv[:2] == ["claude", "-p"]
    assert "--no-session-persistence" in argv
    assert "--tools" in argv and argv[argv.index("--tools") + 1] == ""
    assert "--resume" in argv and argv[argv.index("--resume") + 1] == "sess-123"
    assert "--fork-session" in argv
    assert "--model" in argv and argv[argv.index("--model") + 1] == "claude-opus-4-6"
    assert "--settings" not in argv  # never inherit main session hooks
    assert "CLAUDE_CODE_SESSION_ID" not in captured["env"]
    assert b"Where is config?" in fake.stdin.written

    evs = events(bridge)
    assert [e["d"] for e in evs if e["t"] == "btw_delta"] == ["Hello ", "world"]
    assert evs[-1]["t"] == "btw" and evs[-1]["status"] == "done" and evs[-1]["text"] == "Hello world"


def test_codex_btw_uses_ephemeral_fork_and_isolates_from_main_thread(offline, bridge, tmp_path):
    c = Codex(bridge, [], False, str(tmp_path))
    c.thread = "th-main"
    c.model = "gpt-5"
    c.working(True)

    c.run_btw("btw-c1", "Explain foo")
    reqs = [m for m in sent(c) if m.get("method") == "thread/fork"]
    assert len(reqs) == 1
    assert reqs[0]["params"]["threadId"] == "th-main"
    assert reqs[0]["params"]["ephemeral"] is True
    assert reqs[0]["params"]["excludeTurns"] is True
    assert reqs[0]["params"]["sandbox"] == "read-only"
    assert reqs[0]["params"]["approvalPolicy"] == "never"

    # Fork responds
    c.event({"jsonrpc": "2.0", "id": reqs[0]["id"], "result": {"thread": {"id": "th-fork"}}})
    turn_reqs = [m for m in sent(c) if m.get("method") == "turn/start"]
    assert len(turn_reqs) == 1 and turn_reqs[0]["params"]["threadId"] == "th-fork"

    # Events on forked thread stream to btw and never touch main chat or working state
    c.event({"method": "turn/started", "params": {"threadId": "th-fork", "turn": {"id": "t-fork"}}})
    c.event({"method": "item/commandExecution/requestApproval", "id": 99, "params": {"threadId": "th-fork", "command": "ls"}})
    c.event({"method": "item/agentMessage/delta", "params": {"threadId": "th-fork", "itemId": "i1", "delta": "Foo is "}})
    c.event({"method": "item/agentMessage/delta", "params": {"threadId": "th-fork", "itemId": "i1", "delta": "bar."}})
    c.event({"method": "turn/completed", "params": {"threadId": "th-fork", "turn": {"id": "t-fork", "status": "completed"}}})

    # Approval was declined automatically
    replies = [m for m in sent(c) if m.get("id") == 99]
    assert replies == [{"jsonrpc": "2.0", "id": 99, "result": {"decision": "decline"}}]
    # Main thread stayed busy and got zero msg/delta events
    assert c.busy is True
    evs = events(bridge)
    assert not any(e["t"] in ("msg", "delta", "ask") for e in evs)
    assert [e["d"] for e in evs if e["t"] == "btw_delta"] == ["Foo is ", "bar."]
    assert evs[-1]["t"] == "btw" and evs[-1]["status"] == "done" and evs[-1]["text"] == "Foo is bar."


def test_opencode_btw_forks_streams_and_deletes_fork(offline, bridge, tmp_path, monkeypatch):
    oc = OpenCode(bridge, [], False, str(tmp_path))
    oc.sid = "ses-main"
    oc.used = {"providerID": "anthropic", "modelID": "claude-sonnet"}
    calls = []

    def fake_http(method, path, body=None, timeout=30):
        calls.append((method, path, body))
        if method == "POST" and path == "/session/ses-main/fork":
            return {"id": "ses-fork"}
        if method == "POST" and path == "/session/ses-fork/prompt_async":
            # Emit SSE events asynchronously on a worker thread
            def emit_sse():
                oc.event({"type": "message.updated", "properties": {"info": {"id": "m1", "sessionID": "ses-fork", "role": "assistant"}}})
                oc.event({"type": "permission.asked", "properties": {"id": "p1", "sessionID": "ses-fork", "permission": "bash"}})
                oc.event({"type": "message.part.delta", "properties": {"sessionID": "ses-fork", "messageID": "m1", "partID": "pt1", "field": "text", "delta": "OC reply"}})
                oc.event({"type": "session.idle", "properties": {"sessionID": "ses-fork"}})
            threading.Thread(target=emit_sse, daemon=True).start()
            return None
        return None

    monkeypatch.setattr(oc, "http", fake_http)
    oc.run_btw("btw-oc1", "What port?")

    assert ("POST", "/session/ses-main/fork", {}) in calls
    assert any(m == "POST" and p == "/session/ses-fork/permissions/p1" and b == {"response": "reject"} for m, p, b in calls)
    assert ("DELETE", "/session/ses-fork", None) in calls
    evs = events(bridge)
    assert not any(e["t"] in ("msg", "delta", "ask") for e in evs)
    assert [e["d"] for e in evs if e["t"] == "btw_delta"] == ["OC reply"]
    assert evs[-1]["t"] == "btw" and evs[-1]["status"] == "done" and evs[-1]["text"] == "OC reply"


def test_pi_btw_forks_ephemeral_no_tools(offline, bridge, tmp_path, monkeypatch):
    p = Pi(bridge, [], False, str(tmp_path))
    sess_file = tmp_path / "sess.jsonl"
    sess_file.write_text("{}\n", encoding="utf-8")
    bridge.save(resume=str(sess_file))
    p.provider, p.model_id, p.thinking = "anthropic", "claude-sonnet", "medium"

    captured = {}
    fake = FakeProc(
        stdout_lines=[
            {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "Pi "}},
            {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "side"}},
            {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "Pi side"}]}},
        ]
    )

    def fake_popen(argv, **kw):
        captured["argv"] = argv
        return fake

    monkeypatch.setattr(util.subprocess, "Popen", fake_popen)
    p.run_btw("btw-pi1", "Quick check?")

    argv = captured["argv"]
    assert argv[:6] == ["pi", "-p", "--no-session", "--no-tools", "--mode", "json"]
    assert "--fork" in argv and argv[argv.index("--fork") + 1] == str(sess_file)
    assert "--provider" in argv and "--model" in argv and "--thinking" in argv
    evs = events(bridge)
    assert [e["d"] for e in evs if e["t"] == "btw_delta"] == ["Pi ", "side"]
    assert evs[-1]["t"] == "btw" and evs[-1]["status"] == "done" and evs[-1]["text"] == "Pi side"


def test_agy_btw_forks_filters_updates_declines_tools_and_closes(offline, bridge, tmp_path, monkeypatch):
    monkeypatch.setattr(agy_mod.Agy, "spawn", lambda self: setattr(self, "p", FakeProc()))
    a = Agy(bridge, [], False, str(tmp_path))
    a.ready, a.session_id = True, "conv-main"
    a.working(True)

    a.run_btw("btw-a1", "Which file?")
    fork_req = [m for m in sent(a) if m.get("method") == "session/fork"][-1]
    assert fork_req["params"]["sessionId"] == "conv-main"

    # Replay noise from forked session BEFORE fork response is ignored by main chat
    a.event({"method": "session/update", "params": {"sessionId": "conv-fork", "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "old history"}}}})

    # Fork response arrives -> prompts forked session
    a.event({"jsonrpc": "2.0", "id": fork_req["id"], "result": {"sessionId": "conv-fork"}})
    prompt_req = [m for m in sent(a) if m.get("method") == "session/prompt"][-1]
    assert prompt_req["params"]["sessionId"] == "conv-fork"

    # Permission request on forked session is auto-cancelled
    a.event({"jsonrpc": "2.0", "id": 77, "method": "session/request_permission", "params": {"sessionId": "conv-fork"}})
    assert {"jsonrpc": "2.0", "id": 77, "result": {"outcome": {"outcome": "cancelled"}}} in sent(a)

    # Answer streams and completes -> session/close called
    a.event({"method": "session/update", "params": {"sessionId": "conv-fork", "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "deck/server.py"}}}})
    a.event({"jsonrpc": "2.0", "id": prompt_req["id"], "result": {"stopReason": "end_turn"}})

    assert any(m.get("method") == "session/close" and m["params"]["sessionId"] == "conv-fork" for m in sent(a))
    assert "conv-fork" in a._btw_conv_ids
    assert a.busy is True
    evs = events(bridge)
    assert not any(e["t"] in ("msg", "delta", "ask") for e in evs)
    assert [e["d"] for e in evs if e["t"] == "btw_delta"] == ["deck/server.py"]
    assert evs[-1]["t"] == "btw" and evs[-1]["status"] == "done" and evs[-1]["text"] == "deck/server.py"


def test_acp_btw_uses_fork_when_advertised_and_errors_when_not(offline, bridge, tmp_path):
    a = Acp(bridge, ["--acp-cmd", "dummy-acp"], False, str(tmp_path))
    a.p = FakeProc()
    a.session_id = "acp-main"
    a.ready = True

    # Without fork capability -> clean error
    a.capabilities = {}
    a.run_btw("btw-no", "hi?")
    assert events(bridge)[-1]["t"] == "btw" and events(bridge)[-1]["status"] == "error"

    # With fork + close capability -> forks, streams, closes
    a.capabilities = {"sessionCapabilities": {"fork": {}, "close": {}}}
    a.run_btw("btw-yes", "what next?")
    fork_req = [m for m in sent(a) if m.get("method") == "session/fork"][-1]
    a.event({"jsonrpc": "2.0", "id": fork_req["id"], "result": {"sessionId": "acp-fork"}})
    prompt_req = [m for m in sent(a) if m.get("method") == "session/prompt"][-1]
    a.event({"method": "session/update", "params": {"sessionId": "acp-fork", "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Run tests."}}}})
    a.event({"jsonrpc": "2.0", "id": prompt_req["id"], "result": {"stopReason": "end_turn"}})
    assert any(m.get("method") == "session/close" and m["params"]["sessionId"] == "acp-fork" for m in sent(a))
    assert events(bridge)[-1]["t"] == "btw" and events(bridge)[-1]["status"] == "done" and events(bridge)[-1]["text"] == "Run tests."


@pytest.mark.asyncio
async def test_terminal_chat_forwards_btw_abort_and_dismiss(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CHAT_DIR", tmp_path)
    sent_cmds = []
    monkeypatch.setattr(sessions, "chat_command", lambda name, cmd: sent_cmds.append((name, cmd)))

    class FakeMsg:
        def __init__(self, payload):
            self.type = terminal_api.WSMsgType.TEXT
            self.data = json.dumps(payload)

    class FakeWS:
        closed = False

        def __init__(self, msgs):
            self._msgs = iter(msgs)

        def __aiter__(self):
            return self

        async def __anext__(self):
            try:
                return next(self._msgs)
            except StopIteration:
                self.closed = True
                raise StopAsyncIteration from None

        async def send_str(self, _s):
            pass

    ws = FakeWS([
        FakeMsg({"t": "btw_abort", "id": "btw-1"}),
        FakeMsg({"t": "btw_dismiss", "id": "btw-1"}),
    ])
    await terminal_api.terminal_chat(ws, None, "chat-1")
    assert sent_cmds == [
        ("chat-1", {"t": "btw_abort", "id": "btw-1"}),
        ("chat-1", {"t": "btw_dismiss", "id": "btw-1"}),
    ]
