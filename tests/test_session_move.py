import io
import json
import tarfile

import pytest

from deck import config, session_move, sessions, settings


def chat(monkeypatch, tmp_path, kind, folder, state="your_turn"):
    monkeypatch.setattr(config, "HOME", tmp_path / "src")
    monkeypatch.setattr(config, "HOST_NAME", "pc-a")
    monkeypatch.setattr(sessions, "is_chat", lambda name: True)
    monkeypatch.setattr(sessions, "chat_state", lambda name: {"state": state, "resume": "conv-9", "prefs": {"model": "opus"}, "name": "Fix tabs"})
    monkeypatch.setattr(sessions, "session_meta", lambda name: {"agent": kind, "label": kind.title(), "folder": folder})
    monkeypatch.setattr(sessions, "tmux", lambda *a: type("R", (), {"stdout": "claude --dangerously-skip-permissions"})())


def arrive(monkeypatch, tmp_path, body, folders=("work",)):
    dst = tmp_path / "dst"
    for f in folders:
        (dst / f).mkdir(parents=True)
    monkeypatch.setattr(config, "HOME", dst)
    monkeypatch.setattr(config, "HOST_NAME", "pc-b")
    monkeypatch.setattr(settings, "default_folder", lambda: str(dst / "work"))
    started = []
    monkeypatch.setattr(sessions, "start_run", lambda b, state=None: started.append((b, state)) or "deck-claude-2")
    return dst, started, session_move.receive(body)


def test_refuses_a_working_chat_and_bad_packages(tmp_path, monkeypatch):
    chat(monkeypatch, tmp_path, "claude", "/w", state="working")
    with pytest.raises(ValueError, match="finish"):
        session_move.pack("s")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in (("item.json", json.dumps({"type": "claude", "state": {"resume": "c1"}}).encode()),
                           ("files/../../evil.jsonl", b"x"), ("files/c1/../../c1.jsonl", b"x")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    with pytest.raises(ValueError, match="no conversation"):
        arrive(monkeypatch, tmp_path, buf.getvalue())
    assert not (tmp_path / "evil.jsonl").exists()
    with pytest.raises(ValueError):
        session_move.receive(b"not a tar")


def test_claude_moves_with_its_sidecar_into_the_new_folder(tmp_path, monkeypatch):
    chat(monkeypatch, tmp_path, "claude", "/nowhere")
    proj = tmp_path / "src" / ".claude" / "projects" / "-w"
    (proj / "conv-9" / "sub").mkdir(parents=True)
    (proj / "conv-9.jsonl").write_text('{"a": 1}\n')
    (proj / "conv-9" / "sub" / "t.txt").write_text("tool")
    item, body = session_move.pack("s")
    assert item["type"] == "claude" and item["yolo"] and item["state"]["resume"] == "conv-9"
    dst, started, res = arrive(monkeypatch, tmp_path, body)
    root = dst / ".claude" / "projects" / config.project_slug(res["folder"])
    assert (root / "conv-9.jsonl").read_text() == '{"a": 1}\n' and (root / "conv-9" / "sub" / "t.txt").read_text() == "tool"
    assert "isn't on pc-b" in res["warning"] and res["session"] == "deck-claude-2"
    b, state = started[0]
    assert b["type"] == "claude" and b["yolo"] and "moved from host pc-a to host pc-b" in b["text"]
    assert state == {"resume": "conv-9", "prefs": {"model": "opus"}, "name": "Fix tabs"}


def test_codex_rollout_keeps_its_dated_path_and_resumes_by_it(tmp_path, monkeypatch):
    chat(monkeypatch, tmp_path, "codex", "~/work")
    day = tmp_path / "src" / ".codex" / "sessions" / "2026" / "12" / "01"
    day.mkdir(parents=True)
    (day / "rollout-2026-12-01-conv-9.jsonl").write_text("r\n")
    dst, started, res = arrive(monkeypatch, tmp_path, session_move.pack("s")[1])
    placed = dst / ".codex" / "sessions" / "2026" / "12" / "01" / "rollout-2026-12-01-conv-9.jsonl"
    assert placed.read_text() == "r\n" and res["warning"] == ""
    assert started[0][1]["moved"] == {"id": "conv-9", "path": str(placed)}


def test_pi_session_file_is_refoldered_and_resumed_by_its_new_path(tmp_path, monkeypatch):
    chat(monkeypatch, tmp_path, "pi", "~/work")
    src = tmp_path / "src" / ".pi" / "agent" / "sessions" / "--w--" / "s1.jsonl"
    src.parent.mkdir(parents=True)
    src.write_text(json.dumps({"type": "session", "cwd": "/w"}) + "\nrest")
    monkeypatch.setattr(sessions, "chat_state", lambda name: {"state": "your_turn", "resume": str(src)})
    monkeypatch.delenv("PI_CODING_AGENT_DIR", raising=False)
    dst, started, res = arrive(monkeypatch, tmp_path, session_move.pack("s")[1])
    placed = dst / ".pi" / "agent" / "sessions" / config.project_slug(res["folder"], "pi") / "s1.jsonl"
    head, rest = placed.read_text().split("\n")
    assert json.loads(head) == {"type": "session", "cwd": res["folder"]} and rest == "rest"
    assert started[0][1]["resume"] == str(placed)


def test_opencode_export_is_imported_on_arrival(tmp_path, monkeypatch):
    from deck import agents

    monkeypatch.setattr(config, "CHAT_DIR", tmp_path / "chat")
    monkeypatch.setattr(agents, "find_binary", lambda _cmd: "")
    chat(monkeypatch, tmp_path, "opencode", "~/work")
    with pytest.raises(ValueError, match="hasn't saved"):
        session_move.pack("s")
    config.CHAT_DIR.mkdir(parents=True, exist_ok=True)
    (config.CHAT_DIR / "s.opencode.json").write_text(json.dumps({"info": {"id": "conv-9"}}))
    body = session_move.pack("s")[1]
    imported = []
    monkeypatch.setattr(session_move, "import_opencode", lambda f, folder: imported.append((f, folder)))
    _dst, started, res = arrive(monkeypatch, tmp_path, body)
    assert imported == [(config.CHAT_DIR / "moved" / "conv-9.json", res["folder"])]
    assert started[0][1]["resume"] == "conv-9"


def test_opencode_exports_on_demand_when_file_missing(tmp_path, monkeypatch):
    from deck import agents

    monkeypatch.setattr(config, "CHAT_DIR", tmp_path / "chat")
    chat(monkeypatch, tmp_path, "opencode", "~/work")
    monkeypatch.setattr(agents, "find_binary", lambda cmd: "/usr/bin/opencode" if cmd == "opencode" else "")
    exported = []

    def fake_run(argv, **_kw):
        exported.append(argv)
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"info": {"id": "conv-9"}, "messages": []}), "stderr": ""})()

    monkeypatch.setattr(agents.subprocess, "run", fake_run)
    body = session_move.pack("s")[1]
    assert exported == [["/usr/bin/opencode", "export", "conv-9"]]
    imported = []
    monkeypatch.setattr(session_move, "import_opencode", lambda f, folder: imported.append((f, folder)))
    _dst, started, res = arrive(monkeypatch, tmp_path, body)
    assert imported == [(config.CHAT_DIR / "moved" / "conv-9.json", res["folder"])]
    assert started[0][1]["resume"] == "conv-9"
