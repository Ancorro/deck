"""Regression tests for POST /api/agent settings_file & system_prompt and Agy CLI settings overlay."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from deck import agents, config
from deck.api import sessions as api_sessions
from deck.bridge import main as bridge_main
from deck.bridge.agy import Agy


def test_parse_bridge_flags_extracts_settings_file():
    clean, custom_bin, settings_file, rest = bridge_main._parse_bridge_flags(
        ["--clean", "--bin", "agy-dev", "--settings-file", "/tmp/perm.json", "--model", "gemini-3"]
    )
    assert clean is True
    assert custom_bin == "agy-dev"
    assert settings_file == "/tmp/perm.json"
    assert rest == ["--model", "gemini-3"]


def test_agy_cli_dir_args_merges_settings_file(tmp_path: Path):
    app_data = tmp_path / "antigravity-cli"
    app_data.mkdir()
    (app_data / "settings.json").write_text(
        json.dumps({"account": "keep-me", "permissions": {"defaultMode": "auto", "deny": ["base"]}}),
        encoding="utf-8",
    )
    overlay = tmp_path / "node.agy-settings.json"
    overlay.write_text(
        json.dumps({"permissions": {"defaultMode": "plan", "allow": ["read_file"]}}),
        encoding="utf-8",
    )

    fake = SimpleNamespace(
        APP_DATA=app_data,
        orch_planner="",
        orch_executor="",
        b=SimpleNamespace(session="deck-worker-1", settings_file=str(overlay)),
        _read_base_settings=lambda: json.loads((app_data / "settings.json").read_text(encoding="utf-8")),
        _deep_merge=Agy._deep_merge,
    )
    cli_args = Agy._cli_dir_args(fake)  # type: ignore[arg-type]
    assert cli_args == ["--cli_dir_name", "deck-deck-worker-1"]
    written = json.loads((app_data / "deck-deck-worker-1" / "settings.json").read_text(encoding="utf-8"))
    assert written["account"] == "keep-me"
    assert written["permissions"]["defaultMode"] == "plan"
    assert written["permissions"]["allow"] == ["read_file"]
    assert written["permissions"]["deny"] == ["base"]


def test_build_argv_includes_settings_file_and_system_prompt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    sf = tmp_path / "perm.json"
    sf.write_text('{"permissions": {}}', encoding="utf-8")
    b = {
        "type": "agy",
        "text": "hi",
        "session": "deck-test-1",
        "settings_file": str(sf),
        "system_prompt": "You are a read-only auditor.",
    }
    argv = agents.build_argv(b)
    assert "--settings-file" in argv
    assert argv[argv.index("--settings-file") + 1] == str(sf)
    assert "--deck-context" in argv
    ctx_path = Path(argv[argv.index("--deck-context") + 1])
    assert "You are a read-only auditor." in ctx_path.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_new_agent_rejects_missing_or_invalid_settings_file(tmp_path: Path):
    class FakeReq:
        def __init__(self, payload: dict):
            self._payload = payload
            self.app = {}

        async def json(self):
            return self._payload

        async def read(self):
            return json.dumps(self._payload).encode("utf-8")

    # Missing file
    res = await api_sessions.new_agent(FakeReq({"agent": "agy", "settings_file": str(tmp_path / "nope.json")}))  # type: ignore[arg-type]
    assert res.status == 400
    assert "settings_file not found" in res.text

    # Invalid JSON
    bad = tmp_path / "bad.json"
    bad.write_text("{not-json", encoding="utf-8")
    res2 = await api_sessions.new_agent(FakeReq({"agent": "agy", "settings_file": str(bad)}))  # type: ignore[arg-type]
    assert res2.status == 400
    assert "invalid settings_file JSON" in res2.text

    # Valid file passes settings_file and system_prompt into start_run
    good = tmp_path / "good.json"
    good.write_text('{"permissions": {"defaultMode": "plan"}}', encoding="utf-8")
    captured: dict = {}

    def fake_start_run(b):
        captured.update(b)
        return "deck-agy-test"

    with patch.object(api_sessions.sessions, "start_run", side_effect=fake_start_run), \
         patch.object(api_sessions, "poke"), \
         patch.object(api_sessions.sessions.bridges, "exists", return_value=False):
        res3 = await api_sessions.new_agent(FakeReq({  # type: ignore[arg-type]
            "agent": "agy",
            "cwd": str(tmp_path),
            "settings_file": str(good),
            "system_prompt": "Audit only.",
        }))
    assert res3.status == 200
    assert captured["settings_file"] == str(good.resolve())
    assert captured["system_prompt"] == "Audit only."
