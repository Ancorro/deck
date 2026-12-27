import asyncio
import io
import json
import tarfile

import pytest

from deck.agents import agent_programs, chat_files
from deck.core import config, folders
from deck.features import session_info, session_move, session_trash, sessions, tmux


def chat(monkeypatch, tmp_path, kind, folder, state="your_turn"):
    monkeypatch.setattr(config, "HOME", tmp_path / "src")
    monkeypatch.setattr(config, "HOST_NAME", "pc-a")
    monkeypatch.setattr(session_info, "is_chat", lambda name: True)
    monkeypatch.setattr(session_info, "chat_state", lambda name: {"state": state, "resume": "conv-9", "prefs": {"model": "opus"}, "name": "Fix tabs"})
    monkeypatch.setattr(session_info, "session_meta", lambda name: {"agent": kind, "label": kind.title(), "folder": folder})
    monkeypatch.setattr(tmux, "run", lambda *a: type("R", (), {"stdout": "claude --dangerously-skip-permissions"})())


def arrive(monkeypatch, tmp_path, body, dirs=("work",)):
    dst = tmp_path / "dst"
    for f in dirs:
        (dst / f).mkdir(parents=True)
    monkeypatch.setattr(config, "HOME", dst)
    monkeypatch.setattr(config, "HOST_NAME", "pc-b")
    monkeypatch.setattr(folders, "default_folder", lambda: str(dst / "work"))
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


def test_codex_compressed_rollout_moves_as_is_and_prefers_plain_jsonl(tmp_path, monkeypatch):
    chat(monkeypatch, tmp_path, "codex", "~/work")
    day = tmp_path / "src" / ".codex" / "sessions" / "2026" / "05" / "10"
    day.mkdir(parents=True)
    zst_bytes = b"\x28\xb5\x2f\xfd\x00compressed"
    (day / "rollout-2026-05-10-conv-9.jsonl.zst").write_bytes(zst_bytes)
    dst, started, res = arrive(monkeypatch, tmp_path / "only_zst", session_move.pack("s")[1])
    placed = dst / ".codex" / "sessions" / "2026" / "05" / "10" / "rollout-2026-05-10-conv-9.jsonl.zst"
    assert placed.read_bytes() == zst_bytes and res["warning"] == ""
    assert started[0][1]["moved"] == {"id": "conv-9", "path": str(placed)}

    # When both plain and compressed rollouts exist, prefer the plain .jsonl even if .zst is newer.
    monkeypatch.setattr(config, "HOME", tmp_path / "src")
    newer_day = tmp_path / "src" / ".codex" / "sessions" / "2026" / "05" / "11"
    newer_day.mkdir(parents=True)
    (newer_day / "rollout-2026-05-11-conv-9.jsonl.zst").write_bytes(zst_bytes)
    (day / "rollout-2026-05-10-conv-9.jsonl").write_text("plain\n")
    files = chat_files.conversation_files("codex", "s", "conv-9")
    assert list(files) == ["2026/05/10/rollout-2026-05-10-conv-9.jsonl"]

    # receive() also prefers plain .jsonl when an archive contains both.
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in (
            ("item.json", json.dumps({"type": "codex", "folder": "~/work", "state": {"resume": "conv-9"}}).encode()),
            ("files/2026/05/10/rollout-2026-05-10-conv-9.jsonl.zst", zst_bytes),
            ("files/2026/05/10/rollout-2026-05-10-conv-9.jsonl", b"plain\n"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    dst2, started2, _ = arrive(monkeypatch, tmp_path / "both", buf.getvalue())
    plain = dst2 / ".codex" / "sessions" / "2026" / "05" / "10" / "rollout-2026-05-10-conv-9.jsonl"
    assert started2[0][1]["moved"] == {"id": "conv-9", "path": str(plain)}


def test_pi_session_file_is_refoldered_and_resumed_by_its_new_path(tmp_path, monkeypatch):
    chat(monkeypatch, tmp_path, "pi", "~/work")
    src = tmp_path / "src" / ".pi" / "agent" / "sessions" / "--w--" / "s1.jsonl"
    src.parent.mkdir(parents=True)
    src.write_text(json.dumps({"type": "session", "cwd": "/w"}) + "\nrest")
    monkeypatch.setattr(session_info, "chat_state", lambda name: {"state": "your_turn", "resume": str(src)})
    monkeypatch.delenv("PI_CODING_AGENT_DIR", raising=False)
    dst, started, res = arrive(monkeypatch, tmp_path, session_move.pack("s")[1])
    placed = dst / ".pi" / "agent" / "sessions" / config.project_slug(res["folder"], "pi") / "s1.jsonl"
    head, rest = placed.read_text().split("\n")
    assert json.loads(head) == {"type": "session", "cwd": res["folder"]} and rest == "rest"
    assert started[0][1]["resume"] == str(placed)


def test_opencode_export_is_imported_on_arrival(tmp_path, monkeypatch):

    monkeypatch.setattr(config, "CHAT_DIR", tmp_path / "chat")
    monkeypatch.setattr(agent_programs, "find_binary", lambda _cmd: "")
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
    from deck.agents import chat_files

    monkeypatch.setattr(config, "CHAT_DIR", tmp_path / "chat")
    chat(monkeypatch, tmp_path, "opencode", "~/work")
    monkeypatch.setattr(agent_programs, "find_binary", lambda cmd: "/usr/bin/opencode" if cmd == "opencode" else "")
    exported = []

    def fake_run(argv, **_kw):
        exported.append(argv)
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"info": {"id": "conv-9"}, "messages": []}), "stderr": ""})()

    monkeypatch.setattr(chat_files.subprocess, "run", fake_run)
    body = session_move.pack("s")[1]
    assert exported == [["/usr/bin/opencode", "export", "conv-9"]]
    imported = []
    monkeypatch.setattr(session_move, "import_opencode", lambda f, folder: imported.append((f, folder)))
    _dst, started, res = arrive(monkeypatch, tmp_path, body)
    assert imported == [(config.CHAT_DIR / "moved" / "conv-9.json", res["folder"])]
    assert started[0][1]["resume"] == "conv-9"


@pytest.mark.parametrize("here", [True, False])
def test_the_second_brain_follows_a_move_when_the_new_host_has_one(tmp_path, monkeypatch, here):
    folder = str(tmp_path / "src" / "work")
    chat(monkeypatch, tmp_path, "claude", folder)
    monkeypatch.setattr(sessions.bridges, "exists", lambda _n: True)
    monkeypatch.setattr(sessions.bridges, "meta", lambda _n: {"brain": True})
    conv = tmp_path / "conv-9.jsonl"
    conv.write_text("{}\n")
    monkeypatch.setattr(chat_files, "conversation_files", lambda *_a: {"conv-9.jsonl": conv})
    body = session_move.pack("s")[1]
    monkeypatch.setattr(config, "BRAIN", str(tmp_path) if here else "")
    _, started, _ = arrive(monkeypatch, tmp_path, body)
    assert started[0][0]["brain"] is here


def test_a_chats_role_follows_a_move(tmp_path, monkeypatch):
    chat(monkeypatch, tmp_path, "claude", str(tmp_path / "src" / "work"))
    monkeypatch.setattr(sessions.bridges, "exists", lambda _n: True)
    monkeypatch.setattr(sessions.bridges, "meta", lambda _n: {"system_prompt": "Audit only."})
    conv = tmp_path / "conv-9.jsonl"
    conv.write_text("{}\n")
    monkeypatch.setattr(chat_files, "conversation_files", lambda *_a: {"conv-9.jsonl": conv})
    _, started, _ = arrive(monkeypatch, tmp_path, session_move.pack("s")[1])
    assert started[0][0]["system_prompt"] == "Audit only."


def test_a_working_chat_is_archived_once_and_restored_with_its_note(tmp_path, monkeypatch):
    chat(monkeypatch, tmp_path, "claude", "/nowhere", state="working")
    proj = tmp_path / "src" / ".claude" / "projects" / "-w"
    proj.mkdir(parents=True)
    (proj / "conv-9.jsonl").write_text('{"a": 1}\n')
    _, first = session_move.pack("s", busy_ok=True)
    (proj / "conv-9.jsonl").write_text('{"a": 2}\n')
    _, second = session_move.pack("s", busy_ok=True)
    dst = tmp_path / "dst"
    (dst / "work").mkdir(parents=True)
    monkeypatch.setattr(config, "HOME", dst)
    monkeypatch.setattr(config, "DATA", dst / "data")
    monkeypatch.setattr(config, "HOST_NAME", "pc-b")
    monkeypatch.setattr(folders, "default_folder", lambda: str(dst / "work"))
    started = []
    monkeypatch.setattr(sessions, "start_run", lambda b, state=None: started.append((b, state)) or "deck-claude-2")
    session_move.archive(first)
    session_move.archive(second)
    [item] = session_trash.load()
    assert (item["title"], item["from"], item["host"]) == ("Fix tabs", "pc-a", "pc-b") and not started
    assert next(dst.glob(".claude/projects/*/conv-9.jsonl")).read_text() == '{"a": 2}\n'
    session_trash.restore(item["id"])
    b, state = started[0]
    assert state["resume"] == "conv-9" and "pc-a" in b["text"] and session_trash.load() == []


def test_only_a_temporary_host_sends_its_chats_to_the_archive(monkeypatch):
    monkeypatch.setattr(config, "TEMP", False)
    with pytest.raises(ValueError, match="temporary"):
        asyncio.run(session_move.archive_all())
