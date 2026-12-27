import json
import subprocess

from deck.agents import agent_catalog, agent_models
from deck.bridge.bridge import Bridge
from deck.bridge.claude import Claude


def _answer(rows):
    line = json.dumps({"type": "control_response", "response": {"subtype": "success", "response": {"models": rows}}})
    return lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=f'{{"type":"system"}}\n{line}\n', stderr="")


def test_claude_models_label_aliases_with_live_version_and_add_other_versions(monkeypatch):
    monkeypatch.setattr(agent_models.subprocess, "run", _answer([
        {"value": "default", "resolvedModel": "claude-sonnet-5-6"},
        {"value": "opus", "resolvedModel": "claude-opus-5-6"},
        {"value": "sonnet", "resolvedModel": "claude-sonnet-5-6"},
    ]))
    rows = agent_models.cli_models("claude", ["claude"])
    by_id = {r["model"]: r["displayName"] for r in rows}
    assert rows[0] == {"model": "opus", "displayName": "Opus 5.6"}
    assert "default" not in by_id and "claude-opus-5-6" not in by_id
    assert by_id["claude-opus-5-5"] == "Opus 5.5" and by_id["claude-haiku-4-5"] == "Haiku 4.5"
    assert len(rows) == len(by_id) == len(set(by_id.values()))


def test_claude_models_fall_back_when_the_cli_gives_no_answer(monkeypatch):
    def broken(*_a, **_k):
        raise OSError("no claude")

    monkeypatch.setattr(agent_models.subprocess, "run", broken)
    assert [r["model"] for r in agent_models.cli_models("claude", ["claude"])] == list(agent_catalog.CLAUDE_MODELS)


def test_claude_slash_model_sends_unlisted_version_and_reverts_when_refused(tmp_path, monkeypatch):
    b = Bridge(str(tmp_path), "cl-model")
    monkeypatch.setattr(Claude, "spawn", lambda self: None)
    c = Claude(b, [], False, str(tmp_path))
    sent = []
    c.send = sent.append
    c.ready, c.session_id, c.model = True, "s1", "opus"
    c.available_models = [("Opus 5.6", "opus")]
    c.config_options = {"model": {"id": "model", "currentValue": "opus"}}
    c.slash_model("claude-opus-5-5")
    assert sent[-1]["params"]["value"] == "claude-opus-5-5" and c.model == "claude-opus-5-5"
    c.event({"jsonrpc": "2.0", "id": sent[-1]["id"], "error": {"code": -32603, "message": "needs credits"}})
    assert c.model == "opus" and b.prefs["model"] == "opus"
    b.out.close()
