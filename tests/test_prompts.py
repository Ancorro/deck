import subprocess
import sys

from deck import computer_mcp, deck_mcp
from deck.agents import agent_context, agent_launch
from deck.bridge import adapter
from deck.core import bundled, prompts
from deck.features import buttons, skills

EXPECTED = {
    "notes_header",
    "deck_mcp_instructions",
    "attach_note_tag",
    "deck_mcp_tools",
    "computer_mcp_tools",
    "btw_instruction",
    "brain_on",
    "brain_off",
    "brain_subagent",
    "computer_instructions",
    "computer_run_goal_missing",
    "builder_prompt",
    "bug_prompt", "ui_prompt",
    "move_prompt",
    "move_fallback",
    "shelf_name_prompt",
    "skills_conflict_prompt",
}


def test_system_prompt_and_instructions_are_separate_files():
    sys_text = prompts.SYSTEM_PROMPT_PATH.read_text(encoding="utf-8")
    assert not sys_text.startswith("## ")
    assert "You are running inside Deck" in prompts.prompt("deck_context")
    assert "{notes_path}" in prompts.prompt("deck_context")
    data = prompts.all_prompts()
    assert set(data) == EXPECTED
    assert all(v.strip() for v in data.values())


def test_prompt_templates_format_cleanly(tmp_path, monkeypatch):
    from deck.core import config

    assert "Deck" in agent_context.deck_context("claude")
    monkeypatch.setattr(config, "NOTES", tmp_path / "missing")
    assert "Machine facts and admin notes" not in agent_context.deck_context("claude")
    assert "side question (/btw)" in adapter.btw_prompt("what time is it?")
    assert "run_goal (not set up on this host)" in prompts.computer_instructions({})
    assert "run_goal and check" in prompts.computer_instructions({"goal": "true", "about": "desktop"})
    assert "board_post" in deck_mcp.instructions()
    deck_descs = prompts.tool_descriptions("deck_mcp_tools")
    for b in bundled.found():
        deck_descs |= prompts.described(prompts.parse((b.dir / "INSTRUCTIONS.md").read_text(encoding="utf-8"))["tools"])
    for t in deck_mcp.tools_list():
        assert t["description"] and t["description"] == deck_descs[t["name"]]
    comp_descs = prompts.tool_descriptions("computer_mcp_tools")
    for t in computer_mcp.tools_list({"goal": "true"}):
        assert t["description"] and t["description"] == comp_descs[t["name"]]
    assert prompts.prompt("attach_note_tag").startswith("attached note")
    assert "my key" in buttons.builder_button("my key")["text"]
    assert "broken tab" in buttons.bug_button("broken tab")["text"]
    fb = prompts.prompt("move_fallback").format(src="a", orig_folder="/x")
    moved = prompts.prompt("move_prompt").format(src="a", dst="b", when="now", folder="/y", fallback=" " + fb)
    assert "from host a to host b" in moved
    assert "FOLDER_BODY" in prompts.prompt("shelf_name_prompt").format(notes="FOLDER_BODY")
    assert "WHY" in prompts.prompt("skills_conflict_prompt").format(top="/repo", why="WHY")


def test_prompts_reload_on_file_change(tmp_path, monkeypatch):
    p = tmp_path / "INSTRUCTIONS.md"
    p.write_text("## alpha\nfirst\n", encoding="utf-8")
    sp = tmp_path / "SYSTEM_PROMPT.md"
    sp.write_text("sys one\n", encoding="utf-8")
    monkeypatch.setattr(prompts, "PROMPTS_PATH", p)
    monkeypatch.setattr(prompts, "SYSTEM_PROMPT_PATH", sp)
    monkeypatch.setattr(prompts, "_cache", None)
    monkeypatch.setattr(prompts, "_sys_cache", None)
    assert prompts.prompt("alpha") == "first"
    assert prompts.prompt("deck_context") == "sys one"
    p.write_text("## alpha\nsecond value\n", encoding="utf-8")
    sp.write_text("sys two!\n", encoding="utf-8")
    assert prompts.prompt("alpha") == "second value"
    assert prompts.prompt("deck_context") == "sys two!"


def test_computer_mcp_loads_prompt_standalone():
    out = subprocess.check_output(
        [sys.executable, "-c", (
            "import runpy; m = runpy.run_path(r'" + str(agent_launch.COMPUTER_MCP) + "'); "
            "print(m['_instructions']({'about': 'testbox'})); "
            "assert len(m['tools_list']({'goal': 'true'})) == 11; "
            "assert all(t['description'] for t in m['tools_list']({'goal': 'true'}))"
        )],
        text=True,
    )
    assert "testbox" in out


def test_deck_mcp_loads_prompt_and_tools_standalone():
    out = subprocess.check_output(
        [sys.executable, "-c", (
            "import runpy; m = runpy.run_path(r'" + str(agent_launch.DECK_MCP) + "'); "
            "print(m['instructions']()); "
            "assert len(m['tools_list']()) == 13; "
            "assert all(t['description'] for t in m['tools_list']())"
        )],
        text=True,
    )
    assert "board_post" in out


def test_skills_conflict_prompt_used(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(skills.sessions, "start_run", lambda b: seen.append(b["text"]) or "s1")
    skills._launch_resolver(tmp_path / "skills", "CONFLICT_MSG")
    assert len(seen) == 1
    assert "CONFLICT_MSG" in seen[0]
