import io
import json
import time

import pytest

from deck.agents import bridges
from deck.api import terminal as terminal_api
from deck.bridge import adapter as adapter_mod
from deck.bridge import agy as agy_mod
from deck.bridge import codex as codex_mod
from deck.bridge import util
from deck.bridge.acp import Acp
from deck.bridge.agy import Agy
from deck.bridge.bridge import Bridge
from deck.bridge.claude import Claude
from deck.bridge.codex import Codex
from deck.bridge.opencode import OpenCode
from deck.bridge.pi import Pi
from deck.bridge.protocol import BtwDismiss, Say
from deck.core import config
from deck.features import session_text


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
        lambda self, argv, **_kw: setattr(self, "p", FakeProc()) or setattr(self, "argv_started", argv),
    )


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
    assert a.busy is True
    evs = events(bridge)
    assert [e["text"] for e in evs if e["t"] == "user"] == ["Main prompt"]
    assert not any(e["t"] == "queued" for e in evs)
    assert any(e["t"] == "btw" and e.get("q") == "what config file?" and e["status"] == "working" for e in evs)
    assert [e["d"] for e in evs if e["t"] == "btw_delta"] == ["Quick ", "answer"]
    done_ev = [e for e in evs if e["t"] == "btw" and e["status"] == "done"][-1]
    assert done_ev["text"] == "Quick answer"

    a.handle(BtwDismiss(done_ev["id"]))
    assert any(e["t"] == "btw_dismiss" and e["id"] == done_ev["id"] for e in events(bridge))

    monkeypatch.setattr(config, "CHAT_DIR", tmp_path)
    txt = session_text.chat_text("btw-test")
    assert "Main prompt" in txt and "Main reply" in txt
    assert "what config file?" not in txt and "Quick answer" not in txt


def test_claude_btw_uses_acp_fork(offline, bridge, tmp_path):
    c = Claude(bridge, [], False, str(tmp_path))
    c.ready, c.session_id = True, "sess-123"
    c.capabilities = {"sessionCapabilities": {"fork": {}, "close": {}}}

    c.run_btw("btw-1", "Where is config?")
    fork_req = sent(c)[-1]
    assert fork_req["method"] == "session/fork" and fork_req["params"]["sessionId"] == "sess-123"
    c.event({"jsonrpc": "2.0", "id": fork_req["id"], "result": {"sessionId": "sess-fork"}})
    prompt_req = sent(c)[-1]
    assert prompt_req["method"] == "session/prompt" and prompt_req["params"]["sessionId"] == "sess-fork"
    c.event({"jsonrpc": "2.0", "method": "session/update", "params": {
        "sessionId": "sess-fork",
        "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Hello world"}},
    }})
    c.event({"jsonrpc": "2.0", "id": prompt_req["id"], "result": {"stopReason": "end_turn"}})
    assert any(m.get("method") == "session/close" and m.get("params") == {"sessionId": "sess-fork"} for m in sent(c))
    evs = events(bridge)
    assert [e["d"] for e in evs if e["t"] == "btw_delta"] == ["Hello world"]
    assert evs[-1]["t"] == "btw" and evs[-1]["status"] == "done" and evs[-1]["text"] == "Hello world"


def test_codex_btw_uses_acp_fork(offline, bridge, tmp_path):
    c = Codex(bridge, [], False, str(tmp_path))
    c.ready, c.session_id = True, "th-main"
    c.capabilities = {"sessionCapabilities": {"fork": {}, "close": {}}}
    c.working(True)

    c.run_btw("btw-c1", "Explain foo")
    fork_req = sent(c)[-1]
    assert fork_req["method"] == "session/fork" and fork_req["params"]["sessionId"] == "th-main"
    c.event({"jsonrpc": "2.0", "id": fork_req["id"], "result": {"sessionId": "th-fork"}})
    prompt_req = sent(c)[-1]
    assert prompt_req["method"] == "session/prompt" and prompt_req["params"]["sessionId"] == "th-fork"
    c.event({"jsonrpc": "2.0", "id": 99, "method": "session/request_permission", "params": {"sessionId": "th-fork"}})
    c.event({"jsonrpc": "2.0", "method": "session/update", "params": {
        "sessionId": "th-fork",
        "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Foo is bar."}},
    }})
    c.event({"jsonrpc": "2.0", "id": prompt_req["id"], "result": {"stopReason": "end_turn"}})

    assert any(m.get("id") == 99 and m.get("result") == {"outcome": {"outcome": "cancelled"}} for m in sent(c))
    assert c.busy is True
    evs = events(bridge)
    assert not any(e["t"] in ("msg", "delta", "ask") for e in evs)
    assert [e["d"] for e in evs if e["t"] == "btw_delta"] == ["Foo is bar."]
    assert evs[-1]["t"] == "btw" and evs[-1]["status"] == "done" and evs[-1]["text"] == "Foo is bar."


def test_opencode_btw_forks_streams_and_deletes_fork(offline, bridge, tmp_path):
    oc = OpenCode(bridge, [], False, str(tmp_path))
    oc.ready, oc.session_id = True, "ses-main"
    oc.capabilities = {"sessionCapabilities": {"fork": {}, "close": {}}}

    oc.run_btw("btw-oc1", "What port?")
    fork_req = sent(oc)[-1]
    assert fork_req["method"] == "session/fork" and fork_req["params"]["sessionId"] == "ses-main"
    oc.event({"jsonrpc": "2.0", "id": fork_req["id"], "result": {"sessionId": "ses-fork"}})

    prompt_req = sent(oc)[-1]
    assert prompt_req["method"] == "session/prompt" and prompt_req["params"]["sessionId"] == "ses-fork"
    oc.event({"jsonrpc": "2.0", "id": 77, "method": "session/request_permission", "params": {"sessionId": "ses-fork"}})
    oc.event({"jsonrpc": "2.0", "method": "session/update", "params": {
        "sessionId": "ses-fork",
        "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "OC reply"}},
    }})
    oc.event({"jsonrpc": "2.0", "id": prompt_req["id"], "result": {"stopReason": "end_turn"}})

    assert any(m.get("id") == 77 and m.get("result") == {"outcome": {"outcome": "cancelled"}} for m in sent(oc))
    assert any(m.get("method") == "session/close" and m.get("params") == {"sessionId": "ses-fork"} for m in sent(oc))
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

    a.event({"method": "session/update", "params": {"sessionId": "conv-fork", "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "old history"}}}})

    a.event({"jsonrpc": "2.0", "id": fork_req["id"], "result": {"sessionId": "conv-fork"}})
    prompt_req = [m for m in sent(a) if m.get("method") == "session/prompt"][-1]
    assert prompt_req["params"]["sessionId"] == "conv-fork"

    a.event({"jsonrpc": "2.0", "id": 77, "method": "session/request_permission", "params": {"sessionId": "conv-fork"}})
    assert {"jsonrpc": "2.0", "id": 77, "result": {"outcome": {"outcome": "cancelled"}}} in sent(a)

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

    a.capabilities = {}
    a.run_btw("btw-no", "hi?")
    assert events(bridge)[-1]["t"] == "btw" and events(bridge)[-1]["status"] == "error"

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
    monkeypatch.setattr(bridges, "chat_command", lambda name, cmd: sent_cmds.append((name, cmd)))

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
