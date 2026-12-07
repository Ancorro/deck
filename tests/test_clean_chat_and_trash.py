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


def test_clean_button_rejects_bad_bin():
    with pytest.raises(ValueError, match="invalid bin"):
        buttons.clean_button({"label": "x", "type": "claude", "bin": "rv-claude; rm -rf /"})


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
