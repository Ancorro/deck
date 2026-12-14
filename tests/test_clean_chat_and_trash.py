"""Tests for clean (no-harness) chat mode, WSL proxy argv, and session trash clear."""
import pytest

from deck import agents, buttons, config, session_trash
from deck.bridge import adapter
from deck.bridge import main as bridge_main
from deck.bridge.protocol import Say


def test_clean_button_preserves_clean_wsl_and_bin():
    b = buttons.clean_button({
        "id": "rv-task",
        "label": "rv-task",
        "type": "claude",
        "cwd": "~/projects/rv-tasks",
        "clean": True,
        "wsl": True,
        "bin": "rv-claude",
    })
    assert b["clean"] is True
    assert b["wsl"] is True
    assert b["bin"] == "rv-claude"


def test_clean_button_preserves_pick_agent_agents_and_bins():
    b = buttons.clean_button({
        "id": "clean-pipe",
        "label": "Clean pipe",
        "type": "opencode",
        "cwd": "~/projects/tasks",
        "clean": True,
        "wsl": True,
        "pick_agent": True,
        "agents": ["opencode", "claude", "agy", "opencode"],
        "bins": {"opencode": "rv-opencode", "claude": "rv-claude"},
    })
    assert b["pick_agent"] is True
    assert b["agents"] == ["opencode", "claude", "agy"]
    assert b["bins"] == {"opencode": "rv-opencode", "claude": "rv-claude"}
    assert buttons.resolve_bin(b, "opencode") == "rv-opencode"
    assert buttons.resolve_bin(b, "claude") == "rv-claude"
    assert buttons.resolve_bin(b, "agy") == ""


def test_clean_button_rejects_bad_bin_and_bins():
    with pytest.raises(ValueError, match="invalid bin"):
        buttons.clean_button({"label": "x", "type": "claude", "bin": "rv-claude; rm -rf /"})
    with pytest.raises(ValueError, match="invalid bin"):
        buttons.clean_button({"label": "x", "type": "opencode", "bins": {"opencode": "bad; cmd"}})
    with pytest.raises(ValueError, match="invalid agent"):
        buttons.clean_button({"label": "x", "type": "opencode", "agents": ["bogus"]})


def test_build_argv_clean_ignores_saved_deck_model_and_effort(monkeypatch, tmp_path):
    from deck import settings

    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "WINDOWS", False)
    monkeypatch.setattr(settings, "load_settings", lambda: {"model": {"opencode": "openai/gpt-5", "claude": "opus"}, "effort": {"claude": "max"}})
    for kind in ("opencode", "claude"):
        argv = agents.build_argv({"id": "pipe", "label": "pipe", "type": kind, "cwd": str(tmp_path), "text": "", "clean": True, "session": f"deck-{kind}-1"})
        assert "--model" not in argv
        assert "--effort" not in argv
    argv_explicit = agents.build_argv({
        "id": "pipe", "label": "pipe", "type": "claude", "cwd": str(tmp_path), "text": "",
        "clean": True, "model": "sonnet", "effort": "high", "session": "deck-claude-2",
    })
    assert "--model" in argv_explicit and argv_explicit[argv_explicit.index("--model") + 1] == "sonnet"
    assert "--effort" in argv_explicit and argv_explicit[argv_explicit.index("--effort") + 1] == "high"


def test_opencode_and_claude_clean_custom_bin_and_perm(monkeypatch, tmp_path):
    from deck.bridge import claude as bridge_claude
    from deck.bridge import opencode as bridge_opencode
    from deck.bridge import util as bridge_util
    from deck.bridge.bridge import Bridge

    resolved = []

    def fake_resolve(name):
        resolved.append(name)
        return [f"/usr/local/bin/{name}"]

    monkeypatch.setattr(bridge_util, "resolve", fake_resolve)
    spawned = []
    monkeypatch.setattr(bridge_util, "popen", lambda argv, cwd, **_kw: spawned.append((argv, cwd)))

    b_oc = Bridge(str(tmp_path), "deck-oc-clean")
    b_oc.clean = True
    b_oc.custom_bin = "rv-opencode"
    bridge_opencode.OpenCode(b_oc, [], False, str(tmp_path))
    assert resolved[-1] == "rv-opencode"
    assert spawned[-1][0][0] == "/usr/local/bin/rv-opencode"
    assert spawned[-1][0][1] == "serve"

    b_cl = Bridge(str(tmp_path), "deck-cl-clean")
    b_cl.clean = True
    b_cl.custom_bin = "rv-claude"
    c = bridge_claude.Claude(b_cl, [], False, str(tmp_path))
    assert c.argv[0] == "/usr/local/bin/rv-claude"
    assert "--permission-mode" not in c.argv
    assert "--dangerously-skip-permissions" not in c.argv


@pytest.mark.asyncio
async def test_run_button_agent_override_resolves_bins(monkeypatch):
    from deck import sessions as deck_sessions
    from deck.api import sessions as api_sessions

    saved = [{
        "id": "pipe", "label": "Pipe", "type": "opencode", "cwd": "~/projects/tasks",
        "text": "", "yolo": False, "host": "", "fields": [], "clean": True, "wsl": True,
        "pick_agent": True, "agents": ["opencode", "claude", "agy"],
        "bins": {"opencode": "rv-opencode", "claude": "rv-claude"},
    }]
    started = []
    monkeypatch.setattr(buttons, "load_buttons", lambda: saved)
    monkeypatch.setattr(deck_sessions, "start_run", lambda b: (started.append(b), "deck-pipe-1")[1])

    class FakeReq:
        can_read_body = True

        def __init__(self, body):
            self.match_info = {"id": "pipe"}
            self._body = body

        async def read(self):
            import json
            return json.dumps(self._body).encode()

    r1 = await api_sessions.run_button(FakeReq({"agent": "claude", "cwd": "~/projects/tasks/t1"}))
    assert r1.status == 200
    assert started[-1]["type"] == "claude"
    assert started[-1]["bin"] == "rv-claude"
    assert started[-1]["clean"] is True
    assert started[-1]["wsl"] is True

    r2 = await api_sessions.run_button(FakeReq({"agent": "agy", "cwd": "~/projects/tasks/t1"}))
    assert r2.status == 200
    assert started[-1]["type"] == "agy"
    assert "bin" not in started[-1]

    r3 = await api_sessions.run_button(FakeReq({"agent": "bogus"}))
    assert r3.status == 400


def test_build_argv_clean_omits_deck_context_and_env(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "WINDOWS", False)
    for kind in ("claude", "agy", "opencode", "codex", "pi"):
        b = {
            "id": "rv-task",
            "label": "rv-task",
            "type": kind,
            "cwd": str(tmp_path),
            "text": "",
            "clean": True,
            "session": f"deck-{kind}-1",
            **({"bin": "rv-claude"} if kind == "claude" else {}),
        }
        argv = agents.build_argv(b)
        assert "--clean" in argv
        assert "--deck-context" not in argv
        assert "--append-system-prompt-file" not in argv
        assert not any(a.startswith("OPENCODE_CONFIG_CONTENT=") for a in argv)
        assert not any(a.startswith("DECK_SAMPLING=") for a in argv)
        if kind == "claude":
            assert "--bin" in argv
            assert argv[argv.index("--bin") + 1] == "rv-claude"


def test_build_argv_wsl_on_windows_uses_wsl_proxy(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "CHAT_DIR", tmp_path / "chat")
    monkeypatch.setattr(config, "WINDOWS", True)
    b = {
        "id": "rv-task",
        "label": "rv-task",
        "type": "claude",
        "cwd": "~/projects/rv-tasks",
        "wsl_cwd": "~/projects/rv-tasks/soarm101",
        "text": "",
        "clean": True,
        "wsl": True,
        "bin": "rv-claude",
        "session": "deck-rv-task-1",
    }
    argv = agents.build_argv(b)
    assert argv[2] == "wsl"
    assert argv[5] == "~/projects/rv-tasks/soarm101"
    assert "--clean" in argv
    assert "--bin" in argv
    assert "rv-claude" in argv


def test_win_to_wsl_path():
    assert bridge_main._win_to_wsl(r"C:\Users\alice\.config\deck\chat") == "/mnt/c/Users/alice/.config/deck/chat"
    assert bridge_main._win_to_wsl("/home/alice/projects") == "/home/alice/projects"


def test_wsl_main_script_expands_tilde_without_bash_tilde_bug():
    import inspect

    src = inspect.getsource(bridge_main.wsl_main)
    assert '${dir#~/}' not in src
    assert '${dir#??}' in src


def test_clean_adapter_skips_timestamp_stamp():
    sent = []

    class DummyBridge:
        clean = True
        waiting = []

        def emit(self, _):
            pass

        def note(self, *_a, **_kw):
            pass

        def user(self, _):
            pass

        def state(self, _):
            pass

        def answered(self, _):
            pass

    class DummyAdapter(adapter.Adapter):
        def command(self, c):
            sent.append(c)

    a = DummyAdapter(DummyBridge(), [], False, ".")
    a.handle(Say("hello world", "workstation, PC browser"))
    assert sent and sent[0].text == "hello world"


def test_session_trash_clear(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA", tmp_path)
    p = tmp_path / "session-trash-local.json"
    p.write_text('[{"id":"a1","deleted":9999999999},{"id":"b2","deleted":9999999999}]', encoding="utf-8")
    assert len(session_trash.load()) == 2
    session_trash.clear()
    assert session_trash.load() == []


def test_agy_slash_model_splits_effort_suffix_and_exact_matches():
    from deck.bridge.agy import Agy

    picked = []
    efforts = []

    class FakeAgy(Agy):
        def __init__(self):
            self.available_models = [
                ("Gemini 4 Neon", "gemini-4-neon"),
                ("Orchestrator (Neon)", "gemini-pro-orchestrator-neon"),
                ("Orchestrator (Carbon)", "gemini-pro-orchestrator"),
                ("Orchestrator (Argon)", "gemini-pro-orchestrator-argon"),
            ]

        def set_model(self, m):
            picked.append(m)

        def set_effort(self, e):
            efforts.append(e)

        def pick(self, *_a, **_kw):
            raise AssertionError("should not fall back to pick()")

    a = FakeAgy()
    a.slash_model("gemini-4-neon-high")
    assert picked == ["gemini-4-neon"]
    assert efforts == ["high"]

    picked.clear()
    efforts.clear()
    a.slash_model("gemini-pro-orchestrator")
    assert picked == ["gemini-pro-orchestrator"]
    assert efforts == []
