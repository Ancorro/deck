import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from deck.bridge.bridge import Bridge
from deck.bridge.claude import Claude
from deck.bridge.codex import Codex
from deck.bridge.opencode import OpenCode
from deck.bridge.pi import Pi
from deck.bridge.protocol import Abort, Answer, Say, SendNow, Unhold


def test_concurrent_status_updates_do_not_lose_the_temporary_file(tmp_path, monkeypatch):
    bridge = Bridge(str(tmp_path), "concurrent")
    replace = Path.replace

    def slow_replace(path, target):
        time.sleep(0.001)
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", slow_replace)
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda index: bridge.save(**{f"field{index}": index}), range(40)))
        saved = json.loads(bridge.state_path.read_text(encoding="utf-8"))
        assert all(saved[f"field{index}"] == index for index in range(40))
    finally:
        bridge.out.close()


def test_message_during_agent_startup_is_kept(tmp_path):
    incoming = tmp_path / "startup.in.jsonl"
    incoming.write_text(json.dumps({"t": "say", "text": "Old process"}) + "\n", encoding="utf-8")
    (tmp_path / "startup.state").write_text(json.dumps({"resume": "abc"}), encoding="utf-8")
    b = Bridge(str(tmp_path), "startup")
    with incoming.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"t": "say", "text": "During startup"}) + "\n")
    assert next(b.commands()) == Say("During startup")
    b.out.close()


def test_new_chats_first_start_keeps_lines_sent_before_it_ran(tmp_path):
    incoming = tmp_path / "fresh.in.jsonl"
    lines = [{"t": "say", "text": "/model sonnet"}, {"t": "say", "text": "/effort low"}, {"t": "say", "text": "hi"}]
    incoming.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    b = Bridge(str(tmp_path), "fresh")
    got = b.commands()
    assert [next(got) for _ in lines] == [Say("/model sonnet"), Say("/effort low"), Say("hi")]
    b.out.close()


def test_resume_and_codex_acp_events(tmp_path, monkeypatch):
    b = Bridge(str(tmp_path), "s")
    assert b.prev_resume == ""
    b.save(resume="abc")
    b.state("your_turn", "hi")
    b.out.close()
    b2 = Bridge(str(tmp_path), "s")
    assert b2.prev_resume == "abc"
    b2.state("working")
    assert json.loads((tmp_path / "s.state").read_text(encoding="utf-8"))["resume"] == "abc"
    monkeypatch.setattr(Codex, "start", lambda *_, **__: None)
    monkeypatch.setattr("deck.bridge.util.resolve", lambda cmd: [cmd])
    c = Codex(b2, [], False, str(tmp_path))
    c.model, c.effort, c.mode, c.yolo = "model", "low", "agent-full-access", True
    c.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "plan", "entries": [{"content": "Inspect", "status": "in_progress"}]}}})
    c.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "usage_update", "used": 250, "size": 1000}}})
    c.event({"jsonrpc": "2.0", "method": "quota/status_update", "params": {"pools": [
        {"poolId": "codex", "meters": [
            {"meterId": "primary", "window": "PT5H", "usedPercent": 12},
            {"meterId": "secondary", "window": "P7D", "usedPercent": 34},
        ]}]}})
    c.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "tool_call", "toolCallId": "cmd", "name": "shell", "rawInput": {"command": "printf marker"}}}})
    c.event({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {
        "sessionUpdate": "tool_call_update", "toolCallId": "cmd", "status": "completed", "rawOutput": {"output": "authoritative"}}}})
    b2.out.close()
    events = [json.loads(line) for line in (tmp_path / "s.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(e.get("parts") == ["model", "low", "Context 25% used", "5h 12% used", "wk 34% used"] and e.get("mode") == "yolo"
               for e in events)
    assert [e["out"] for e in events if e.get("t") == "tool_end" and e["id"] == "cmd"][-1] == "authoritative"


def test_opencode_bar_shows_the_sessions_cost():
    c = OpenCode.__new__(OpenCode)
    bars = []
    c.b = type("B", (), {"bar": lambda self, *p, mode="": bars.append((tuple(x for x in p if x), mode))})()
    c.cmd_str, c.model, c.effort, c.yolo, c.mode, c.current_mode = "", "openrouter/kimi", "", False, "", "build"
    c.ctx_used, c.ctx_size, c.cost_usd = None, None, None
    c._quota_cache, c.quota_chips = None, []
    c._on_usage_update({"used": 1000, "size": 10000, "cost": {"amount": 0}})
    assert bars[-1] == (("openrouter/kimi", "Context 10% used"), "build")
    c._on_usage_update({"used": 2500, "size": 10000, "cost": {"amount": 0.0545}})
    assert bars[-1] == (("openrouter/kimi", "Context 25% used", "$0.05"), "build")


def test_queued_messages_offer_what_the_agent_can_do(tmp_path, monkeypatch):
    monkeypatch.setattr("deck.bridge.util.resolve", lambda cmd: [cmd])
    assert Claude.QUEUE_KEYS == [] and Codex.QUEUE_KEYS == []
    b = Bridge(str(tmp_path), "pi")
    monkeypatch.setattr(Pi, "start", lambda *_: None)
    p = Pi(b, [], False, str(tmp_path))
    sent = []
    p.send = sent.append
    p.busy = True
    p.handle(Say("wait, use the other file"))
    assert sent == []
    p.handle(Unhold())
    assert sent == [] and b.waiting == []
    p.handle(Say("send this now"))
    assert sent == []
    p.handle(SendNow())
    assert sent[-1]["type"] == "prompt" and sent[-1]["streamingBehavior"] == "steer"
    p.handle(Say("immediate steer", now=True))
    assert sent[-1]["type"] == "prompt" and sent[-1]["streamingBehavior"] == "steer"
    b.out.close()
    evs = [json.loads(x) for x in (tmp_path / "pi.jsonl").read_text(encoding="utf-8").splitlines()]
    queued = next(e for e in evs if e["t"] == "queued")
    assert queued["keys"] == ["sendnow", "edit"]
    assert any(e["t"] == "unqueued" and e["id"] == queued["id"] for e in evs)


def test_adapter_abort_clears_hold_queue_and_pick_restores_state(tmp_path, monkeypatch):
    monkeypatch.setattr("deck.bridge.util.resolve", lambda cmd: [cmd])
    monkeypatch.setattr(Pi, "start", lambda *_: None)
    b = Bridge(str(tmp_path), "pi-hold")
    p = Pi(b, [], False, str(tmp_path))
    sent = []
    p.send = sent.append
    p.working(True)
    p.handle(Say("held before abort"))
    assert len(p.held) == 1
    p.handle(Abort())
    assert p.held == [] and b.waiting == []
    p.working(False)
    assert not any(m.get("type") == "prompt" for m in sent)

    picked = []
    p.pick("Choice?", [("Alpha", "alpha")], lambda val: picked.append(val))
    assert b.status["state"] == "needs_you"
    aid = next(iter(p.picks))
    p.handle(Answer(aid, "Alpha"))
    assert picked == ["alpha"]
    assert b.status["state"] == "your_turn"
    b.out.close()


def test_attach_notes_concat_with_next_user_or_agent_message(tmp_path):
    from deck.bridge.adapter import Adapter
    from deck.bridge.bridge import Bridge
    from deck.bridge.protocol import Attach, Say, decode_command

    assert decode_command({"t": "attach", "text": "diff 1", "from": "agent in infra-hook/h1"}) == Attach("diff 1", "agent in infra-hook/h1")

    sent = []

    class DummyAdapter(Adapter):
        def command(self, c):
            sent.append(c)

    b = Bridge(tmp_path, "s1")
    a = DummyAdapter(b, [], False, str(tmp_path))

    # Attach two notes: neither triggers a turn or emits a queued bubble
    a.handle(Attach("diff 1", "agent in infra-hook/h1"))
    a.handle(Attach("diff 2", "agent in infra-hook/h1"))
    assert sent == []
    assert a.pending_notes and len(a.pending_notes) == 2

    # Next user message concatenates both notes and drains pending_notes
    a.handle(Say("hello user", "phone app"))
    assert len(sent) == 1
    assert "hello user" in sent[0].text
    assert "[Deck: attached note (auto-concatenated by Deck, separate from user message) from agent in infra-hook/h1]\ndiff 1\n[/Deck: attached note]" in sent[0].text
    assert "[Deck: attached note (auto-concatenated by Deck, separate from user message) from agent in infra-hook/h1]\ndiff 2\n[/Deck: attached note]" in sent[0].text
    assert a.pending_notes == []

    # Bridge.user strips attached notes from visible bubble text while keeping raw
    events = []
    b.emit = lambda ev: events.append(ev)
    b.user(sent[0].text)
    assert events[-1].text == "hello user"
    assert "diff 1" in (events[-1].raw or "")

    # Next agent message also picks up newly attached notes
    a.handle(Attach("diff 3", "agent in infra-hook/h1"))
    a.handle(Say("handoff", "agent in h1/other", now=True))
    assert len(sent) == 2
    assert "handoff" in sent[1].text
    assert "diff 3" in sent[1].text
    assert a.pending_notes == []


def test_a_keyed_note_replaces_the_pending_one_with_its_key(tmp_path):
    from deck.bridge.adapter import Adapter
    from deck.bridge.bridge import Bridge
    from deck.bridge.protocol import Say, decode_command

    sent = []

    class DummyAdapter(Adapter):
        def command(self, c):
            sent.append(c)

    a = DummyAdapter(Bridge(tmp_path, "s1"), [], False, str(tmp_path))
    for text, key in (("brain on", "brain"), ("rule diff", ""), ("brain off", "brain")):
        a.handle(decode_command({"t": "attach", "text": text, "from": "x", "key": key}))
    a.handle(Say("hi"))
    assert "brain off" in sent[0].text and "rule diff" in sent[0].text and "brain on" not in sent[0].text


def test_generic_acknowledgement_title_refreshes_on_substantive_message(tmp_path):
    b = Bridge(str(tmp_path), "titles")
    try:
        b.name("Brief conversation acknowledgment")
        assert b.status["name"] == "Brief conversation acknowledgment"
        b.user("ok")
        assert b.status["name"] == "Brief conversation acknowledgment"
        b.user("Fix the model picker race in composer")
        assert b.status["name"] == "Fix the model picker race in composer"
        b.name("Initial greeting")
        assert b.status["name"] == "Fix the model picker race in composer"
    finally:
        b.out.close()


def test_one_echo_removes_one_exact_message(tmp_path):
    bridge = Bridge(str(tmp_path), "echo")
    try:
        bridge.waiting = [("1", "go"), ("2", "please go"), ("3", "please go")]
        bridge.user("please go")
        assert bridge.waiting == [("1", "go"), ("3", "please go")]
    finally:
        bridge.out.close()
