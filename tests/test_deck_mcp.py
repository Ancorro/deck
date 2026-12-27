import io
import json
import subprocess
import sys

import pytest

from deck import deck_mcp as dm
from deck.agents import agent_launch


class FakeDeckClient(dm.DeckClient):
    def __init__(self, responses=None, *, session: str | None = "deck-s1", **kw):
        super().__init__(base_url="http://127.0.0.1:8787", session=session, host="box-a", retry_delay=0.0, **kw)
        self.calls = []
        self._responses = list(responses or [])

    def _request(self, method, path, body=None, *, timeout=dm.TIMEOUT):
        self.calls.append((method, path, body))
        self.timeouts = [*getattr(self, "timeouts", []), timeout]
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
        "workspace_repos", "workspace_sync", "custom_ui",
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
            "import runpy; m = runpy.run_path(r'" + str(agent_launch.DECK_MCP) + "'); "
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
    cli = FakeDeckClient([(200, '{"brain":true}'), (200, '{"session":"child"}'), (200, '{}')])
    args = {"agent": "agy", "text": "Investigate", "cwd": "/repo", "model": "gemini-4-neon-high",
            "label": "RoPE", "effort": "high", "worktree": True}
    result = json.loads(cli.call("session_launch", dict(args, host="box-b")))
    assert result == {"session": "child", "host": "box-b"}
    assert cli.calls == [
        ("GET", "/api/sessions/deck-s1/brain", None),
        ("POST", "/peer/box-b/api/agent", dict(args, background_launch=True, brain="inherit")),
        ("PUT", "/api/settings", {"group_session": {
            "parent": "box-a/deck-s1", "child": "box-b/child", "title": "RoPE",
        }}),
    ]


def test_launch_preserves_success_if_grouping_fails():
    cli = FakeDeckClient([(200, '{"brain":false}'), (200, '{"session":"child"}'), (400, 'full')])
    result = json.loads(cli.call("session_launch", {"agent": "agy", "text": "run"}))
    assert result["session"] == "child" and "warning" in result
    assert cli.calls[1][1] == "/api/agent" and "brain" not in cli.calls[1][2] and len(cli.calls) == 3
    for args in ({"text": " "}, {"host": "../bad"}):
        with pytest.raises(ValueError):
            cli.call("session_launch", dict({"agent": "agy", "text": "run"}, **args))
    assert len(cli.calls) == 3


def test_launch_continues_and_warns_when_the_brain_setting_is_unreadable():
    cli = FakeDeckClient([(404, "missing"), (200, '{"session":"child"}'), (200, '{}')])
    result = json.loads(cli.call("session_launch", {"agent": "agy", "text": "run"}))
    assert result["session"] == "child" and "brain" in result["warning"]
    assert "brain" not in cli.calls[1][2]


def test_launch_on_an_older_host_without_a_second_brain_starts_without_it():
    cli = FakeDeckClient([(200, '{"brain":true}'), (400, '{"error":"No second brain folder on b: set DECK_BRAIN"}'),
                          (200, '{"session":"child"}'), (200, '{}')])
    assert json.loads(cli.call("session_launch", {"agent": "agy", "text": "run", "host": "b"}))["session"] == "child"
    assert cli.calls[1][2]["brain"] == "inherit" and "brain" not in cli.calls[2][2]
    cli = FakeDeckClient([(200, '{"brain":true}'), (400, '{"error":"folder not found"}')])
    with pytest.raises(RuntimeError, match="folder not found"):
        cli.call("session_launch", {"agent": "agy", "text": "run"})
    assert len(cli.calls) == 2


def test_subagent_hook_passes_on_the_live_setting():
    from deck import subagent_context

    assert subagent_context.context(FakeDeckClient([(200, '{"brain":true,"subagent":"read it"}')])) == "read it"
    assert subagent_context.context(FakeDeckClient([(200, '{"brain":false}')])) == ""
    assert subagent_context.context(FakeDeckClient([(503, "down")])) == ""


def test_launch_group_keeps_siblings():
    from deck.core import settings

    state = {}
    for child in ("a/one", "b/two", "a/one"):
        settings._group_session(state, {"parent": "a/main", "child": child})
    assert [f["tabs"] for f in state["tabfolders"]] == [["a/main", "a/one", "b/two"]]


def test_agents_are_not_offered_the_tools_of_a_plugin_that_is_off():
    on = FakeDeckClient([(200, json.dumps({"plugins": [{"id": "board", "enabled": True}]}))])
    off = FakeDeckClient([(200, json.dumps({"plugins": [{"id": "board", "enabled": False}]}))])
    assert "board_post" in {t["name"] for t in dm.tools_list(on.plugins_off())}
    names = {t["name"] for t in dm.tools_list(off.plugins_off())}
    assert "shelf_read" in names and not names & {"board_post", "board_delete"}
    assert "board_post" not in dm.instructions(off.plugins_off())
    assert len(off.calls) == 1, "asked once for each chat"
    assert FakeDeckClient([(500, "oops")]).plugins_off() == set()


def test_session_launch_with_repo_uses_long_timeout():
    cli = FakeDeckClient([
        (200, json.dumps({"brain": False})),
        (200, json.dumps({"session": "deck-c1", "workspace": {"path": "/w/wt", "branch": "deck/1", "worktree": True}})),
        (200, json.dumps({"ok": True})),
    ])
    raw = cli.call("session_launch", {"agent": "claude", "text": "go", "repo": "Ancorro/demo", "branch": "main"})
    out = json.loads(raw)
    assert out["workspace"]["branch"] == "deck/1"
    assert cli.calls[1][2]["workspace"] == {"repo": "Ancorro/demo", "branch": "main", "worktree": True}
    assert cli.timeouts[1] >= 150.0


def test_workspace_repos_and_sync_tools():
    cli = FakeDeckClient([
        (200, json.dumps({
            "current": "spot-1",
            "hosts": [
                {"name": "spot-1", "current": True, "temp": True},
                {"name": "box-b", "url": "http://127.0.0.1:20353", "via": "iroh"},
            ],
        })),
        (200, json.dumps({
            "host": "box-b",
            "local": [{"name": "wt-a", "root": "~/p-worktrees/wt-a", "host": "", "worktree": True}],
        })),
        (200, json.dumps({
            "host": "spot-1",
            "local": [{"name": "local-s", "root": "~/work/s", "host": "WRONG"}],
            "github": [{"name": "Ancorro/demo", "remote": "https://github.com/Ancorro/demo.git"}],
        })),
        (200, json.dumps({"path": "/home/sfworker/work/.deck-worktrees/wt-a/sync-1", "branch": "deck/sync-1"})),
        (200, json.dumps({"path": "/home/sfworker/work/.deck-worktrees/demo/sync-2", "branch": "deck/sync-2"})),
    ])
    listed = json.loads(cli.call("workspace_repos", {"host": "all", "github": True}))
    assert listed["hosts"] == ["box-b", "spot-1"]
    assert cli.calls[1] == ("GET", "/peer/box-b/api/git/repos", None)
    assert cli.calls[2] == ("GET", "/api/git/repos?github=1", None)
    assert listed["local"][0]["host"] == "box-b"
    assert listed["local"][0]["root"] == "~/p-worktrees/wt-a"
    assert listed["local"][1]["host"] == "spot-1"
    assert listed["github"] == [{"name": "Ancorro/demo", "remote": "https://github.com/Ancorro/demo.git"}]

    synced = json.loads(cli.call("workspace_sync", {
        "source_host": "box-b",
        "root": "~/p-worktrees/wt-a",
        "session_hint": "prize",
    }))
    assert synced["branch"] == "deck/sync-1"
    assert cli.calls[3] == ("POST", "/peer/box-b/api/git/workspace/send", {
        "root": "~/p-worktrees/wt-a",
        "target_host": "box-a",
        "branch": "",
        "worktree": True,
        "include_uncommitted": True,
        "session_hint": "prize",
    })
    assert cli.timeouts[3] >= 150.0

    cloned = json.loads(cli.call("workspace_sync", {"repo": "Ancorro/demo", "branch": "main"}))
    assert cloned["branch"] == "deck/sync-2"
    assert cli.calls[4] == ("POST", "/api/git/workspace", {
        "repo": "Ancorro/demo",
        "branch": "main",
        "worktree": True,
        "session_hint": "",
    })
    with pytest.raises(ValueError, match="provide root"):
        cli.call("workspace_sync", {})


def test_workspace_repos_all_includes_current_host_when_omitted_from_hosts_list():
    cli = FakeDeckClient([
        (200, json.dumps({
            "current": "solo-host",
            "hosts": [{"name": "box-b", "url": "http://127.0.0.1:20353", "via": "iroh"}],
        })),
        (200, json.dumps({
            "host": "solo-host",
            "local": [{"name": "here", "root": "~/work/here", "host": ""}],
            "github": [{"name": "Ancorro/gh", "remote": "https://github.com/Ancorro/gh.git"}],
        })),
        (200, json.dumps({"host": "box-b", "local": []})),
    ])
    listed = json.loads(cli.call("workspace_repos", {"host": "all", "github": True}))
    assert listed["hosts"] == ["solo-host", "box-b"]
    assert cli.calls[1] == ("GET", "/api/git/repos?github=1", None)
    assert cli.calls[2] == ("GET", "/peer/box-b/api/git/repos", None)
    assert listed["local"][0]["host"] == "solo-host"
    assert listed["github"][0]["name"] == "Ancorro/gh"


def test_deck_mcp_validates_required_strings_and_adds_session_hints():
    cli = FakeDeckClient()
    for tool_name, bad_args, key in [
        ("shelf_pin", {}, "url"),
        ("shelf_pin", {"url": "   "}, "url"),
        ("shelf_link", {"path": 123}, "path"),
        ("set_project", {}, "folder"),
        ("session_read", {}, "name"),
        ("session_send", {"name": "s2"}, "text"),
        ("session_send", {"text": "hi"}, "name"),
        ("session_send", {"name": "s2", "text": "  "}, "text"),
    ]:
        with pytest.raises(ValueError, match=f"{tool_name}: '{key}' must be a non-empty string"):
            cli.call(tool_name, bad_args)
    assert cli.calls == []

    cli_404 = FakeDeckClient([(404, '{"error":"no session deck-gone"}')])
    with pytest.raises(RuntimeError, match="sessions_list"):
        cli_404.call("session_read", {"name": "deck-gone"})

    cli_409 = FakeDeckClient([(409, '{"error":"deck-child is waiting on the user\'s answer"}')])
    with pytest.raises(RuntimeError, match="paused on a user question"):
        cli_409.call("session_send", {"name": "deck-child", "text": "status?"})
