import json

import pytest

from deck import agents, buttons, config, sessions, settings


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
    # Explicitly clearing all items persists [] rather than reverting to defaults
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
    hosts = {h["name"]: h for h in settings.hosts()["hosts"]}
    assert (hosts["vm"]["aka"], hosts["vm"]["led"]) == ("cloud", "#112233")
    assert hosts["pc"]["aka"] == "desk"  # not set: the inventory's
    assert settings.settings()["hostnames"] == {"vm": {"alias": "cloud", "led": "#112233"}}
    settings.save_settings({"hostnames": {"vm": {"alias": "", "led": ""}}})  # both cleared: back to the inventory's
    assert settings.settings()["hostnames"] == {}


def test_prompt_is_an_argument_not_script(monkeypatch):
    b = buttons.clean_button({"label": "x", "type": "claude", "text": 'say "hi"; rm -rf ~'})
    argv = agents.build_argv({**b, "session": "s1"})
    assert str(agents.CHAT_BRIDGE) in argv and 'say "hi"; rm -rf ~' in argv
    assert not any("exec claude" in a and 'say "hi"' in a for a in argv)
    # Full preferences can exceed command/argv limits: Codex carries a per-session context path instead.
    context = "Deck preferences 'quoted' \\ paths\n" * 2000
    monkeypatch.setattr(agents, "deck_context", lambda _kind="": context)
    b.update(type="codex", chat=True, session="test")
    argv = agents.build_argv(b)
    assert len(" ".join(argv)) < 4000
    from pathlib import Path
    assert Path(argv[argv.index("--deck-context") + 1]).name == "test-context.md"
    assert Path(argv[argv.index("--deck-context") + 1]).read_text(encoding="utf-8") == context + "\n"


def test_pairing_flow(monkeypatch):
    from deck import auth
    monkeypatch.delenv("DECK_AUTH", raising=False)
    assert auth.enforced()  # default: paired devices only, even before the first
    monkeypatch.setenv("DECK_AUTH", "true")
    assert auth.enforced()  # an unknown value (a typo) keeps pairing on
    monkeypatch.setenv("DECK_AUTH", "auto")
    assert not auth.enforced()  # auto: open until the first device is approved
    c = auth.new_code("host")
    token = auth.claim(c["code"], "Pixel")
    assert auth.device_for(token)["pending"] and not auth.enforced()
    with pytest.raises(ValueError):
        auth.claim(c["code"], "again")  # one use
    with pytest.raises(ValueError):
        auth.decide(c["code"], "someone-else", True)  # only the code's maker approves
    assert auth.pending(c["code"])["name"] == "Pixel"
    auth.decide(c["code"], "host", True)
    dev = auth.device_for(token)
    assert dev and not dev.get("pending") and auth.enforced()
    assert auth.device_for("wrong") is None
    c2 = auth.new_code(dev["id"])
    t2 = auth.claim(c2["code"], "Laptop")
    auth.decide(c2["code"], dev["id"], False)  # refused = removed
    assert auth.device_for(t2) is None
    auth.remove(dev["id"])
    assert auth.devices() == [] and not auth.enforced()
    assert not auth.is_host("Bearer x")
    from deck import store
    key = "test-host-key"
    store.write_bytes(auth.host_key_path(), (key + "\n").encode("utf-8"), mode=0o600)
    assert auth.is_host(f"Bearer {key}") and not auth.is_host("Bearer nope")


def test_msys_command_quotes_every_argument():
    # MSYS's own command-line splitting: everything single-quoted, a ' itself as "'"; argv[0] in double quotes.
    cmd = sessions.msys_command([r"C:\Program Files\Deck\tmux.exe", "a b", "it's", "", 'exec claude "$@"'])
    assert cmd == '''"C:\\Program Files\\Deck\\tmux.exe" 'a b' 'it'"'"'s' '' 'exec claude "$@"\''''


def test_send_input_text_is_literal(monkeypatch):
    sent = []
    monkeypatch.setattr(sessions, "tmux", lambda *a: sent.append(a[-2:]))
    sessions.send_input("x", "-h")
    sessions.send_input("x", "cd a;")
    assert sent == [("--", "-h"), ("--", r"cd a\;")]  # tmux turns a trailing "\;" into ";"


def test_default_model_setting_is_a_launch_flag_and_validated():
    settings.save_settings({"model": {"claude": "opus"}})
    assert agents.model_args("claude") == ["--model", "opus"]
    b = buttons.clean_button({"label": "x", "type": "claude", "text": "hi"})
    argv = agents.build_argv(b)
    assert argv[argv.index("--model") + 1] == "opus"
    with pytest.raises(ValueError):
        settings.save_settings({"model": {"claude": "--bad flag"}})
    with pytest.raises(ValueError):
        settings.save_settings({"model": "opus"})
    settings.save_settings({"model": {"claude": ""}})  # Agent default again
    assert agents.model_args("claude") == [] and "--model" not in agents.build_argv(b)
    assert not settings.settings().get("model")


def test_computer_sessions_have_their_own_default_model(monkeypatch):
    """Settings → General → New sessions → Default model, its Computer row: a Computer session's model, also on Restart (which
    rebuilds the key without one); blank, it takes Claude's; plain Claude sessions keep Claude's."""
    monkeypatch.setattr(agents, "computer_args", lambda *_: [])  # no computer.json in the test's data folder
    flag = lambda argv: argv[argv.index("--model") + 1] if "--model" in argv else None
    plain = buttons.clean_button({"label": "x", "type": "claude", "text": "hi"})
    computer = {**plain, "computer": True}
    settings.save_settings({"model": {"claude": "opus", "computer": "sonnet"}})
    assert flag(agents.build_argv(computer)) == "sonnet"
    assert flag(agents.build_argv(plain)) == "opus"
    assert flag(agents.build_argv({**computer, "chat": True, "session": "s"})) == "sonnet"
    assert flag(agents.build_argv({**computer, "model": "haiku"})) == "haiku"  # a key's own model still wins
    settings.save_settings({"model": {"computer": ""}})  # blank: Claude's
    assert flag(agents.build_argv(computer)) == "opus"
    with pytest.raises(ValueError):
        settings.save_settings({"model": {"computer": "--bad flag"}})
    settings.save_settings({"model": {"claude": ""}})


def test_bug_button_uses_default_agent_and_its_settings():
    settings.save_settings({"agent": "agy", "model": {"agy": "gemini-4-neon-high", "claude": "haiku"}, "effort": {"agy": "xhigh", "claude": "max"}})
    b = buttons.bug_button("  the Send button does nothing  ")
    assert b["type"] == "agy" and b["cwd"] == str(config.REPO) and b["yolo"] and "the Send button does nothing" in b["text"]
    assert "repo-guard" not in b["text"] and "commit the fix locally" in b["text"]
    assert "model" not in b and "effort" not in b
    argv = agents.build_argv({**b, "chat": True, "session": "s"})
    assert argv[argv.index("--model") + 1] == "gemini-4-neon-xhigh"
    settings.save_settings({"agent": "claude"})
    b_claude = buttons.bug_button("fix layout")
    argv_c = agents.build_argv({**b_claude, "chat": True, "session": "s2"})
    assert b_claude["type"] == "claude" and argv_c[argv_c.index("--model") + 1] == "haiku" and argv_c[argv_c.index("--effort") + 1] == "max"
    with pytest.raises(ValueError):
        buttons.bug_button(" ")


def test_deck_pair_encodes_host_name_and_iroh_id(tmp_path, monkeypatch, capsys):
    from deck import auth

    iroh = tmp_path / "iroh.id"
    iroh.write_text("a" * 64 + "\n", encoding="utf-8")
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "IROH_ID", iroh)
    monkeypatch.setattr(config, "HOST_NAME", "my pc & desk")
    monkeypatch.setattr(auth, "_print_qr", lambda _link: None)
    monkeypatch.setattr(auth, "pending", lambda _code: {"id": "d1", "name": "Phone"})
    monkeypatch.setattr(auth, "decide", lambda _code, _by, _allow: None)
    monkeypatch.setattr("builtins.input", lambda _prompt: "y")

    assert auth.main(["https://deck.example.com"]) == 0
    out = capsys.readouterr().out
    assert "iroh=" + "a" * 64 in out
    assert "name=my%20pc%20%26%20desk" in out


def test_reader_note_setting_defaults_on_and_saves_off():
    assert settings.settings()["readernote"] is True
    settings.save_settings({"readernote": 0})
    assert settings.settings()["readernote"] is False


def test_an_asking_script_key_gets_its_input_as_an_argument():
    b = buttons.clean_button({"label": "cu", "type": "shell", "text": 'desk-goal "$1" --act'})
    assert buttons.asks(b) and not buttons.asks({**b, "text": "ls"}) and not buttons.asks({**b, "type": "claude"})
    argv = agents.build_argv({**b, **buttons.run_arg({"arg": 'open notes; rm -rf ~'})})
    assert argv == [config.BASH, "-lc", 'desk-goal "$1" --act', "deck", 'open notes; rm -rf ~']
    assert agents.build_argv(b) == [config.BASH, "-lc", 'desk-goal "$1" --act'] and buttons.run_arg({"arg": " "}) == {}


def test_a_script_key_with_fields_gets_one_argument_per_field():
    b = buttons.clean_button({"label": "xv", "type": "shell", "text": "dl.sh", "fields": " Link , , Size in MB "})
    assert b["fields"] == ["Link", "Size in MB"] and buttons.asks(b)
    assert buttons.clean_button({**b, "type": "claude"})["fields"] == []
    assert buttons.asks({**b, "fields": [], "text": 'dl "$2"'})
    # a blank middle box keeps its place; trailing blanks go
    assert buttons.run_arg({"args": ["", "8", " "]}) == {"args": ["", "8"]} and buttons.run_arg({"args": [" "]}) == {}
    argv = agents.build_argv({**b, **buttons.run_arg({"args": ["https://x.com/a/status/1", "8"]})})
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
    # the PC's side columns sit at the window's edges, with no margins (user 2026-11-21): their widths and Fullscreen go,
    # on save and from settings saved before
    margins = {"padcw": 293, "feedcw": 372, "termw": 1662, "bpadcw": 1, "bfeedcw": 1, "btermw": 1, "full": True}
    s = settings.save_settings({"layout": {**margins, "msgshut": 1}})
    assert s["layout"] == {"msgshut": True}
    config.settings_path().write_text(json.dumps({"layout": {**margins, "nobottom": True},
                                                  "layouts": [{"id": "a", "name": "1", "layout": {**margins, "msgshut": True}}]}))
    s = settings.settings()
    assert s["layout"] == {"nobottom": True} and s["layouts"] == [{"id": "a", "name": "1", "layout": {"msgshut": True}}]
    assert "resize" not in s


def test_saved_layouts_keep_the_menu_sizes():
    # the Layouts menu lists UI size, UI text and Text size: a saved layout keeps them too (bug report 2026-11-15)
    s = settings.save_settings({"layouts": [{"id": "a", "name": "1", "layout": {"msgshut": 1},
                                             "sizes": {"pcui": "125", "pcuitext": 300, "pcfont": 15, "junk": 1}}]})
    assert s["layouts"][0]["sizes"] == {"pcui": 125, "pcuitext": 150, "pcfont": 15}
    with pytest.raises(ValueError):
        settings.save_settings({"layouts": [{"id": "b", "sizes": {"pcui": "big"}}]})


def test_agentpick_setting_saves_and_agents_installed_lists_known_types(monkeypatch):
    monkeypatch.setattr(agents.shutil, "which", lambda cmd: "/bin/" + cmd if cmd in ("codex", "pi") else None)
    monkeypatch.setattr(agents, "agy_path", lambda: "")
    monkeypatch.setattr(config, "HOME", agents.Path("/nonexistent-home"))
    assert agents.agents_installed() == ["codex", "pi"]
    assert settings.settings()["agentpick"] is True
    settings.save_settings({"agentpick": False, "agent": "codex"})
    assert settings.settings()["agentpick"] is False and settings.settings()["agent"] == "codex"
    assert settings.settings()["agentlast"] is False  # Default agent "Last used" is off until chosen
    settings.save_settings({"agentlast": True})
    assert settings.settings()["agentlast"] is True and settings.settings()["agent"] == "codex"


def test_computer_session_passes_desktop_mcp_to_all_agents(tmp_path, monkeypatch):
    # Computer sessions pass deck/computer_mcp.py to every agent in Deck.
    monkeypatch.setattr(config, "COMPUTER_FILE", str(tmp_path / "computer.json"))
    with pytest.raises(ValueError):  # not set up here: no Computer sessions
        agents.build_argv({**buttons.new_agent_button("claude", computer=True), "chat": True, "session": "s"})
    assert agents.computer_config() is None
    (tmp_path / "computer.json").write_text('{"python": "/usr/bin/python3", "backend": "x11", "display": ":5"}')
    settings.save_settings({"model": {"computer": "sonnet", "codex": "gpt-test"}})

    # Claude
    b = buttons.new_agent_button("claude", computer=True)
    assert b["label"] == "Computer" and b["computer"]
    argv = agents.build_argv({**b, "chat": True, "session": "s-claude"})
    mcp = json.loads((tmp_path / "computer-mcp.json").read_text())["mcpServers"]["computer"]
    assert argv[argv.index("--mcp-config") + 1] == (tmp_path / "computer-mcp.json").as_posix()
    assert "--allowedTools=mcp__computer" in argv  # one argument: as two it would swallow the first message
    assert mcp["command"] == "/usr/bin/python3" and mcp["args"][0].endswith("computer_mcp.py")
    assert "--mcp-config" not in agents.build_argv({**buttons.new_agent_button("claude"), "chat": True, "session": "s0"})

    # Codex: -c mcp_servers.computer.* and uses its own Default model (not Claude's computer model)
    bc = buttons.new_agent_button("codex", computer=True)
    assert bc["label"] == "Computer (Codex)" and bc["computer"]
    argv_cx = agents.build_argv({**bc, "chat": True, "session": "s-codex"})
    assert 'mcp_servers.computer.command="/usr/bin/python3"' in argv_cx
    assert any(a.startswith("mcp_servers.computer.args=[") and "computer_mcp.py" in a for a in argv_cx)
    assert argv_cx[argv_cx.index("--model") + 1] == "gpt-test"
    assert "Deck Computer session" in (tmp_path / "s-codex-context.md").read_text(encoding="utf-8")

    # OpenCode: OPENCODE_CONFIG_CONTENT carries mcp.computer local server
    bo = buttons.new_agent_button("opencode", computer=True)
    argv_oc = agents.build_argv({**bo, "chat": True, "session": "s-oc"})
    oc_env = next(a for a in argv_oc if a.startswith("OPENCODE_CONFIG_CONTENT=")).split("=", 1)[1]
    oc_cfg = json.loads(oc_env)
    assert oc_cfg["mcp"]["computer"]["type"] == "local"
    assert oc_cfg["mcp"]["computer"]["command"][0] == "/usr/bin/python3"
    assert oc_cfg["mcp"]["computer"]["command"][1].endswith("computer_mcp.py")

    # Pi: DECK_COMPUTER_MCP env prefix + pi-computer.ts extension
    bp = buttons.new_agent_button("pi", computer=True)
    argv_pi = agents.build_argv({**bp, "chat": True, "session": "s-pi"})
    assert f"DECK_COMPUTER_MCP={(tmp_path / 'computer-mcp.json').as_posix()}" in argv_pi
    assert str(agents.PI_COMPUTER) in argv_pi

    # Gemini (agy): --computer-mcp <computer-mcp.json>
    bk = buttons.new_agent_button("agy", computer=True)
    argv_k = agents.build_argv({**bk, "chat": True, "session": "s-agy"})
    assert argv_k[argv_k.index("--computer-mcp") + 1] == (tmp_path / "computer-mcp.json").as_posix()


@pytest.mark.parametrize("kind,model", [("claude", "claude-custom-1"), ("codex", "gpt-test"),
    ("opencode", "openrouter/vendor/model"), ("pi", "provider/model"), ("agy", "gemini-test-high")])
def test_every_agent_default_merges_clears_and_launches(kind, model):
    settings.save_settings({"model": {"claude": "opus"}})
    saved = settings.save_settings({"model": {kind: model}})
    assert saved["model"][kind] == model
    assert agents.model_args(kind) == ["--model", model]
    if kind != "claude":
        assert saved["model"]["claude"] == "opus"
    b = buttons.clean_button({"label": "test", "type": kind, "text": ""})
    argv = agents.build_argv({**b, "chat": True, "session": "model-test"})
    assert argv[argv.index("--model") + 1] == model
    settings.save_settings({"model": {kind: ""}})
    assert agents.model_args(kind) == []


@pytest.mark.parametrize("model", [None, [], {}, 3, "has space", "--flag", "a\n", "x" * 257])
def test_default_model_rejects_invalid_values(model):
    with pytest.raises(ValueError):
        settings.save_settings({"model": {"codex": model}})



def test_agy_model_and_effort_are_one_model_variant():
    settings.save_settings({"model": {"agy": "gemini-test-low"}, "effort": {"agy": "high"}})
    b = buttons.clean_button({"label": "test", "type": "agy", "text": ""})
    argv = agents.build_argv({**b, "chat": True, "session": "s"})
    assert argv[argv.index("--model") + 1] == "gemini-test-high"
    assert "--effort" not in argv
    # When model ID has no effort suffix, keep --effort instead of dropping it.
    b_nosuffix = {**buttons.clean_button({"label": "test", "type": "agy", "text": ""}),
                  "model": "gemini-plain", "effort": "high"}
    argv2 = agents.build_argv({**b_nosuffix, "chat": True, "session": "s2"})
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
    # Without native rules, full text embeds.
    ctx_plain = agents.deck_context("claude")
    assert "INFRA RULES BODY" in ctx_plain and "HOST BODY" in ctx_plain
    # With native Claude rules referencing AGENTS.md, only NOTES_LINE is included.
    (home / ".claude").mkdir()
    (home / ".claude" / "CLAUDE.md").write_text("@../deck-notes/AGENTS.md\n", encoding="utf-8")
    ctx_native = agents.deck_context("claude")
    assert "follow its AGENTS.md" in ctx_native and "INFRA RULES BODY" not in ctx_native
    # Pi lacks native infra loader and still receives the full notes.
    assert "INFRA RULES BODY" in agents.deck_context("pi")


def test_a_script_tab_shows_its_name_when_its_program_sets_no_title(monkeypatch):
    """A script key's pane has only tmux's default title (the host name): its tab showed "~" (the folder) instead of
    the script's name (2026-11-08)."""
    import platform
    from pathlib import Path

    from deck import sessions
    home = str(Path.home()).replace("\\", "/")
    host = platform.node()
    assert sessions.pane_subtitle(host, home, "Claude token") == "Claude token"
    assert sessions.pane_subtitle("vim notes.md", home, "Claude token") == "vim notes.md"  # the program's own title wins
    assert sessions.pane_subtitle(host, home) == "~"  # terminals and agents keep the folder
    assert sessions.pane_subtitle(host, home + "/src/deck") == "~/src/deck"


def test_shelf_sweep_preserves_sitetmp_and_buttons_rejects_bad_id(tmp_path):
    from deck import shelf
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
    got = settings.hosts()["hosts"]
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


def test_deck_context_uses_powershell_on_windows_and_curl_on_posix(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "HOST_NAME", "pc-box")
    monkeypatch.setenv("DECK_PORT", "8787")
    monkeypatch.setattr(config, "NOTES", tmp_path / "missing-notes")

    monkeypatch.setattr(config, "WINDOWS", False)
    for kind in ("", "agy", "codex", "claude"):
        ctx = agents.deck_context(kind)
        assert "curl -s http://127.0.0.1:8787/api/agent/sessions/NAME/send" in ctx
        assert '"from": "pc-box/\'"$DECK_SESSION_NAME"\'"' in ctx
        assert "ConvertTo-Json" not in ctx

    monkeypatch.setattr(config, "WINDOWS", True)
    for kind in ("", "agy", "codex", "pi", "opencode", "acp"):
        ctx = agents.deck_context(kind)
        assert "irm -Method Post http://127.0.0.1:8787/api/agent/sessions/NAME/send" in ctx
        assert "irm -Method Put \"http://127.0.0.1:8787/api/sessions/$env:DECK_SESSION_NAME/project\"" in ctx
        assert "from=\"pc-box/$env:DECK_SESSION_NAME\"" in ctx
        assert "ConvertTo-Json -Compress" in ctx
        assert "@'" in ctx
        assert "curl -s" not in ctx
        assert "'\"$DECK_SESSION_NAME\"'" not in ctx

    # Claude Code on Windows runs its Bash tool in Git Bash, and WSL sessions run inside Linux bash.
    assert "curl -s http://127.0.0.1:8787/api/agent/sessions/NAME/send" in agents.deck_context("claude")
    assert "curl -s http://127.0.0.1:8787/api/agent/sessions/NAME/send" in agents.deck_context("codex", wsl=True)

    # build_argv forwards wsl=True so a WSL session on Windows receives POSIX curl commands in its context file.
    b = buttons.clean_button({"label": "wsl-codex", "type": "codex", "text": "hi", "wsl": True})
    agents.build_argv({**b, "session": "deck-wsl-1"})
    wsl_note = (config.DATA / "deck-wsl-1-context.md").read_text(encoding="utf-8")
    assert "curl -s http://127.0.0.1:8787/api/agent/sessions/NAME/send" in wsl_note
    b_win = buttons.clean_button({"label": "win-codex", "type": "codex", "text": "hi", "wsl": False})
    agents.build_argv({**b_win, "session": "deck-win-1"})
    win_note = (config.DATA / "deck-win-1-context.md").read_text(encoding="utf-8")
    assert "irm -Method Post http://127.0.0.1:8787/api/agent/sessions/NAME/send" in win_note


def test_model_levels_validation_merge_clear_and_resolve():
    assert settings.settings()["model_levels"] == {}
    assert settings.resolve_model_level("weak") is None
    assert settings.resolve_model_level("huge") is None

    saved = settings.save_settings({"model_levels": {
        "weak": {"agent": "claude", "model": "haiku"},
        "medium": {"agent": "codex", "model": "gpt-test", "effort": "medium"},
        "big": {"agent": "opencode", "model": "openrouter/vendor/model"},
    }})
    assert saved["model_levels"]["weak"] == {"agent": "claude", "model": "haiku"}
    assert saved["model_levels"]["medium"] == {"agent": "codex", "model": "gpt-test", "effort": "medium"}
    assert saved["model_levels"]["big"] == {"agent": "opencode", "model": "openrouter/vendor/model"}
    assert settings.resolve_model_level("medium") == {"agent": "codex", "model": "gpt-test", "effort": "medium"}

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
    assert settings.resolve_model_level("weak") == {"agent": "claude"}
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
