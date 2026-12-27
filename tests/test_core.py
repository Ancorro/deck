import json
from pathlib import Path

import pytest

from deck.agents import agent_context, agent_launch, agent_programs, model_prefs
from deck.core import config, folders, settings
from deck.features import buttons, session_info, sessions, tmux
from deck.hosts import host_list


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)


def test_retired_settings_are_silently_ignored_and_stripped():
    retired = {"look": "zine", "textterm": True, "pcsession2": "pc/s2", "pidurable": True,
               "crop": {"x": 1}, "chat": False, "openrouter": {"sort": "price"}}
    saved = settings.save_settings({**retired, "debug": True})
    assert saved["debug"] is True
    for k in retired:
        assert k not in saved
    config.settings_path().write_text(json.dumps({**retired, "alias": "MyDeck"}), encoding="utf-8")
    loaded = settings.settings()
    assert loaded["alias"] == "MyDeck"
    for k in retired:
        assert k not in loaded


def test_ui_size_is_a_clamped_percent_kept_apart_for_phones_and_pcs():
    assert settings.settings()["ui"] == settings.settings()["pcui"] == 100
    settings.save_settings({"pcui": 125})
    settings.save_settings({"ui": 500})
    assert (settings.settings()["ui"], settings.settings()["pcui"]) == (150, 125)
    with pytest.raises(ValueError):
        settings.save_settings({"ui": "big"})


def test_ui_text_is_a_clamped_percent_kept_apart_for_phones_and_pcs():
    assert settings.settings()["uitext"] == settings.settings()["pcuitext"] == 100
    settings.save_settings({"pcuitext": 125})
    settings.save_settings({"uitext": 10})
    assert (settings.settings()["uitext"], settings.settings()["pcuitext"]) == (75, 125)
    with pytest.raises(ValueError):
        settings.save_settings({"uitext": "big"})


def test_status_line_settings_validate_and_persist_empty_list():
    cur = settings.settings()
    assert cur["statusbar"] is True
    assert cur["statusitems"] == list(settings.STATUS_DEFAULTS)
    assert cur["statusfmt"] == ""
    settings.save_settings({"statusbar": False, "statusitems": ["model", "folder", "model"], "statusfmt": " {model} | {folder} "})
    cur = settings.settings()
    assert (cur["statusbar"], cur["statusitems"], cur["statusfmt"]) == (False, ["model", "folder"], "{model} | {folder}")
    settings.save_settings({"statusitems": []})
    assert settings.settings()["statusitems"] == []
    with pytest.raises(ValueError):
        settings.save_settings({"statusitems": ["bogus"]})


def test_host_names_and_colours_set_from_settings(monkeypatch, tmp_path):
    inv = tmp_path / "hosts.toml"
    inv.write_text('[hosts.pc]\ndeck_url = "http://pc"\naka = "desk"\n[hosts.vm]\ndeck_url = "http://vm"\n')
    monkeypatch.setattr(config, "INVENTORY", str(inv))
    monkeypatch.setattr(config, "HOST_NAME", "pc")
    settings.save_settings({"hostnames": {"vm": {"alias": " cloud ", "led": "#112233"}}})
    with pytest.raises(ValueError):
        settings.save_settings({"hostnames": {"vm": {"led": "red"}}})
    hosts = {h["name"]: h for h in host_list.hosts()["hosts"]}
    assert (hosts["vm"]["aka"], hosts["vm"]["led"]) == ("cloud", "#112233")
    assert hosts["pc"]["aka"] == "desk"
    assert settings.settings()["hostnames"] == {"vm": {"alias": "cloud", "led": "#112233"}}
    settings.save_settings({"hostnames": {"vm": {"alias": "", "led": ""}}})
    assert settings.settings()["hostnames"] == {}


def test_prompt_is_an_argument_not_script(monkeypatch):
    b = buttons.clean_button({"label": "x", "type": "claude", "text": 'say "hi"; rm -rf ~'})
    argv = agent_launch.build_argv({**b, "session": "s1"})
    assert str(agent_launch.CHAT_BRIDGE) in argv and 'say "hi"; rm -rf ~' in argv
    assert not any("exec claude" in a and 'say "hi"' in a for a in argv)
    context = "Deck preferences 'quoted' \\ paths\n" * 2000
    monkeypatch.setattr(agent_context, "deck_context", lambda _kind="": context)
    b.update(type="codex", chat=True, session="test")
    argv = agent_launch.build_argv(b)
    assert len(" ".join(argv)) < 4000
    from pathlib import Path
    assert Path(argv[argv.index("--deck-context") + 1]).name == "test-context.md"
    assert Path(argv[argv.index("--deck-context") + 1]).read_text(encoding="utf-8") == context + "\n"


def test_pairing_flow(monkeypatch):
    from deck.core import auth
    monkeypatch.delenv("DECK_AUTH", raising=False)
    assert auth.enforced()
    monkeypatch.setenv("DECK_AUTH", "true")
    assert auth.enforced()
    monkeypatch.setenv("DECK_AUTH", "auto")
    assert not auth.enforced()
    c = auth.new_code("host")
    token = auth.claim(c["code"], "Pixel")
    assert auth.device_for(token)["pending"] and not auth.enforced()
    with pytest.raises(ValueError):
        auth.claim(c["code"], "again")
    with pytest.raises(ValueError):
        auth.decide(c["code"], "someone-else", True)
    assert auth.pending(c["code"])["name"] == "Pixel"
    auth.decide(c["code"], "host", True)
    dev = auth.device_for(token)
    assert dev and not dev.get("pending") and auth.enforced()
    assert auth.device_for("wrong") is None
    c2 = auth.new_code(dev["id"])
    t2 = auth.claim(c2["code"], "Laptop")
    auth.decide(c2["code"], dev["id"], False)
    assert auth.device_for(t2) is None
    auth.remove(dev["id"])
    assert auth.devices() == [] and not auth.enforced()
    assert not auth.is_host("Bearer x")
    from deck.core import store
    key = "test-host-key"
    store.write_bytes(auth.host_key_path(), (key + "\n").encode("utf-8"), mode=0o600)
    assert auth.is_host(f"Bearer {key}") and not auth.is_host("Bearer nope")


def test_msys_command_quotes_every_argument():
    cmd = tmux.msys_command([r"C:\Program Files\Deck\tmux.exe", "a b", "it's", "", 'exec claude "$@"'])
    assert cmd == '''"C:\\Program Files\\Deck\\tmux.exe" 'a b' 'it'"'"'s' '' 'exec claude "$@"\''''


def test_send_input_text_is_literal(monkeypatch):
    sent = []
    monkeypatch.setattr(tmux, "run", lambda *a: sent.append(a[-2:]))
    sessions.send_input("x", "-h")
    sessions.send_input("x", "cd a;")
    assert sent == [("--", "-h"), ("--", r"cd a\;")]


def test_default_model_setting_is_a_launch_flag_and_validated():
    settings.save_settings({"model": {"claude": "opus"}})
    assert agent_launch.model_args("claude") == ["--model", "opus"]
    b = buttons.clean_button({"label": "x", "type": "claude", "text": "hi"})
    argv = agent_launch.build_argv(b)
    assert argv[argv.index("--model") + 1] == "opus"
    with pytest.raises(ValueError):
        settings.save_settings({"model": {"claude": "--bad flag"}})
    with pytest.raises(ValueError):
        settings.save_settings({"model": "opus"})
    settings.save_settings({"model": {"claude": ""}})
    assert agent_launch.model_args("claude") == [] and "--model" not in agent_launch.build_argv(b)
    assert not settings.settings().get("model")


def test_computer_sessions_have_their_own_default_model(monkeypatch):
    monkeypatch.setattr(agent_launch, "mcp_args", lambda *_a, **_kw: [])
    flag = lambda argv: argv[argv.index("--model") + 1] if "--model" in argv else None
    plain = buttons.clean_button({"label": "x", "type": "claude", "text": "hi"})
    computer = {**plain, "computer": True}
    settings.save_settings({"model": {"claude": "opus", "computer": "sonnet"}})
    assert flag(agent_launch.build_argv(computer)) == "sonnet"
    assert flag(agent_launch.build_argv(plain)) == "opus"
    assert flag(agent_launch.build_argv({**computer, "chat": True, "session": "s"})) == "sonnet"
    assert flag(agent_launch.build_argv({**computer, "model": "haiku"})) == "haiku"
    settings.save_settings({"model": {"computer": ""}})
    assert flag(agent_launch.build_argv(computer)) == "opus"
    with pytest.raises(ValueError):
        settings.save_settings({"model": {"computer": "--bad flag"}})
    settings.save_settings({"model": {"claude": ""}})


def test_bug_button_uses_default_agent_and_its_settings():
    settings.save_settings({"agent": "agy", "model": {"agy": "gemini-4-neon-high", "claude": "haiku"}, "effort": {"agy": "xhigh", "claude": "max"}})
    b = buttons.bug_button("  the Send button does nothing  ")
    assert b["type"] == "agy" and b["cwd"] == str(config.REPO) and b["yolo"] and "the Send button does nothing" in b["text"]
    assert "model" not in b and "effort" not in b
    argv = agent_launch.build_argv({**b, "chat": True, "session": "s"})
    assert argv[argv.index("--model") + 1] == "gemini-4-neon-xhigh"
    settings.save_settings({"agent": "claude"})
    b_claude = buttons.bug_button("fix layout")
    argv_c = agent_launch.build_argv({**b_claude, "chat": True, "session": "s2"})
    assert b_claude["type"] == "claude" and argv_c[argv_c.index("--model") + 1] == "haiku" and argv_c[argv_c.index("--effort") + 1] == "max"
    with pytest.raises(ValueError):
        buttons.bug_button(" ")


def test_reader_note_setting_defaults_on_and_saves_off():
    assert settings.settings()["readernote"] is True
    settings.save_settings({"readernote": 0})
    assert settings.settings()["readernote"] is False


def test_an_asking_script_key_gets_its_input_as_an_argument():
    b = buttons.clean_button({"label": "cu", "type": "shell", "text": 'desk-goal "$1" --act'})
    assert buttons.asks(b) and not buttons.asks({**b, "text": "ls"}) and not buttons.asks({**b, "type": "claude"})
    argv = agent_launch.build_argv({**b, **buttons.run_arg({"arg": 'open notes; rm -rf ~'})})
    assert argv == [config.BASH, "-lc", 'desk-goal "$1" --act', "deck", 'open notes; rm -rf ~']
    assert agent_launch.build_argv(b) == [config.BASH, "-lc", 'desk-goal "$1" --act'] and buttons.run_arg({"arg": " "}) == {}


def test_a_script_key_with_fields_gets_one_argument_per_field():
    b = buttons.clean_button({"label": "xv", "type": "shell", "text": "dl.sh", "fields": " Link , , Size in MB "})
    assert b["fields"] == ["Link", "Size in MB"] and buttons.asks(b)
    assert buttons.clean_button({**b, "type": "claude"})["fields"] == []
    assert buttons.asks({**b, "fields": [], "text": 'dl "$2"'})
    assert buttons.run_arg({"args": ["", "8", " "]}) == {"args": ["", "8"]} and buttons.run_arg({"args": [" "]}) == {}
    argv = agent_launch.build_argv({**b, **buttons.run_arg({"args": ["https://x.com/a/status/1", "8"]})})
    assert argv == [config.BASH, "-lc", "dl.sh", "deck", "https://x.com/a/status/1", "8"]


def test_saved_layouts_are_cleaned_and_capped():
    s = settings.save_settings({"layouts": [{"id": "a", "name": "  1 ", "layout": {"msgshut": 1, "padw": "300", "junk": 5}},
                                        {"name": "no id"}, "x"] + [{"id": str(i)} for i in range(20)]})
    assert s["layouts"][0] == {"id": "a", "name": "1", "layout": {"msgshut": True, "padw": 300}}
    assert len(s["layouts"]) == 10 and s["layouts"][1] == {"id": "0", "name": "Layout", "layout": {}}
    with pytest.raises(ValueError):
        settings.save_settings({"layouts": [{"id": "b", "layout": {"padw": "wide"}}]})
    assert not settings.save_settings({"layouts": []}).get("layouts")


def test_the_retired_margins_are_dropped():
    margins = {"padcw": 293, "feedcw": 372, "termw": 1662, "bpadcw": 1, "bfeedcw": 1, "btermw": 1, "full": True}
    s = settings.save_settings({"layout": {**margins, "msgshut": 1}})
    assert s["layout"] == {"msgshut": True}
    config.settings_path().write_text(json.dumps({"layout": {**margins, "nobottom": True},
                                                  "layouts": [{"id": "a", "name": "1", "layout": {**margins, "msgshut": True}}]}))
    s = settings.settings()
    assert s["layout"] == {"nobottom": True} and s["layouts"] == [{"id": "a", "name": "1", "layout": {"msgshut": True}}]
    assert "resize" not in s


def test_saved_layouts_keep_the_menu_sizes():
    s = settings.save_settings({"layouts": [{"id": "a", "name": "1", "layout": {"msgshut": 1},
                                             "sizes": {"pcui": "125", "pcuitext": 300, "pcfont": 15, "junk": 1}}]})
    assert s["layouts"][0]["sizes"] == {"pcui": 125, "pcuitext": 150, "pcfont": 15}
    with pytest.raises(ValueError):
        settings.save_settings({"layouts": [{"id": "b", "sizes": {"pcui": "big"}}]})


def test_retired_agentpick_is_dropped_and_agents_installed_lists_known_types(monkeypatch):
    agent_programs.clear_installed_cache()
    monkeypatch.setattr(agent_programs.shutil, "which", lambda cmd: "/bin/" + cmd if cmd in ("codex-acp", "pi") else None)
    monkeypatch.setattr(agent_programs, "agy_path", lambda: "")
    monkeypatch.setattr(config, "HOME", Path("/nonexistent-home"))
    monkeypatch.delenv("APPDATA", raising=False)
    assert agent_programs.agents_installed() == ["codex", "pi"]
    settings.save_settings({"agentpick": False, "agent": "codex"})
    assert "agentpick" not in settings.settings() and settings.settings()["agent"] == "codex"
    assert settings.settings()["modellast"] is False
    settings.save_settings({"modellast": True, "agentlast": True})
    assert settings.settings()["modellast"] is True and "agentlast" not in settings.settings()
    assert settings.settings()["agent"] == "codex"


def test_acp_binary_discovery_and_windows_cmd_paths(tmp_path, monkeypatch):
    agent_programs.clear_installed_cache()
    monkeypatch.setattr(agent_programs.shutil, "which", lambda cmd: "/bin/" + cmd if cmd in ("claude", "codex") else None)
    monkeypatch.setattr(agent_programs, "agy_path", lambda: "")
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "WINDOWS", False)
    assert agent_programs.find_binary("claude") == "/bin/claude"
    assert agent_programs.find_binary("codex") == "/bin/codex"
    assert agent_programs.agents_installed() == []

    npm_dir = tmp_path / "AppData" / "Roaming" / "npm"
    npm_dir.mkdir(parents=True)
    cl_cmd = npm_dir / "claude-agent-acp.cmd"
    cx_cmd = npm_dir / "codex-acp.cmd"
    cl_cmd.write_text("", encoding="utf-8")
    cx_cmd.write_text("", encoding="utf-8")
    agent_programs.clear_installed_cache()
    assert agent_programs.find_binary("claude-agent-acp") == str(cl_cmd)
    assert agent_programs.find_binary("codex-acp") == str(cx_cmd)
    assert agent_programs.agents_installed() == ["claude", "codex"]

    alt_npm = tmp_path / "custom-appdata" / "npm"
    alt_npm.mkdir(parents=True)
    alt_cmd = alt_npm / "codex-acp.cmd"
    alt_cmd.write_text("", encoding="utf-8")
    cx_cmd.unlink()
    monkeypatch.setattr(config, "WINDOWS", True)
    monkeypatch.setenv("APPDATA", str(tmp_path / "custom-appdata"))
    agent_programs.clear_installed_cache()
    assert agent_programs.find_binary("codex-acp") == str(alt_cmd)


def test_ensure_acp_adapters_and_windows_setup(tmp_path, monkeypatch):
    import subprocess
    from pathlib import Path

    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "WINDOWS", False)
    monkeypatch.setattr(agent_programs, "agy_path", lambda: "")
    agent_programs.clear_installed_cache()

    have = {"claude", "codex", "npm"}
    monkeypatch.setattr(agent_programs.shutil, "which", lambda cmd: f"/bin/{cmd}" if cmd in have else None)
    assert agent_programs.missing_acp_packages() == [
        ("claude-agent-acp", "@agentclientprotocol/claude-agent-acp"),
        ("codex-acp", "@agentclientprotocol/codex-acp"),
    ]

    calls = []

    def fake_run(cmd, **_kw):
        calls.append(cmd)
        if cmd[1:3] == ["prefix", "-g"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="/nonexistent-ro-prefix\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(agent_programs.subprocess, "run", fake_run)
    monkeypatch.setattr(agent_programs.os, "access", lambda *_a: False)
    assert agent_programs.ensure_acp_adapters() == ["claude-agent-acp", "codex-acp"]
    assert calls[1][:4] == ["/bin/npm", "install", "-g", "-s"]
    assert "--prefix" in calls[1] and str(tmp_path / ".local") in calls[1]
    assert "@agentclientprotocol/claude-agent-acp" in calls[1]
    assert "@agentclientprotocol/codex-acp" in calls[1]

    # When CLIs are absent, nothing is reported missing or installed.
    have.clear()
    have.add("npm")
    calls.clear()
    assert agent_programs.missing_acp_packages() == []
    assert agent_programs.ensure_acp_adapters() == []
    assert calls == []

    # When adapters already exist, default ensure_acp_adapters does nothing, while upgrade=True updates @latest.
    have.update({"claude", "claude-agent-acp", "codex", "codex-acp"})
    calls.clear()
    assert agent_programs.missing_acp_packages() == []
    assert agent_programs.ensure_acp_adapters() == []
    assert calls == []
    assert agent_programs.ensure_acp_adapters(upgrade=True, kinds=["codex"]) == ["codex-acp"]
    assert calls[1][:4] == ["/bin/npm", "install", "-g", "-s"]
    assert "@agentclientprotocol/codex-acp@latest" in calls[1]
    assert "@agentclientprotocol/claude-agent-acp@latest" not in calls[1]

    win_setup = (Path(__file__).resolve().parent.parent / "deploy" / "windows-setup.py").read_text(encoding="utf-8")
    assert "@agentclientprotocol/claude-agent-acp" in win_setup
    assert "@agentclientprotocol/codex-acp" in win_setup


def test_modellast_and_recent_models_sync_and_dedup():
    settings.save_settings({"modellast": True, "agent": "claude", "model": {"claude": "opus"}, "effort": {"agy": "medium"}})
    assert settings.settings()["recent_models"] == [{"p": "claude", "m": "opus"}]
    res = model_prefs.record_model_use("agy", "gemini-4-neon-medium")
    assert res["agent"] == "agy" and res["model"]["agy"] == "gemini-4-neon-medium"
    assert res["effort"]["agy"] == "medium"
    assert res["recent_models"][:2] == [{"p": "agy", "m": "gemini-4-neon-medium"}, {"p": "claude", "m": "opus"}]

    res = model_prefs.record_model_use("agy", "gemini-4-neon-xhigh")
    assert res["model"]["agy"] == "gemini-4-neon-xhigh" and res["effort"]["agy"] == "xhigh"
    assert res["recent_models"][:2] == [{"p": "agy", "m": "gemini-4-neon-xhigh"}, {"p": "claude", "m": "opus"}]

    res = model_prefs.record_model_use("claude", "sonnet", effort="high")
    assert res["agent"] == "claude" and res["model"]["claude"] == "sonnet" and res["effort"]["claude"] == "high"
    before_recent = list(res["recent_models"])
    res = model_prefs.record_model_use("claude", "", effort="xhigh")
    assert res["agent"] == "claude" and res["model"]["claude"] == "sonnet" and res["effort"]["claude"] == "xhigh"
    assert res["recent_models"] == before_recent

    res = model_prefs.record_model_use("pi")
    assert res["agent"] == "pi" and "pi" not in res["model"] and res["recent_models"] == before_recent

    settings.save_settings({"modellast": False, "agent": "claude"})
    assert model_prefs.record_model_use("pi")["agent"] == "claude"
    res = model_prefs.record_model_use("codex", "gpt-6-luna", effort="max")
    assert res["agent"] == "claude" and "codex" not in res["model"] and "codex" not in res["effort"]
    assert res["recent_models"][0] == {"p": "codex", "m": "gpt-6-luna"}


def test_workflow_agent_setting_validation_fallback_and_modellast_isolation():
    assert settings.settings()["workflow_agent"] == ""
    settings.save_settings({"agent": "agy", "workflow_agent": ""})
    assert model_prefs.workflow_agent() == "agy"

    settings.save_settings({"workflow_agent": "codex"})
    assert settings.settings()["workflow_agent"] == "codex"
    assert model_prefs.workflow_agent() == "codex"

    settings.save_settings({"modellast": True, "agent": "claude"})
    model_prefs.record_model_use("pi")
    assert settings.settings()["agent"] == "pi"
    assert settings.settings()["workflow_agent"] == "codex"
    assert model_prefs.workflow_agent() == "codex"

    with pytest.raises(ValueError, match="workflow_agent"):
        settings.save_settings({"workflow_agent": "not-an-agent"})

    settings.save_settings({"workflow_agent": ""})
    assert settings.settings()["workflow_agent"] == ""
    assert model_prefs.workflow_agent() == "pi"


def test_workflow_model_belongs_to_the_workflow_agent():
    with pytest.raises(ValueError, match="workflow_agent"):
        settings.save_settings({"workflow_agent": "", "workflow_model": "opus"})
    settings.save_settings({"workflow_agent": "agy", "workflow_model": "gemini-helium-high", "model": {"agy": "gemini-4-neon-medium"}})
    s = settings.settings()
    assert s["workflow_model"] == "gemini-helium-high" and s["model"]["agy"] == "gemini-4-neon-medium"
    settings.save_settings({"workflow_agent": "agy"})
    assert settings.settings()["workflow_model"] == "gemini-helium-high"
    settings.save_settings({"workflow_agent": "codex"})
    assert settings.settings()["workflow_model"] == ""
    with pytest.raises(ValueError, match="workflow_model"):
        settings.save_settings({"workflow_agent": "opencode", "workflow_model": "no-provider"})


def test_agy_explicit_model_keeps_its_effort_over_saved_default():
    settings.save_settings({"effort": {"agy": "medium"}})
    argv = agent_launch.build_argv({**buttons.new_agent_button("agy"), "chat": True, "session": "s-agy",
                              "model": "gemini-helium-xhigh"})
    assert argv[argv.index("--model") + 1] == "gemini-helium-xhigh"
    argv_eff = agent_launch.build_argv({**buttons.new_agent_button("agy"), "chat": True, "session": "s-agy2",
                                  "model": "gemini-helium-xhigh", "effort": "low"})
    assert argv_eff[argv_eff.index("--model") + 1] == "gemini-helium-low"


def test_computer_session_passes_desktop_mcp_to_all_agents(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "COMPUTER_FILE", str(tmp_path / "computer.json"))
    with pytest.raises(ValueError):
        agent_launch.build_argv({**buttons.new_agent_button("claude", computer=True), "chat": True, "session": "s"})
    assert agent_context.computer_config() is None
    (tmp_path / "computer.json").write_text('{"python": "/usr/bin/python3", "backend": "x11", "display": ":5"}')
    settings.save_settings({"model": {"computer": "sonnet", "codex": "gpt-test"}})

    b = buttons.new_agent_button("claude", computer=True)
    assert b["label"] == "Computer" and b["computer"]
    argv = agent_launch.build_argv({**b, "chat": True, "session": "s-claude"})
    mcps = json.loads((tmp_path / "deck-computer-mcp.json").read_text())["mcpServers"]
    assert argv[argv.index("--mcp-config") + 1] == (tmp_path / "deck-computer-mcp.json").as_posix()
    assert mcps["deck"]["args"][0].endswith("deck_mcp.py")
    assert mcps["computer"]["command"] == "/usr/bin/python3" and mcps["computer"]["args"][0].endswith("computer_mcp.py")
    plain_cl = agent_launch.build_argv({**buttons.new_agent_button("claude"), "chat": True, "session": "s0"})
    assert plain_cl[plain_cl.index("--mcp-config") + 1] == (tmp_path / "deck-mcp.json").as_posix()

    bc = buttons.new_agent_button("codex", computer=True)
    assert bc["label"] == "Computer (Codex)" and bc["computer"]
    argv_cx = agent_launch.build_argv({**bc, "chat": True, "session": "s-codex"})
    assert argv_cx[argv_cx.index("--mcp-config") + 1] == (tmp_path / "deck-computer-mcp.json").as_posix()
    assert argv_cx[argv_cx.index("--model") + 1] == "gpt-test"
    assert "Deck Computer session" in (tmp_path / "s-codex-context.md").read_text(encoding="utf-8")

    bo = buttons.new_agent_button("opencode", computer=True)
    argv_oc = agent_launch.build_argv({**bo, "chat": True, "session": "s-oc"})
    assert argv_oc[argv_oc.index("--mcp-config") + 1] == (tmp_path / "deck-computer-mcp.json").as_posix()

    bp = buttons.new_agent_button("pi", computer=True)
    argv_pi = agent_launch.build_argv({**bp, "chat": True, "session": "s-pi"})
    assert argv_pi[argv_pi.index("--mcp-config") + 1] == (tmp_path / "deck-computer-mcp.json").as_posix()
    assert str(agent_launch.PI_MCP) in argv_pi

    bk = buttons.new_agent_button("agy", computer=True)
    argv_k = agent_launch.build_argv({**bk, "chat": True, "session": "s-agy"})
    assert argv_k[argv_k.index("--mcp-config") + 1] == (tmp_path / "deck-computer-mcp.json").as_posix()


@pytest.mark.parametrize("kind,model", [("claude", "claude-custom-1"), ("codex", "gpt-test"),
    ("opencode", "openrouter/vendor/model"), ("pi", "provider/model"), ("agy", "gemini-test-high")])
def test_every_agent_default_merges_clears_and_launches(kind, model):
    settings.save_settings({"model": {"claude": "opus"}})
    saved = settings.save_settings({"model": {kind: model}})
    assert saved["model"][kind] == model
    assert agent_launch.model_args(kind) == ["--model", model]
    if kind != "claude":
        assert saved["model"]["claude"] == "opus"
    b = buttons.clean_button({"label": "test", "type": kind, "text": ""})
    argv = agent_launch.build_argv({**b, "chat": True, "session": "model-test"})
    assert argv[argv.index("--model") + 1] == model
    settings.save_settings({"model": {kind: ""}})
    assert agent_launch.model_args(kind) == []


@pytest.mark.parametrize("model", [None, [], {}, 3, "has space", "--flag", "a\n", "x" * 257])
def test_default_model_rejects_invalid_values(model):
    with pytest.raises(ValueError):
        settings.save_settings({"model": {"codex": model}})


def test_agy_model_and_effort_are_one_model_variant():
    settings.save_settings({"model": {"agy": "gemini-test-low"}, "effort": {"agy": "high"}})
    b = buttons.clean_button({"label": "test", "type": "agy", "text": ""})
    argv = agent_launch.build_argv({**b, "chat": True, "session": "s"})
    assert argv[argv.index("--model") + 1] == "gemini-test-high"
    assert "--effort" not in argv
    b_nosuffix = {**buttons.clean_button({"label": "test", "type": "agy", "text": ""}),
                  "model": "gemini-plain", "effort": "high"}
    argv2 = agent_launch.build_argv({**b_nosuffix, "chat": True, "session": "s2"})
    assert argv2[argv2.index("--model") + 1] == "gemini-plain"
    assert argv2[argv2.index("--effort") + 1] == "high"


def test_deck_context_skips_full_notes_when_native_infra_configured(tmp_path, monkeypatch):
    home, notes = tmp_path / "home", tmp_path / "infra"
    (notes / "hosts").mkdir(parents=True)
    (notes / "AGENTS.md").write_text("INFRA RULES BODY", encoding="utf-8")
    (notes / "hosts" / "pc.md").write_text("HOST BODY", encoding="utf-8")
    home.mkdir()
    monkeypatch.setattr(config, "HOME", home)
    monkeypatch.setattr(config, "NOTES", notes)
    monkeypatch.setattr(config, "HOST_NAME", "pc")
    ctx_plain = agent_context.deck_context("claude")
    assert "INFRA RULES BODY" in ctx_plain and "HOST BODY" in ctx_plain
    (home / ".claude").mkdir()
    (home / ".claude" / "CLAUDE.md").write_text("@../deck-notes/AGENTS.md\n", encoding="utf-8")
    ctx_native = agent_context.deck_context("claude")
    assert "follow its AGENTS.md" in ctx_native and "INFRA RULES BODY" not in ctx_native
    assert "INFRA RULES BODY" in agent_context.deck_context("pi")


def test_a_script_tab_shows_its_name_when_its_program_sets_no_title(monkeypatch):
    import platform
    from pathlib import Path

    home = str(Path.home()).replace("\\", "/")
    host = platform.node()
    assert session_info.pane_subtitle(host, home, "Claude token") == "Claude token"
    assert session_info.pane_subtitle("vim notes.md", home, "Claude token") == "vim notes.md"
    assert session_info.pane_subtitle(host, home) == "~"
    assert session_info.pane_subtitle(host, home + "/src/deck") == "~/src/deck"


def test_shelf_sweep_preserves_sitetmp_and_buttons_rejects_bad_id(tmp_path):
    from deck.features import shelf
    files = config.DATA / "shelf-files"
    files.mkdir(parents=True, exist_ok=True)
    stale = files / ".buttons.json.123.sitetmp"
    stale.write_bytes(b"tmp")
    shelf._sweep([])
    assert stale.exists()

    with pytest.raises(ValueError):
        buttons.clean_button({"id": "../evil", "label": "x", "type": "shell", "text": "echo hi"})


def test_settings_hosts_supports_more_than_fifteen_hosts(monkeypatch, tmp_path):
    inv = tmp_path / "inventory.toml"
    rows = "\n".join(f'[hosts.h{i}]\ndeck_url = "http://h{i}:8787"' for i in range(20))
    inv.write_text(rows + "\n", encoding="utf-8")
    monkeypatch.setattr(config, "INVENTORY", inv)
    monkeypatch.setattr(config, "HOST_NAME", "h0")
    got = host_list.hosts()["hosts"]
    assert len(got) == 20 and all(h["led"].startswith("#") for h in got)


def test_save_settings_rejects_booleans_and_non_finite_numbers():
    for bad in (
        {"font": True},
        {"ui": False},
        {"layout": {"padw": True}},
        {"sampling": {"plan": {"top_k": True}}},
        {"sampling": {"plan": {"temperature": float("nan")}}},
        {"sampling": {"plan": {"temperature": float("inf")}}},
    ):
        with pytest.raises(ValueError):
            settings.save_settings(bad)


def test_computer_mcp_clamps_wait_and_settle(monkeypatch):
    from deck import computer_mcp

    slept = []
    monkeypatch.setattr(computer_mcp, "X11", lambda cfg: object())
    monkeypatch.setattr(computer_mcp.time, "sleep", slept.append)
    comp = computer_mcp.Computer({"backend": "x11"})
    monkeypatch.setattr(comp, "shot", lambda note="": [{"type": "text", "text": note or "ok"}])

    comp.call("wait", {"seconds": -5})
    comp.after("did", {"settle": -2})
    assert slept == [0.0, 0.0]


def test_deck_context_points_to_deck_mcp_without_shell_templates(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "HOST_NAME", "pc-box")
    monkeypatch.setattr(config, "NOTES", tmp_path / "missing-notes")

    for win in (False, True):
        monkeypatch.setattr(config, "WINDOWS", win)
        for kind in ("", "agy", "codex", "claude", "pi", "opencode", "acp"):
            ctx = agent_context.deck_context(kind)
            assert "host pc-box" in ctx
            assert "`deck` MCP" in ctx
            assert "curl -s" not in ctx
            assert "irm -Method" not in ctx
            assert "ConvertTo-Json" not in ctx

    monkeypatch.setattr(config, "WINDOWS", True)
    b = buttons.clean_button({"label": "wsl-codex", "type": "codex", "text": "hi", "wsl": True})
    argv_wsl = agent_launch.build_argv({**b, "session": "deck-wsl-1"})
    assert argv_wsl[argv_wsl.index("--mcp-config") + 1].endswith("deck-mcp-wsl.json")


def test_model_levels_validation_merge_clear_and_resolve():
    assert settings.settings()["model_levels"] == {}
    assert model_prefs.resolve_model_level("weak") is None
    assert model_prefs.resolve_model_level("huge") is None

    saved = settings.save_settings({"model_levels": {
        "weak": {"agent": "claude", "model": "haiku"},
        "medium": {"agent": "codex", "model": "gpt-test", "effort": "medium"},
        "big": {"agent": "opencode", "model": "openrouter/vendor/model"},
    }})
    assert saved["model_levels"]["weak"] == {"agent": "claude", "model": "haiku"}
    assert saved["model_levels"]["medium"] == {"agent": "codex", "model": "gpt-test", "effort": "medium"}
    assert saved["model_levels"]["big"] == {"agent": "opencode", "model": "openrouter/vendor/model"}
    assert model_prefs.resolve_model_level("medium") == {"agent": "codex", "model": "gpt-test", "effort": "medium"}

    # Partial merge preserves untouched levels; None, {}, and blank agent/model remove entries.
    saved = settings.save_settings({"model_levels": {"weak": None}})
    assert "weak" not in saved["model_levels"] and "medium" in saved["model_levels"]
    saved = settings.save_settings({"model_levels": {"medium": {}}})
    assert "medium" not in saved["model_levels"] and "big" in saved["model_levels"]
    saved = settings.save_settings({"model_levels": {"big": {"agent": "", "model": ""}}})
    assert "model_levels" not in saved and settings.settings()["model_levels"] == {}

    # Agent with blank model is allowed (uses agent's own default model).
    saved = settings.save_settings({"model_levels": {"weak": {"agent": "claude", "model": ""}}})
    assert saved["model_levels"]["weak"] == {"agent": "claude"}
    assert model_prefs.resolve_model_level("weak") == {"agent": "claude"}
    settings.save_settings({"model_levels": {"weak": None}})

    bad_payloads = [
        "weak",
        {"huge": {"agent": "claude"}},
        {"weak": "claude"},
        {"weak": {"agent": "unknown"}},
        {"weak": {"agent": "", "model": "haiku"}},
        {"weak": {"agent": "claude", "model": "--bad flag"}},
        {"weak": {"agent": "claude", "model": 123}},
        {"weak": {"agent": "opencode", "model": "noslash"}},
        {"weak": {"agent": "opencode", "model": "openrouter/"}},
        {"weak": {"agent": "claude", "effort": "bogus"}},
        {"weak": {"agent": "opencode", "effort": "high"}},
    ]
    for bad in bad_payloads:
        with pytest.raises(ValueError):
            settings.save_settings({"model_levels": bad})


def test_buttons_model_level_and_model_fields():
    plain = buttons.clean_button({"label": "x", "type": "claude", "text": "hi"})
    assert "model_level" not in plain and "model" not in plain

    with_level = buttons.clean_button({"label": "w", "type": "claude", "text": "hi", "model_level": "big"})
    assert with_level["model_level"] == "big" and "model" not in with_level

    with_model = buttons.clean_button({"label": "m", "type": "claude", "text": "hi", "model": "opus"})
    assert with_model["model"] == "opus" and "model_level" not in with_model

    cleared = buttons.clean_button({"label": "c", "type": "claude", "text": "hi", "model_level": "", "model": ""})
    assert "model_level" not in cleared and "model" not in cleared

    shell = buttons.clean_button({"label": "s", "type": "shell", "text": "echo ok", "model_level": "big", "model": "opus"})
    assert "model_level" not in shell and "model" not in shell

    for bad in (
        {"label": "b1", "type": "claude", "text": "hi", "model_level": "huge"},
        {"label": "b2", "type": "claude", "text": "hi", "model_level": 42},
        {"label": "b3", "type": "claude", "text": "hi", "model": "--bad"},
        {"label": "b4", "type": "opencode", "text": "hi", "model": "noslash"},
    ):
        with pytest.raises(ValueError):
            buttons.clean_button(bad)


def test_resolve_cmd_shim_skips_node_exe_and_unwraps_python_shims(tmp_path, monkeypatch):
    from deck.bridge import util as bridge_util

    monkeypatch.setattr(bridge_util, "WINDOWS", True)
    npm_dir = tmp_path / "npm"
    js_target = npm_dir / "node_modules" / "@agentclientprotocol" / "claude-agent-acp" / "dist" / "index.js"
    js_target.parent.mkdir(parents=True)
    js_target.write_text("console.log('ok')\n", encoding="utf-8")
    cmd_file = npm_dir / "claude-agent-acp.cmd"
    cmd_file.write_text(
        '@ECHO off\nIF EXIST "%dp0%\\node.exe" (\n  SET "_prog=%dp0%\\node.exe"\n) ELSE (\n  SET "_prog=node"\n)\n'
        'endLocal & "%_prog%"  "%dp0%\\node_modules\\@agentclientprotocol\\claude-agent-acp\\dist\\index.js" %*\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(agent_programs, "find_binary", lambda _cmd: str(cmd_file))
    resolved = bridge_util.resolve("claude-agent-acp")
    assert len(resolved) == 2 and resolved[1] == str(js_target)

    shims = tmp_path / "bin" / "shims"
    shims.mkdir(parents=True)
    script = tmp_path / "bin" / "secrets.py"
    script.write_text("print('ok')\n", encoding="utf-8")
    py_shim = shims / "claude-agent-acp.cmd"
    py_shim.write_text('@echo off\npython "%~dp0..\\secrets.py" as claude-agent-acp %*\n', encoding="utf-8")
    monkeypatch.setattr(agent_programs, "find_binary", lambda _cmd: str(py_shim))
    resolved_py = bridge_util.resolve("claude-agent-acp")
    assert resolved_py[1:] == [str(script.resolve()), "as", "claude-agent-acp"]


def test_folders_includes_desktop_projects_and_skips_hidden_and_worktrees(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "WORK", str(tmp_path / "work"))
    (tmp_path / "work" / "alpha").mkdir(parents=True)
    (tmp_path / "work" / ".hidden").mkdir(parents=True)
    desk_proj = tmp_path / "Desktop" / "projects" / "my-app"
    desk_proj.mkdir(parents=True)
    (tmp_path / "Desktop" / "projects" / "my-app-worktrees").mkdir(parents=True)
    (tmp_path / "projects" / "side-app").mkdir(parents=True)
    res = folders.list_folders()
    assert config.shorten_home(desk_proj) in res["projects"]
    assert "~/projects/side-app" in res["projects"]
    assert "~/work/alpha" in res["projects"]
    assert all(not p.endswith((".hidden", "-worktrees")) for p in res["projects"])


def test_run_sh_live_group_includes_deck_runtime_deps():
    import re
    from pathlib import Path

    script = (Path(__file__).resolve().parent / "run.sh").read_text(encoding="utf-8")
    m = re.search(r'if \[ "\$group" = live \]; then(.*?)\nfi\b', script, re.S)
    assert m, "live group missing from tests/run.sh"
    uv_calls = re.findall(r'"\$uv" run[^\n]*', m.group(1))
    assert len(uv_calls) == 2, uv_calls
    for call in uv_calls:
        assert "--with aiohttp" in call and "--with qrcode" in call, call


def test_codex_efforts_support_current_levels_and_model_catalog(monkeypatch):
    from deck.agents import agent_catalog, agent_models

    assert agent_catalog.SPECS["codex"].efforts == ("low", "medium", "high", "xhigh", "max", "ultra", "persistent")

    catalog = [
        {
            "model": "gpt-6.3-astra",
            "displayName": "GPT-6.3-Astra",
            "supportedReasoningEfforts": [{"reasoningEffort": e} for e in
                                          ("low", "medium", "high", "xhigh", "max", "ultra", "persistent")],
        },
        {
            "model": "gpt-6-luna",
            "displayName": "GPT-6-Luna",
            "supportedReasoningEfforts": [{"reasoningEffort": e} for e in ("low", "medium", "high", "xhigh", "max")],
        },
    ]
    monkeypatch.setattr(agent_models, "load_model_cache", lambda: None)
    monkeypatch.setattr(agent_models, "model_cache", {"codex": (0.0, catalog, "home")})

    assert agent_models.allowed_efforts("codex", "gpt-6.3-astra") == (
        "low", "medium", "high", "xhigh", "max", "ultra", "persistent",
    )
    assert agent_models.allowed_efforts("codex", "gpt-6-luna") == ("low", "medium", "high", "xhigh", "max")

    for lvl in ("max", "ultra", "persistent"):
        saved = settings.save_settings({"effort": {"codex": lvl}})
        assert saved["effort"]["codex"] == lvl
        assert sessions._saved_effort({"effort": lvl}, "codex") == lvl
        assert sessions._saved_effort({"argv": ["bridge", "--", "--effort", lvl]}, "codex") == lvl
    with pytest.raises(ValueError):
        settings.save_settings({"effort": {"codex": "minimal"}})

    settings.save_settings({"model": {"codex": "gpt-6.3-astra"}, "effort": {"codex": "persistent"}})
    argv_astra = agent_launch.build_argv({"id": "c1", "type": "codex", "label": "Codex", "text": "hi"})
    assert argv_astra[argv_astra.index("--effort") + 1] == "persistent"
    argv_luna = agent_launch.build_argv({"id": "c2", "type": "codex", "label": "Codex", "text": "hi", "model": "gpt-6-luna"})
    assert "--effort" not in argv_luna

    saved_ml = settings.save_settings({"model_levels": {"big": {"agent": "codex", "model": "gpt-6.3-astra", "effort": "persistent"}}})
    assert saved_ml["model_levels"]["big"]["effort"] == "persistent"
    with pytest.raises(ValueError):
        settings.save_settings({"model_levels": {"weak": {"agent": "codex", "model": "gpt-6-luna", "effort": "persistent"}}})

    catalog.append({"model": "gpt-6.4-next", "displayName": "GPT-6.4-Next",
                    "supportedReasoningEfforts": [{"reasoningEffort": "turbo"}]})
    assert "turbo" in agent_models.allowed_efforts("codex")
    codex_spec = next(s for s in agent_models.client_specs() if s["id"] == "codex")
    assert "turbo" in codex_spec["effort"]
