import pytest

from deck.agents import agent_catalog, agent_launch, agent_programs
from deck.bridge import adapter
from deck.bridge import main as bridge_main
from deck.bridge.protocol import Say
from deck.core import config
from deck.features import buttons, session_info, session_trash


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
    from deck.core import settings

    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "WINDOWS", False)
    monkeypatch.setattr(settings, "load_settings", lambda: {"model": {"opencode": "openai/gpt-5", "claude": "opus"}, "effort": {"claude": "max"}})
    for kind in ("opencode", "claude"):
        argv = agent_launch.build_argv({"id": "pipe", "label": "pipe", "type": kind, "cwd": str(tmp_path), "text": "", "clean": True, "session": f"deck-{kind}-1"})
        assert "--model" not in argv
        assert "--effort" not in argv
    argv_explicit = agent_launch.build_argv({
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
    assert spawned[-1][0][1] == "acp"

    b_cl = Bridge(str(tmp_path), "deck-cl-clean")
    b_cl.clean = True
    b_cl.custom_bin = "rv-claude"
    seen_envs = []
    monkeypatch.setattr(bridge_util, "popen", lambda argv, cwd, **kw: spawned.append((argv, cwd)) or seen_envs.append(kw.get("env")))
    c = bridge_claude.Claude(b_cl, [], False, str(tmp_path))
    assert spawned[-1][0][0] == "/usr/local/bin/claude-agent-acp"
    assert seen_envs[-1]["CLAUDE_CODE_EXECUTABLE"] == "/usr/local/bin/rv-claude"
    assert not c.yolo

    from deck.bridge import codex as bridge_codex
    b_cx = Bridge(str(tmp_path), "deck-cx-clean")
    b_cx.clean = True
    b_cx.custom_bin = "rv-codex"
    cx = bridge_codex.Codex(b_cx, [], False, str(tmp_path))
    assert spawned[-1][0][0] == "/usr/local/bin/codex-acp"
    assert seen_envs[-1]["CODEX_PATH"] == "/usr/local/bin/rv-codex"
    assert not cx.yolo
    b_oc.out.close()
    b_cl.out.close()
    b_cx.out.close()


@pytest.mark.asyncio
async def test_run_button_agent_override_resolves_bins(monkeypatch):
    from deck.api import sessions as api_sessions
    from deck.features import sessions as deck_sessions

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
        argv = agent_launch.build_argv(b)
        assert "--clean" in argv
        assert "--deck-context" not in argv
        assert "--append-system-prompt-file" not in argv
        assert "--mcp-config" not in argv
        assert not any(a.startswith("DECK_MCP_CONFIG=") for a in argv)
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
    argv = agent_launch.build_argv(b)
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


def test_wsl_main_sets_wslenv_for_deck_mcp_and_sampling(monkeypatch):
    captured = {}

    class FakeRes:
        returncode = 0

    def fake_run(argv, *, env):
        captured["argv"] = argv
        captured["env"] = env
        return FakeRes()

    monkeypatch.setenv("DECK_PORT", "9123")
    monkeypatch.setenv("DECK_HOST_NAME", "workstation")
    monkeypatch.setenv("DECK_SESSION_NAME", "deck-claude-1")
    monkeypatch.setenv("DECK_SAMPLING", r"C:\Users\alice\settings.json")
    monkeypatch.setenv("DECK_SECRET_OTHER", "drop-me")
    monkeypatch.setenv("WSLENV", "OLD_VAR/u")
    monkeypatch.delenv("DECK_BRIDGE_LOCK", raising=False)
    monkeypatch.setattr(bridge_main.subprocess, "run", fake_run)

    rc = bridge_main.wsl_main([r"C:\chat", "deck-claude-1", "~/proj", "--", "claude", "0", "", "--"])
    assert rc == 0
    env = captured["env"]
    assert "DECK_SECRET_OTHER" not in env
    wslenv = set(env["WSLENV"].split(":"))
    assert {"DECK_PORT/u", "DECK_HOST_NAME/u", "DECK_SESSION_NAME/u", "DECK_SAMPLING/pu"} <= wslenv
    assert "OLD_VAR/u" not in wslenv


def test_claude_custom_cmd_bin_and_config_dir_transcript(monkeypatch, tmp_path):
    from deck.bridge import claude as bridge_claude

    seen_envs = []
    monkeypatch.setattr(bridge_claude.Claude, "start", lambda self, argv, *, env=None: seen_envs.append(env))
    monkeypatch.setattr(bridge_claude.util, "resolve", lambda cmd: (
        ["node.exe", r"C:\npm\my-claude.js"] if cmd == "my-claude" else ["/usr/bin/claude-agent-acp"]
    ))
    monkeypatch.setattr(agent_programs, "find_binary", lambda cmd: r"C:\npm\my-claude.cmd" if cmd == "my-claude" else "")
    cfg_dir = tmp_path / "custom-claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg_dir))

    b = bridge_claude.Bridge(str(tmp_path), "s-cmd")
    b.custom_bin = "my-claude"
    c = bridge_claude.Claude(b, [], False, str(tmp_path))
    assert seen_envs[-1]["CLAUDE_CODE_EXECUTABLE"] == r"C:\npm\my-claude.cmd"

    c.session_id = "sid-123"
    tpath = cfg_dir / "projects" / bridge_claude.util.project_slug(str(tmp_path), "claude") / "sid-123.jsonl"
    tpath.parent.mkdir(parents=True, exist_ok=True)
    tpath.write_text("{}\n", encoding="utf-8")
    assert c._transcript_path() == tpath


def test_claude_prefers_newer_native_cli_over_bundled_acp_sdk(monkeypatch, tmp_path):
    from deck.bridge import claude as bridge_claude

    exe_name = "claude.exe" if bridge_claude.util.WINDOWS else "claude"
    native = tmp_path / "home" / ".local" / "bin" / exe_name
    native.parent.mkdir(parents=True)
    native.write_bytes(b"native")

    pkg = tmp_path / "npm" / "@agentclientprotocol" / "claude-agent-acp"
    entry = pkg / "dist" / "index.js"
    entry.parent.mkdir(parents=True)
    entry.write_text("", encoding="utf-8")
    (pkg / "package.json").write_text(
        '{"name": "@agentclientprotocol/claude-agent-acp", "minimumClaudeCodeVersion": "2.1.327"}',
        encoding="utf-8",
    )
    bundled = pkg / "node_modules" / "@anthropic-ai" / "claude-agent-sdk-test" / exe_name
    bundled.parent.mkdir(parents=True)
    bundled.write_bytes(b"bundled")

    seen_envs = []
    monkeypatch.setattr(bridge_claude.Claude, "start", lambda self, argv, *, env=None: seen_envs.append(env))
    monkeypatch.setattr(bridge_claude.util, "resolve", lambda cmd: ["node", str(entry)])
    monkeypatch.setattr(bridge_claude.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.delenv("CLAUDE_CODE_EXECUTABLE", raising=False)

    versions = {str(native): "2.1.354 (Claude Code)\n", str(bundled): "2.1.353 (Claude Code)\n"}
    monkeypatch.setattr(bridge_claude.util, "run_text", lambda argv, **kw: versions[argv[0]])

    b = bridge_claude.Bridge(str(tmp_path), "s-newer")
    bridge_claude.Claude(b, [], False, str(tmp_path))
    assert seen_envs[-1]["CLAUDE_CODE_EXECUTABLE"] == str(native)

    # Same or older native binary must not override the bundled SDK CLI.
    versions[str(native)] = "2.1.353 (Claude Code)\n"
    bridge_claude.Claude(bridge_claude.Bridge(str(tmp_path), "s-same"), [], False, str(tmp_path))
    assert "CLAUDE_CODE_EXECUTABLE" not in seen_envs[-1]

    versions[str(native)] = "2.1.351 (Claude Code)\n"
    bridge_claude.Claude(bridge_claude.Bridge(str(tmp_path), "s-older"), [], False, str(tmp_path))
    assert "CLAUDE_CODE_EXECUTABLE" not in seen_envs[-1]

    # Explicit CLAUDE_CODE_EXECUTABLE is preserved.
    versions[str(native)] = "2.1.354 (Claude Code)\n"
    monkeypatch.setenv("CLAUDE_CODE_EXECUTABLE", "/custom/claude")
    bridge_claude.Claude(bridge_claude.Bridge(str(tmp_path), "s-explicit"), [], False, str(tmp_path))
    assert seen_envs[-1]["CLAUDE_CODE_EXECUTABLE"] == "/custom/claude"

    # Shimmed acp_argv (e.g. secrets.py as claude-agent-acp) resolves via fallback entries.
    monkeypatch.delenv("CLAUDE_CODE_EXECUTABLE", raising=False)
    monkeypatch.setattr(bridge_claude.util, "resolve", lambda cmd: ["python", "secrets.py", "as", "claude-agent-acp"])
    monkeypatch.setattr(bridge_claude, "_fallback_acp_entries", lambda: [entry])
    bridge_claude.Claude(bridge_claude.Bridge(str(tmp_path), "s-shimmed"), [], False, str(tmp_path))
    assert seen_envs[-1]["CLAUDE_CODE_EXECUTABLE"] == str(native)


def test_opencode_rename_bridge_and_wsl_computer_mcp_filename(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "COMPUTER_FILE", tmp_path / "computer.json")
    (tmp_path / "computer.json").write_text('{"python": "python"}', encoding="utf-8")

    assert agent_catalog.SPECS["opencode"].rename == "bridge"
    native_path, _ = agent_launch.mcp_config_file(computer=True, wsl=False)
    wsl_path, _ = agent_launch.mcp_config_file(computer=True, wsl=True)
    assert native_path.name == "deck-computer-mcp.json"
    assert wsl_path.name == "deck-computer-mcp-wsl.json"
    assert native_path != wsl_path


def test_fork_preserves_parent_and_preferences(monkeypatch):
    from deck.features import session_fork, sessions

    source = {"resume": "parent", "name": "Original", "prefs": {"model": "m"}}
    monkeypatch.setattr(session_info, "resumable_chat", lambda _: (source, {"agent": "codex", "folder": "."}, {}))
    monkeypatch.setattr(session_info, "yolo", lambda _: False)
    monkeypatch.setattr(session_fork, "fork_codex", lambda parent, folder: parent + "-child")
    launched = {}
    monkeypatch.setattr(sessions, "start_run", lambda b, state: launched.update(state) or "new")
    assert session_trash.fork("old") == {"session": "new"}
    assert source["resume"] == "parent" and source["name"] == "Original"
    assert launched == {**source, "resume": "parent-child", "name": "Fork · Original"}


@pytest.mark.parametrize("kind", ["claude", "codex", "agy", "pi", "opencode"])
def test_a_role_reaches_every_agent_after_decks_own_context(monkeypatch, tmp_path, kind):
    monkeypatch.setattr(config, "DATA", tmp_path)
    agent_launch.build_argv({"type": kind, "text": "", "session": "deck-role", "system_prompt": "Audit only."})
    note = next(tmp_path.glob("deck-role-*context.md")).read_text(encoding="utf-8")
    assert note.startswith("You are running inside Deck") and note.rstrip().endswith("Audit only.")


def test_a_role_survives_a_restart_a_swap_and_the_archive(monkeypatch):
    from deck.features import sessions

    m = {"name": "s", "type": "claude", "system_prompt": "Audit only."}
    assert sessions._bridge_button(m, "claude", resume=True)["system_prompt"] == "Audit only."
    assert sessions._bridge_button(m, "codex", resume=False)["system_prompt"] == "Audit only."
    monkeypatch.setattr(session_info, "resumable_chat", lambda _: ({"resume": "c"}, {"agent": "claude", "folder": "."}, m))
    monkeypatch.setattr(session_info, "yolo", lambda _: False)
    launched = {}
    monkeypatch.setattr(sessions, "start_run", lambda b, state: launched.update(b) or "new")
    session_trash._launch(session_trash._snapshot("s"))
    assert launched["system_prompt"] == "Audit only."
