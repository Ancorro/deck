import json
import threading

import pytest

from deck import chat_bridge
from deck.bridge import claude as claude_adapter
from deck.bridge import util


def claude(tmp_path, monkeypatch):
    monkeypatch.setattr(util, "resolve", lambda _: ["claude"])
    b = chat_bridge.Bridge(str(tmp_path), "stop-test")
    c = chat_bridge.Claude(b, [], False, str(tmp_path))
    c.ready = True
    writes = []
    c.write = writes.append
    return b, c, writes


def test_stop_without_interruption_record_clears_working(tmp_path, monkeypatch):
    """Escape cancels Claude's 429 retry without a Stop hook or interruption transcript."""
    b, c, writes = claude(tmp_path, monkeypatch)
    try:
        c.working(True)
        c.command({"t": "abort"})
        assert writes == ["\x1b"]
        assert not c.busy
        assert b.status["state"] == "your_turn"
        quiet = c.quiet

        # A delayed assistant record from the cancelled request must not start another turn.
        c.record({"type": "assistant", "timestamp": "2000-01-01T00:00:00Z",
                  "message": {"id": "old", "content": [{"type": "text", "text": "old reply"}]}})
        assert not c.busy
        assert c.quiet == quiet
        c.hook({"hook_event_name": "Stop"})  # a normal turn may still report its stop later
        assert not c.busy

        # The same session can accept the next prompt, rather than needing a restart.
        monkeypatch.setattr("time.sleep", lambda _: None)
        c.command({"t": "say", "text": "Try again"})
        assert c.busy
        assert writes[-2:] == ["\x1b[200~Try again\x1b[201~", "\r"]
        assert writes[1:-2] == ["\x15"] * 4
    finally:
        b.out.close()


def test_stop_write_failure_keeps_session_working(tmp_path, monkeypatch):
    b, c, _ = claude(tmp_path, monkeypatch)
    try:
        c.working(True)
        def broken_write(_):
            raise OSError("terminal is unavailable")
        c.write = broken_write
        with pytest.raises(OSError, match="terminal is unavailable"):
            c.command({"t": "abort"})
        assert c.busy
        assert b.status["state"] == "working"
    finally:
        b.out.close()


def test_repeated_stop_does_not_emit_duplicate_state(tmp_path, monkeypatch):
    b, c, writes = claude(tmp_path, monkeypatch)
    try:
        c.working(True)
        c.command({"t": "abort"})
        c.command({"t": "abort"})
    finally:
        b.out.close()
    events = [json.loads(line) for line in b.out_path.read_text(encoding="utf-8").splitlines()]
    assert writes == ["\x1b", "\x1b"]
    assert [e["s"] for e in events if e.get("t") == "state"] == ["working", "your_turn"]


def test_terminal_retry_notice_handles_chunks_and_deduplicates(tmp_path, monkeypatch):
    b, c, _ = claude(tmp_path, monkeypatch)
    try:
        c.working(True)
        for chunk in ["\x1b[3", "1m✻ API error · Ret", "rying in 3s · attempt 1/10\x1b[0m"]:
            c.retry_notice(chunk)
        c.retry_notice("API error · Retrying in 2s · attempt 1/10")
        c.retry_notice("API error · Retrying in 6s · attempt 2/10")
        assert c.busy and b.status["state"] == "working"
        c.command({"t": "abort"})
        # Old terminal output after Stop cannot reopen an error card.
        c.retry_notice("API error · Retrying in 3s · attempt 1/10")
        c.working(True)
        c.retry_notice("unrelated output")
        assert not c.retry_reported  # the previous turn's terminal buffer was discarded
        c.retry_notice("API error · Retrying in 3s · attempt 1/10")
    finally:
        b.out.close()
    events = [json.loads(line) for line in b.out_path.read_text(encoding="utf-8").splitlines()]
    errors = [e for e in events if e.get("t") == "note" and e.get("err")]
    assert len(errors) == 2
    assert errors[0]["text"] == "Claude: API error · Retrying in 3s · attempt 1/10. Stop cancels the retry."


def test_next_prompt_clears_cancelled_multiline_draft(tmp_path, monkeypatch):
    b, c, writes = claude(tmp_path, monkeypatch)
    monkeypatch.setattr("time.sleep", lambda _: None)
    try:
        c.command({"t": "say", "text": "first\nsecond\nthird"})
        c.command({"t": "abort"})
        writes.clear()
        c.command({"t": "say", "text": "replacement"})
        assert writes == ["\x15"] * 8 + ["\x1b[200~replacement\x1b[201~", "\r"]
        writes.clear()
        c.command({"t": "say", "text": "next"})
        assert writes == ["\x1b[200~next\x1b[201~", "\r"]
    finally:
        b.out.close()


def test_initial_prompt_line_count_is_kept_for_cancellation(tmp_path, monkeypatch):
    b, c, writes = claude(tmp_path, monkeypatch)
    monkeypatch.setattr("time.sleep", lambda _: None)
    monkeypatch.setattr(c, "redraw", lambda *a: None)
    monkeypatch.setattr(c, "pump", lambda: None)
    monkeypatch.setattr(claude_adapter, "Term", lambda *a: type("Term", (), {"wait": lambda self: 0})())
    try:
        assert c.run("first\nsecond") == 0
        c.command({"t": "abort"})
        writes.clear()
        c.command({"t": "say", "text": "replacement"})
        assert writes == ["\x15"] * 6 + ["\x1b[200~replacement\x1b[201~", "\r"]
    finally:
        b.out.close()


@pytest.mark.parametrize("exe,typed", [("C:/infra/bin/shims/claude.cmd", True), ("C:/x/claude.exe", False)])
def test_first_message_through_a_cmd_shim_is_typed_not_an_argument(tmp_path, monkeypatch, exe, typed):
    """cmd.exe ends an argument at its first newline: through a claude.cmd shim the bug button's report arrived as
    its first line only (2026-12-01). A .cmd program gets the first message typed (pasted, newlines kept) instead."""
    b, c, writes = claude(tmp_path, monkeypatch)
    monkeypatch.setattr(claude_adapter, "WINDOWS", True)
    monkeypatch.setattr("time.sleep", lambda _: None)
    monkeypatch.setattr(c, "redraw", lambda *a: None)
    monkeypatch.setattr(c, "pump", lambda: None)
    c.argv = [exe, *c.argv[1:]]
    started = []

    class Started(threading.Thread):  # run the typing thread inline, so the test sees its writes
        def start(self):
            started.append(self)
            self.run()
    monkeypatch.setattr(claude_adapter.threading, "Thread", Started)
    argvs = []
    monkeypatch.setattr(claude_adapter, "Term", lambda argv, *a: argvs.append(argv) or
                        type("Term", (), {"wait": lambda self: 0})())
    first = "report:\n\nline two 100% ^ \"quoted\""
    try:
        assert c.run(first) == 0
    finally:
        b.out.close()
    if typed:
        assert not any(first in a for a in argvs[0])
        assert len(writes) == 2 and writes[0].startswith("\x1b[200~[") and writes[1] == "\r"
        assert writes[0].endswith(first + "\x1b[201~")
    else:
        assert argvs[0][-1].endswith(first) and writes == []


def test_a_lone_slash_is_not_typed_into_the_agent(tmp_path, monkeypatch):
    """A stray "/" typed into Claude's terminal opens its command picker, and the Enter after it ran the first
    command in the list (user 2026-10-26). The bridge drops it with a note; "/compact" and messages still go through."""
    b, c, writes = claude(tmp_path, monkeypatch)
    try:
        c.handle({"t": "say", "text": " / "})
        c.handle({"t": "say", "text": "//"})
        assert writes == [] and not c.busy
        events = [json.loads(line) for line in (tmp_path / "stop-test.jsonl").read_text(encoding="utf-8").splitlines()]
        notes = [e["text"] for e in events if e.get("t") == "note"]
        assert len(notes) == 2 and "lone /" in notes[0]
        c.handle({"t": "say", "text": "hello"})
        assert "".join(writes).endswith("hello\x1b[201~\r")  # a message is pasted and sent
    finally:
        b.out.close()



def transcript_turn(tmp_path, monkeypatch):
    b, c, _ = claude(tmp_path, monkeypatch)
    transcript = tmp_path / "t.jsonl"
    transcript.write_text("", encoding="utf-8")
    c.hook({"hook_event_name": "SessionStart", "transcript_path": str(transcript), "session_id": "s"})
    c.hook({"hook_event_name": "UserPromptSubmit"})
    return b, c, transcript


def add(transcript, *recs):
    with open(transcript, "a", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps({"timestamp": "2999-01-01T00:00:00Z", **r}) + "\n")


REPLY = {"type": "assistant", "message": {"id": "m1", "model": "claude-haiku", "stop_reason": "end_turn",
                                          "content": [{"type": "text", "text": "pong"}]}}
DONE = {"type": "system", "subtype": "turn_duration", "durationMs": 1000}


def states(b):
    b.out.close()
    events = [json.loads(line) for line in b.out_path.read_text(encoding="utf-8").splitlines()]
    return [(e["t"], e.get("s")) for e in events if e["t"] in ("msg", "state")]


def test_stop_before_the_reply_reaches_the_transcript_waits_for_turn_duration(tmp_path, monkeypatch):
    """Claude Code 2.1.318 on a busy machine: the Stop hook runs seconds before the reply is written to the
    transcript. Ended on Stop, "your turn" came before the reply; the turn now ends on its turn_duration record."""
    b, c, transcript = transcript_turn(tmp_path, monkeypatch)
    c.hook({"hook_event_name": "Stop"})
    assert c.busy
    add(transcript, REPLY, DONE)
    c.read_transcript()
    assert not c.busy
    assert states(b) == [("state", "working"), ("msg", None), ("state", "your_turn")]


def test_turn_duration_ends_the_turn_without_a_stop_hook(tmp_path, monkeypatch):
    b, c, transcript = transcript_turn(tmp_path, monkeypatch)
    add(transcript, REPLY, DONE)
    c.read_transcript()
    assert not c.busy
    assert states(b) == [("state", "working"), ("msg", None), ("state", "your_turn")]


def test_stop_without_turn_duration_ends_the_turn_after_a_wait(tmp_path, monkeypatch):
    b, c, transcript = transcript_turn(tmp_path, monkeypatch)
    add(transcript, REPLY)
    c.hook({"hook_event_name": "Stop"})
    assert c.busy and c.stopping is not None
    c.stopping -= c.STOP_WAIT + 1
    c.p = type("P", (), {"wait": lambda self: 0})()
    pumps = iter([True, False])
    monkeypatch.setattr(claude_adapter.threading, "Thread", lambda **_: type("T", (), {
        "start": lambda self: None, "is_alive": lambda self: next(pumps)})())
    monkeypatch.setattr(claude_adapter, "Term", lambda *a: c.p)
    c.run("hi")  # its start says "working" again; the wait over, the turn ends
    assert not c.busy
    assert states(b)[-3:] == [("msg", None), ("state", "working"), ("state", "your_turn")]


def test_initial_prompt_sets_busy_so_stop_and_turn_duration_clear_working(tmp_path, monkeypatch):
    b, c, _ = claude(tmp_path, monkeypatch)
    transcript = tmp_path / "t.jsonl"
    transcript.write_text("", encoding="utf-8")
    monkeypatch.setattr(c, "redraw", lambda *a: None)
    monkeypatch.setattr(c, "pump", lambda: None)
    monkeypatch.setattr(claude_adapter, "Term", lambda *a: type("Term", (), {"wait": lambda self: 0})())
    assert c.run("hello") == 0
    assert c.busy and b.status["state"] == "working"
    # Even without UserPromptSubmit, Stop + turn_duration (even with an earlier timestamp) ends the turn.
    c.hook({"hook_event_name": "SessionStart", "transcript_path": str(transcript), "session_id": "s"})
    c.hook({"hook_event_name": "Stop"})
    assert c.stopping is not None
    with open(transcript, "a", encoding="utf-8") as f:
        f.write(json.dumps({"timestamp": "2000-01-01T00:00:00Z", **DONE}) + "\n")
    c.read_transcript()
    assert not c.busy and b.status["state"] == "your_turn"
    b.out.close()


def test_answering_permission_and_question_syncs_busy(tmp_path, monkeypatch):
    b, c, transcript = transcript_turn(tmp_path, monkeypatch)
    monkeypatch.setattr("time.sleep", lambda _: None)
    c.busy = False
    c.asks["perm-1"] = {"Allow": "1", "Deny": "\x1b"}
    c.command({"t": "answer", "id": "perm-1", "value": "Allow"})
    assert c.busy and b.status["state"] == "working"
    add(transcript, REPLY, DONE)
    c.read_transcript()
    assert not c.busy and b.status["state"] == "your_turn"

    # Answering an AskUserQuestion card transitions from needs_you back to working with busy=True.
    c.working(True)
    c.hook({"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion", "tool_use_id": "q1",
            "tool_input": {"questions": [{"question": "Continue?", "options": [{"label": "Yes"}, {"label": "No"}]}]}})
    assert b.status["state"] == "needs_you"
    c.command({"t": "answer", "id": "q1#0", "value": "Yes"})
    assert c.busy and b.status["state"] == "working"
    add(transcript, DONE)
    c.read_transcript()
    assert not c.busy and b.status["state"] == "your_turn"
    b.out.close()


def test_local_slash_command_clears_working_when_fresh(tmp_path, monkeypatch):
    b, c, transcript = transcript_turn(tmp_path, monkeypatch)
    monkeypatch.setattr("time.sleep", lambda _: None)
    c.working(False)
    c.command({"t": "say", "text": "/cost"})
    assert c.busy and b.status["state"] == "working"
    # Historical local-command output does not clear the active command.
    with open(transcript, "a", encoding="utf-8") as f:
        f.write(json.dumps({"timestamp": "2000-01-01T00:00:00Z", "type": "user",
                            "message": {"content": "<local-command-stdout>old</local-command-stdout>"}}) + "\n")
    c.read_transcript()
    assert c.busy
    # Fresh local-command output finishes the command and clears working.
    add(transcript, {"type": "user", "message": {"content": "<local-command-stdout>Total cost: $0.01</local-command-stdout>"}})
    c.read_transcript()
    assert not c.busy and b.status["state"] == "your_turn"
    b.out.close()


def test_session_switch_and_idle_prompt_and_api_error_clear_working(tmp_path, monkeypatch):
    b, c, transcript = transcript_turn(tmp_path, monkeypatch)
    # /clear switches transcript_path via SessionStart.
    other = tmp_path / "t2.jsonl"
    other.write_text("", encoding="utf-8")
    c.hook({"hook_event_name": "SessionStart", "transcript_path": str(other), "session_id": "s2"})
    assert not c.busy and b.status["state"] == "your_turn"

    # idle_prompt notification clears working when Stop or turn_duration was missed.
    c.working(True)
    add(other, REPLY)
    c.hook({"hook_event_name": "Notification", "notification_type": "idle_prompt", "message": "Claude is waiting for your input"})
    assert not c.busy and b.status["state"] == "your_turn"

    # API error transcript record clears working even if StopFailure never arrived.
    c.working(True)
    add(other, {"type": "assistant", "isApiErrorMessage": True, "error": "rate_limit",
                "message": {"content": [{"type": "text", "text": "Rate limited"}]}})
    c.read_transcript()
    assert not c.busy and b.status["state"] == "your_turn"
    b.out.close()


def test_late_end_turn_assistant_record_does_not_rearm_working(tmp_path, monkeypatch):
    b, c, transcript = transcript_turn(tmp_path, monkeypatch)
    c.working(False)
    add(transcript, REPLY)
    c.read_transcript()
    assert not c.busy and b.status["state"] == "your_turn"
    b.out.close()


def test_claude_non_yolo_passes_explicit_permission_mode_and_slash_mode_switches_cleanly(tmp_path, monkeypatch):
    monkeypatch.setattr(util, "resolve", lambda _: ["claude"])
    b = chat_bridge.Bridge(str(tmp_path), "perm-test")
    # Non-YOLO explicitly passes --permission-mode default so ~/.claude/settings.json cannot bypass permissions.
    c = chat_bridge.Claude(b, [], False, str(tmp_path))
    assert "--dangerously-skip-permissions" not in c.argv
    assert c.argv[c.argv.index("--permission-mode") + 1] == "default"

    # YOLO passes --dangerously-skip-permissions without a conflicting --permission-mode flag.
    c_yolo = chat_bridge.Claude(b, ["--dangerously-skip-permissions"], False, str(tmp_path))
    assert "--dangerously-skip-permissions" in c_yolo.argv
    assert "--permission-mode" not in c_yolo.argv

    # Switching from YOLO to plan persists prefs, clears yolo, triggers restart, and omits --dangerously-skip-permissions.
    killed = []
    c_yolo.kill = lambda: killed.append(True)
    c_yolo.slash_mode("plan")
    assert not c_yolo.yolo and c_yolo.mode == "plan" and c_yolo.restarting and killed
    assert b.prefs == {"mode": "plan", "yolo": False}
    rebuilt = c_yolo._build_argv()
    assert "--dangerously-skip-permissions" not in rebuilt
    assert rebuilt[rebuilt.index("--permission-mode") + 1] == "plan"

    # Fresh transcript permission-mode record also persists to prefs.
    c_yolo.quiet = 0
    c_yolo.record({"type": "permission-mode", "permissionMode": "acceptEdits", "timestamp": "2999-01-01T00:00:00Z"})
    assert b.prefs == {"mode": "acceptEdits", "yolo": False}
    b.out.close()
