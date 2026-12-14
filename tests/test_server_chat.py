import json

from deck import config
from deck.api.terminal import chat_media_file, chat_media_headers, chat_resume_at, compact_chat_lines


def test_chat_files(tmp_path, monkeypatch):
    """A page that drew n events of the same log carries on after them; another log (a restart) or a short one: all of it.
    A reply's files come from the chat's own media folder only, and none can run as a page of Deck's."""
    log = tmp_path / "s.jsonl"
    lines = [b'{"t": "clear", "log": 7}\n', b'{"t": "user", "text": "hi"}\n', b'{"t": "state", "s": "working"}\n']
    log.write_bytes(b"".join(lines))
    assert chat_resume_at(log, "7", "2") == len(lines[0]) + len(lines[1])
    assert chat_resume_at(log, "7", "3") == len(b"".join(lines))
    assert chat_resume_at(log, "8", "2") == 0
    assert chat_resume_at(log, "7", "9") == 0
    assert chat_resume_at(log, "", "2") == 0

    monkeypatch.setattr(config, "CHAT_DIR", tmp_path)
    (tmp_path / "s.media").mkdir()
    for f in ("a1.png", "page.html", "x.svg"):
        (tmp_path / "s.media" / f).write_bytes(b"x")
    (tmp_path / "secret.png").write_bytes(b"x")
    assert chat_media_file("s", "a1.png") == tmp_path / "s.media" / "a1.png"
    for name, f in (("s", "../secret.png"), ("s", "..png"), ("s", ".png"), ("..", "s.media"), ("s/..", "x"), ("s", "nope.png")):
        assert chat_media_file(name, f) is None, (name, f)
    png, html, svg = (chat_media_headers(f) for f in ("a1.png", "page.html", "x.svg"))
    assert png["Content-Type"] == "image/png" and png["Content-Disposition"] == "inline"
    for h in (html, svg):  # could hold scripts: a download, never a page
        assert h["Content-Type"] == "application/octet-stream" and h["Content-Disposition"].startswith("attachment")
    assert all(h["Content-Security-Policy"].startswith("sandbox") and h["X-Content-Type-Options"] == "nosniff" for h in (png, html, svg))


def test_compact_chat_lines(tmp_path):
    """Initial full-log compaction drops superseded deltas/msgs/tool_ends/status/steps while preserving order and seen."""
    raw_events = [
        {"t": "clear", "log": 42},
        {"t": "user", "text": "hello"},
        {"t": "status", "parts": ["m", "10%"]},
        {"t": "delta", "m": "m1", "i": 0, "kind": "text", "d": "hel"},
        {"t": "msg", "m": "m1", "blocks": [{"kind": "tool", "id": "t1", "name": "run", "args": {}}]},
        {"t": "tool_end", "id": "t1", "out": "part 1"},
        {"t": "tool_end", "id": "t1", "out": "part 1\npart 2"},
        {"t": "user", "text": "next"},
        {"t": "msg", "m": "m1", "blocks": [{"kind": "text", "text": "final m1"}]},
        {"t": "queued", "id": "q1", "text": "wait"},
        {"t": "unqueued", "id": "q1"},
        {"t": "steps", "items": [{"title": "a", "status": "pending"}]},
        {"t": "steps", "items": [{"title": "a", "status": "done"}]},
        {"t": "status", "parts": ["m", "20%"]},
        {"t": "state", "s": "working"},
        {"t": "state", "s": "idle", "ts": 123},
        {"t": "delta", "m": "m2", "i": 0, "kind": "text", "d": "streaming"},
    ]
    lines = [(json.dumps(e) + "\n").encode() for e in raw_events]
    compacted = [json.loads(s) for s in compact_chat_lines(lines)]
    # m1's final msg stays at m1's first position (before user "next"), deltas for m1 dropped, m2 delta kept
    assert [e["t"] for e in compacted] == [
        "clear", "user", "msg", "tool_end", "user", "steps", "status", "state", "delta", "sync",
    ]
    assert compacted[2] == {"t": "msg", "m": "m1", "blocks": [{"kind": "text", "text": "final m1"}]}
    assert compacted[3] == {"t": "tool_end", "id": "t1", "out": "part 1\npart 2"}
    assert compacted[5] == {"t": "steps", "items": [{"title": "a", "status": "done"}]}
    assert compacted[6] == {"t": "status", "parts": ["m", "20%"]}
    assert compacted[7] == {"t": "state", "s": "idle", "ts": 123}
    assert compacted[8] == {"t": "delta", "m": "m2", "i": 0, "kind": "text", "d": "streaming"}
    assert compacted[-1] == {"t": "sync", "seen": len(raw_events)}

    # Resuming with sync.seen skips the exact bytes of the original file
    log = tmp_path / "s.jsonl"
    log.write_bytes(b"".join(lines))
    assert chat_resume_at(log, "42", str(compacted[-1]["seen"])) == log.stat().st_size
