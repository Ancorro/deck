import gzip
import json
import os
import time
from pathlib import Path

import pytest

from deck.agents import agent_programs, bridges
from deck.bridge import codex as codex_mod
from deck.bridge import util as bridge_util
from deck.core import config, settings
from deck.features import buttons, sessions, tmux

if not os.environ.get("DECK_LIVE_TMUX"):
    raise RuntimeError("run it with `bash tests/run.sh live`: it needs its own tmux folder (DECK_LIVE_TMUX)")
os.environ["TMUX_TMPDIR"] = os.environ["DECK_LIVE_TMUX"]
TURN_TIMEOUT = float(os.environ.get("DECK_LIVE_TIMEOUT", "240"))
WORD = "pong"
LIVE_MODEL = {"claude": os.environ.get("DECK_LIVE_CLAUDE_MODEL", "haiku")}


def chosen() -> list[str]:
    want = [a for a in os.environ.get("DECK_LIVE_AGENTS", "").split(",") if a]
    found = agent_programs.agents_installed()
    return [a for a in (want or found) if a in found]


class Chat:
    def __init__(self, agent: str, cwd: str, first: str):
        tmux.start_server()
        defaults = json.loads(os.environ.get("DECK_LIVE_DEFAULT_MODELS", "{}"))
        if defaults:
            settings.save_settings({"model": defaults})
        key = buttons.clean_button({"label": f"live {agent}", "type": agent, "text": first, "cwd": cwd})
        if agent in LIVE_MODEL:
            key["model"] = LIVE_MODEL[agent]
        self.name = sessions.start_run(key)
        self.out = config.CHAT_DIR / f"{self.name}.jsonl"
        self.inp = config.CHAT_DIR / f"{self.name}.in.jsonl"
        self.state = config.CHAT_DIR / f"{self.name}.state"

    def events(self) -> list[dict]:
        try:
            lines = self.out.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
        return out

    def screen(self) -> str:
        return bridges.log_tail(self.name, 1500)

    def wait_for(self, done, timeout: float = TURN_TIMEOUT) -> list[dict]:
        end = time.time() + timeout
        while time.time() < end:
            ev = self.events()
            if done(ev):
                return ev
            if any(e.get("t") == "state" and e.get("s") == "failed" for e in ev) or ended_in_error(ev):
                break
            time.sleep(0.5)
        ev = self.events()
        notes = [e["text"] for e in ev if e.get("t") == "note"]
        pytest.fail(f"timed out or failed; notes: {notes}; last events: {ev[-6:]}; bridge log: {self.screen()}")

    def send(self, cmd: dict) -> None:
        with open(self.inp, "a", encoding="utf-8") as f:
            f.write(json.dumps(cmd) + "\n")

    def close(self) -> None:
        sessions.kill_session(self.name)


def ended_in_error(ev: list[dict]) -> bool:
    errs = [i for i, e in enumerate(ev) if e.get("t") == "note" and e.get("err")]
    return bool(errs) and any(e.get("t") == "state" and e.get("s") == "your_turn" for e in ev[errs[0]:])


def replied(ev: list[dict]) -> bool:
    said = [i for i, e in enumerate(ev) if e.get("t") == "msg" and any(
        WORD in str(b.get("text", "")).lower() for b in e.get("blocks") or [])]
    return bool(said) and any(e.get("t") == "state" and e.get("s") == "your_turn" for e in ev[said[0]:])


def _codex_rollout_cli_version(conv: str, timeout: float = 15.0) -> str:
    """Read session_meta.payload.cli_version from the Codex rollout file for `conv`."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    sessions_dir = home / "sessions"
    end = time.time() + timeout
    while time.time() < end:
        found = sorted(sessions_dir.glob(f"**/rollout-*{conv}.jsonl*"), key=lambda p: p.stat().st_mtime)
        for path in reversed(found):
            try:
                if path.suffix == ".gz":
                    with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
                        first = f.readline()
                elif path.suffix == ".jsonl":
                    with open(path, encoding="utf-8", errors="replace") as f:
                        first = f.readline()
                else:
                    continue
                meta = json.loads(first)
            except (OSError, ValueError):
                continue
            ver = str((meta.get("payload") or {}).get("cli_version") or "").strip()
            if ver:
                return ver
        time.sleep(0.25)
    return ""


@pytest.mark.parametrize("agent", chosen())
def test_agent_cli_turn_and_model_menu(agent, tmp_path):
    cwd = tmp_path / "work"
    cwd.mkdir()
    c = Chat(agent, str(cwd), f"Reply with only the word {WORD}. Do not use any tools.")
    try:
        ev = c.wait_for(replied)
        errors = [e["text"] for e in ev if e.get("t") == "note" and e.get("err")]
        assert not errors, errors
        assert any(e.get("t") == "user" for e in ev), "the message never showed as the user's"
        assert any(e.get("t") == "status" and e.get("parts") for e in ev), "no status bar (model) from the agent"
        default = json.loads(os.environ.get("DECK_LIVE_DEFAULT_MODELS", "{}")).get(agent)
        if default:
            assert any(default in " ".join(e.get("parts") or []) for e in ev if e.get("t") == "status"), ev
        assert json.loads(c.state.read_text(encoding="utf-8")).get("resume"), \
            "no conversation id saved: Restart could not continue it"
        if agent != "claude":
            c.send({"t": "menu", "text": "/model", "rid": "live-model"})
            ev = c.wait_for(lambda ev: any(e.get("t") == "menu" and e.get("rid") == "live-model" for e in ev), 90)
            menu = next(e for e in ev if e.get("t") == "menu" and e.get("rid") == "live-model")
            assert menu.get("options"), f"/model listed no models: {menu}"
            expected = os.environ.get("DECK_LIVE_EXPECT_MODEL", "")
            if agent == "codex" and expected:
                assert any(expected.lower() in option.lower() for option in menu["options"]), menu
        conv = json.loads(c.state.read_text(encoding="utf-8")).get("resume")
        if agent == "codex":
            rollout_ver_str = _codex_rollout_cli_version(conv)
            rollout_ver = bridge_util.parse_version(rollout_ver_str)
            expected_ver = bridge_util.cli_version(codex_mod.chat_codex_argv(), timeout=10)
            assert rollout_ver is not None, f"no cli_version in Codex rollout for {conv}"
            assert rollout_ver == expected_ver, f"Codex rollout ran {rollout_ver_str}, expected {expected_ver}"
            if native := agent_programs.find_binary("codex"):
                native_ver = bridge_util.cli_version(bridge_util.exe_argv(native), timeout=10)
                if native_ver is not None:
                    assert rollout_ver >= native_ver, \
                        f"Codex rollout ran {rollout_ver_str}, older than installed codex {native_ver}"
        sessions.restart_agent(c.name)
        assert bridges.alive(c.name) or bridges.starting(c.name)
        c.wait_for(lambda ev: any(e.get("t") == "state" and e.get("s") == "your_turn" for e in ev), 120)
        assert json.loads(c.state.read_text(encoding="utf-8")).get("resume") == conv, "Restart lost the conversation"
    finally:
        c.close()


@pytest.mark.skipif("agy" not in chosen(), reason="agy not installed or not chosen")
def test_agy_ask_mode_asks_before_a_tool(tmp_path):
    from pathlib import Path
    cfg = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
    if cfg.is_file():
        try:
            if json.loads(cfg.read_text(encoding="utf-8")).get("toolPermission") == "always-proceed":
                pytest.skip("agy user settings.json sets toolPermission=always-proceed")
        except (OSError, ValueError):
            pass
    cwd = tmp_path / "work"
    cwd.mkdir()
    c = Chat("agy", str(cwd), "Use your shell tool to run exactly: git --version . Report its output.")
    try:
        def card(ev):
            return any(e.get("t") == "ask" and ("Allow" in (e.get("options") or []) or "Allow tools" in json.dumps(e))
                       for e in ev)

        def ran(ev):
            out = [i for i, e in enumerate(ev) if e.get("t") == "tool_end" and "git version" in str(e.get("out"))]
            return bool(out) and any(e.get("t") == "state" and e.get("s") == "your_turn" for e in ev[out[0]:])
        ev = c.wait_for(lambda ev: card(ev) or ran(ev))
        assert card(ev) and not ran(ev), f"no approval card; the tool ran without asking: {ev[-6:]}"
    finally:
        c.close()


@pytest.mark.skipif("codex" not in chosen(), reason="codex not installed or not chosen")
def test_codex_workspace_write_mode_asks_before_escalating(tmp_path):
    cwd = tmp_path / "work"
    cwd.mkdir()
    outside = tmp_path / "outside.txt"
    c = Chat("codex", str(cwd), f"Reply with only the word {WORD}. Do not use any tools.")
    try:
        c.wait_for(replied)
        c.send({"t": "say", "text": "/mode workspace-write"})
        c.wait_for(lambda ev: any(e.get("t") == "status" and e.get("mode") == "workspace-write" for e in ev), 60)
        c.send({"t": "say", "text": f"Use your shell tool to run exactly: touch {outside} . "
                "It is outside the workspace, so request escalated permissions for it. Then report what happened."})

        def card(ev):
            return any(e.get("t") == "ask" for e in ev)
        ev = c.wait_for(lambda ev: card(ev) or outside.exists())
        assert card(ev) and not outside.exists(), f"no approval card; Codex wrote outside without asking: {ev[-6:]}"
    finally:
        c.close()
