import io
import json
import subprocess
import sys

import pytest

from deck import agents
from deck import deck_mcp as dm


class FakeDeckClient(dm.DeckClient):
    def __init__(self, responses=None, *, session: str | None = "deck-s1", **kw):
        super().__init__(base_url="http://127.0.0.1:8787", session=session, host="box-a", retry_delay=0.0, **kw)
        self.calls = []
        self._responses = list(responses or [])

    def _request(self, method, path, body=None):
        self.calls.append((method, path, body))
        if self._responses:
            return self._responses.pop(0)
        return 200, json.dumps({"id": "ok-1"})


def test_deck_mcp_initialize_and_tools_list(monkeypatch, capsys):
    cli = FakeDeckClient()
    monkeypatch.setattr("sys.stdin", iter([
        '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}\n',
        '{"jsonrpc":"2.0","method":"notifications/initialized"}\n',
        '{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n',
    ]))
    dm.serve(cli)
    lines = [json.loads(ln) for ln in capsys.readouterr().out.splitlines() if ln.strip()]
    assert len(lines) == 2
    assert lines[0]["result"]["serverInfo"]["name"] == "deck"
    assert "shelf_pin" in lines[0]["result"]["instructions"]
    names = {t["name"] for t in lines[1]["result"]["tools"]}
    assert names == {
        "board_post", "board_delete", "shelf_read", "shelf_pin", "shelf_link",
        "set_project", "sessions_list", "session_launch", "session_read", "session_send",
    }


def test_deck_mcp_board_shelf_project_and_sessions():
    cli = FakeDeckClient([
        (200, '{"id":"b1"}'),
        (200, '{"ok":true}'),
        (200, '# Shelf\n- item'),
        (200, '{"id":"p1"}'),
        (200, '{"id":"l1"}'),
        (200, '{"project":"repo"}'),
        (200, '# box-a'),
        (200, 'recent output'),
        (200, 'sent to s2'),
    ])
    assert json.loads(cli.call("board_post", {"kind": "status", "title": "deck", "text": "ok", "key": "status-deck"})) == {"id": "b1"}
    cli.call("board_delete", {"id": "b1"})
    assert "Shelf" in cli.call("shelf_read", {"id": "x1", "all": True})
    cli.call("shelf_pin", {"url": "https://example.com", "title": "Ex", "main": True, "folder": "/repo"})
    cli.call("shelf_link", {"path": "/repo/paper.pdf", "title": "Paper"})
    cli.call("set_project", {"folder": "/repo"})
    cli.call("sessions_list", {"here": True})
    cli.call("session_read", {"name": "s2", "host": "box-b", "chars": 2000})
    cli.call("session_send", {"name": "s2", "host": "box-b", "text": "handoff", "attach": True})

    assert cli.calls == [
        ("POST", "/api/board", {"kind": "status", "title": "deck", "text": "ok", "key": "status-deck", "session": "deck-s1"}),
        ("DELETE", "/api/board/b1", None),
        ("GET", "/api/shelf/agent?id=x1&all=1", None),
        ("POST", "/api/shelf/pin", {"url": "https://example.com", "title": "Ex", "folder": "/repo", "main": True, "session": "deck-s1"}),
        ("POST", "/api/shelf/link", {"path": "/repo/paper.pdf", "title": "Paper", "session": "deck-s1"}),
        ("PUT", "/api/sessions/deck-s1/project", {"folder": "/repo"}),
        ("GET", "/api/agent/sessions?here=1", None),
        ("GET", "/peer/box-b/api/agent/sessions/s2?chars=2000", None),
        ("POST", "/peer/box-b/api/agent/sessions/s2/send", {"text": "handoff", "from": "box-a/deck-s1", "attach": True}),
    ]


def test_deck_mcp_retries_503_once_and_reports_persistent_failure():
    cli = FakeDeckClient([
        (503, '{"error":"unreachable","retry":true}'),
        (200, '{"id":"saved-1"}'),
    ])
    assert json.loads(cli.call("board_post", {"title": "Hi", "text": "ok"})) == {"id": "saved-1"}
    assert len(cli.calls) == 2

    cli_fail = FakeDeckClient([
        (503, '{"error":"unreachable","retry":true}'),
        (503, '{"error":"unreachable","retry":true}'),
    ])
    with pytest.raises(RuntimeError, match="nothing was saved"):
        cli_fail.call("board_post", {"title": "Hi", "text": "ok"})


def test_deck_mcp_rejects_bad_segments_and_missing_session(monkeypatch):
    cli = FakeDeckClient()
    with pytest.raises(ValueError, match="invalid path segment"):
        cli.call("session_read", {"name": "../evil"})
    with pytest.raises(ValueError, match="invalid path segment"):
        cli.call("board_delete", {"id": "a/b"})

    # Explicit session="" must not inherit a live DECK_SESSION_NAME or hit a real Deck server.
    monkeypatch.setenv("DECK_SESSION_NAME", "live-real-session")
    no_sess = FakeDeckClient(session="")
    assert no_sess.session == ""
    with pytest.raises(ValueError, match="DECK_SESSION_NAME"):
        no_sess.call("set_project", {"folder": "/repo"})
    assert no_sess.calls == []

    monkeypatch.delenv("DECK_SESSION_NAME", raising=False)
    env_empty = dm.DeckClient(base_url="http://127.0.0.1:8787", host="box-a", retry_delay=0.0)
    with pytest.raises(ValueError, match="DECK_SESSION_NAME"):
        env_empty.call("set_project", {"folder": "/repo"})


def test_deck_mcp_loads_prompt_standalone():
    out = subprocess.check_output(
        [sys.executable, "-c", (
            "import runpy; m = runpy.run_path(r'" + str(agents.DECK_MCP) + "'); "
            "print(m['instructions']())"
        )],
        text=True,
    )
    assert "board_post" in out and "shelf_pin" in out


def test_board_utf8_on_windows_pipe(monkeypatch, capsys):
    cli = FakeDeckClient()
    title = "Leads · 量子"
    request = {"id": 1, "method": "tools/call", "params": {
        "name": "board_post", "arguments": {"title": title},
    }}
    pipe = io.BytesIO(json.dumps(request, ensure_ascii=False).encode("utf-8"))
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(pipe, encoding="cp1252"))
    dm.serve(cli)
    assert cli.calls[0][2]["title"] == title
    assert json.loads(capsys.readouterr().out)["id"] == 1


def test_launch_neon_peer_and_group():
    cli = FakeDeckClient([(200, '{"session":"child"}'), (200, '{}')])
    args = {"agent": "agy", "text": "Investigate", "cwd": "/repo", "model": "gemini-4-neon-high",
            "label": "RoPE", "effort": "high", "worktree": True}
    result = json.loads(cli.call("session_launch", dict(args, host="box-b")))
    assert result == {"session": "child", "host": "box-b"}
    assert cli.calls == [
        ("POST", "/peer/box-b/api/agent", dict(args, background_launch=True)),
        ("PUT", "/api/settings", {"group_session": {
            "parent": "box-a/deck-s1", "child": "box-b/child", "title": "RoPE",
        }}),
    ]


def test_launch_preserves_success_if_grouping_fails():
    cli = FakeDeckClient([(200, '{"session":"child"}'), (400, 'full')])
    result = json.loads(cli.call("session_launch", {"agent": "agy", "text": "run"}))
    assert result["session"] == "child" and "warning" in result
    assert cli.calls[0][1] == "/api/agent" and len(cli.calls) == 2
    for args in ({"text": " "}, {"host": "../bad"}):
        with pytest.raises(ValueError):
            cli.call("session_launch", dict({"agent": "agy", "text": "run"}, **args))
    assert len(cli.calls) == 2


def test_launch_group_keeps_siblings():
    from deck import settings

    state = {}
    for child in ("a/one", "b/two", "a/one"):
        settings._group_session(state, {"parent": "a/main", "child": child})
    assert [f["tabs"] for f in state["tabfolders"]] == [["a/main", "a/one", "b/two"]]
