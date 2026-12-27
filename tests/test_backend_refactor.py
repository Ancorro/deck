import json
import subprocess
from pathlib import Path

import pytest

from deck.agents import bridges
from deck.api import terminal as terminal_api
from deck.bridge.bridge import Bridge
from deck.core import bundled, config, store
from deck.features import buttons, git, open_sessions, shelf, tmux

board = bundled.get("board").load("server")


def test_corrupt_store_raises_instead_of_wiping_items_or_shelf_files(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    shelf._store._cache.clear()
    board._store._cache.clear()
    buttons._CACHE.clear()

    files = shelf.files_dir()
    files.mkdir(parents=True, exist_ok=True)
    kept_file = files / "keepme1234"
    kept_file.write_bytes(b"precious PDF")
    shelf.path().write_text("{corrupt-json", encoding="utf-8")

    with pytest.raises(ValueError):
        shelf.delete("other-id", forever=True)
    assert kept_file.is_file()

    board.path().write_text("{corrupt-json", encoding="utf-8")
    with pytest.raises(ValueError):
        board.post({"kind": "note", "text": "hello"})

    config.buttons_path().write_text("{corrupt-json", encoding="utf-8")
    with pytest.raises(ValueError):
        buttons.upsert_button({"label": "Hi", "type": "shell", "text": "echo hi"})


def test_path_cache_tracks_stat_signature_and_bounds_entries(tmp_path):
    cache: store.PathCache[str] = store.PathCache(max_entries=2)
    reads = 0

    def loader(p: Path) -> str:
        nonlocal reads
        reads += 1
        return p.read_text(encoding="utf-8")

    f1, f2, f3 = tmp_path / "a.txt", tmp_path / "b.txt", tmp_path / "c.txt"
    f1.write_text("v1", encoding="utf-8")
    assert cache.get(f1, loader) == "v1"
    assert cache.get(f1, loader) == "v1"
    assert reads == 1

    f1.write_text("v2-longer", encoding="utf-8")
    assert cache.get(f1, loader) == "v2-longer"
    assert reads == 2

    f2.write_text("b", encoding="utf-8")
    f3.write_text("c", encoding="utf-8")
    cache.get(f2, loader)
    cache.get(f3, loader)
    assert cache.get(f1, loader) == "v2-longer"
    assert reads == 5


def test_boot_id_is_cached_and_tmux_capture_pane_skips_unchanged_activity(monkeypatch):
    b1 = open_sessions.boot_id()
    b2 = open_sessions.boot_id()
    assert b1 == b2

    calls: list[tuple[str, ...]] = []

    def fake_tmux(*args: str) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(["tmux", *args], 0, "hello line\n", "")

    monkeypatch.setattr(tmux, "run", fake_tmux)
    tmux._pane_cache.clear()
    assert tmux.pane_lines("deck-s1", 100, "0", "") == ["hello line"]
    assert tmux.pane_lines("deck-s1", 100, "0", "") == ["hello line"]
    assert len(calls) == 1
    assert tmux.pane_lines("deck-s1", 101, "0", "") == ["hello line"]
    assert len(calls) == 2


def test_git_discard_aborts_when_ls_files_fails_instead_of_unlinking_tracked_file(tmp_path, monkeypatch):
    env = {"GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@e", "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@e"}
    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    tracked = tmp_path / "important.py"
    tracked.write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "important.py"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, env={** __import__("os").environ, **env},
                   check=True, capture_output=True)
    tracked.write_text("x = 2\n", encoding="utf-8")

    orig_run = git.run_git

    def fail_ls_files(cwd: Path, args: list[str], **kw):
        if args and args[0] == "ls-files":
            if kw.get("check"):
                raise RuntimeError("index locked")
            return subprocess.CompletedProcess(["git", *args], 128, "", "index locked")
        return orig_run(cwd, args, **kw)

    monkeypatch.setattr(git, "run_git", fail_ls_files)
    with pytest.raises(RuntimeError, match="index locked"):
        git.discard(str(tmp_path), ["important.py"])
    assert tracked.is_file() and tracked.read_text(encoding="utf-8") == "x = 2\n"


def test_bridge_persists_command_pos_and_compact_replay_cache(tmp_path):
    in_file = tmp_path / "s1.in.jsonl"
    in_file.write_text(json.dumps({"t": "say", "text": "first"}) + "\n", encoding="utf-8")
    (tmp_path / "s1.state").write_text(json.dumps({"command_pos": 0, "swap_note": "Switched agent to Gemini"}),
                                       encoding="utf-8")
    b = Bridge(str(tmp_path), "s1")
    assert b.swap_note == "Switched agent to Gemini"
    gen = b.commands()
    cmd = next(gen)
    assert getattr(cmd, "text", "") == "first"
    saved = json.loads((tmp_path / "s1.state").read_text(encoding="utf-8"))
    assert saved["command_pos"] == in_file.stat().st_size

    log_path = tmp_path / "s1.jsonl"
    log_path.write_text(
        json.dumps({"t": "hello", "log": "L1"}) + "\n"
        + json.dumps({"t": "delta", "m": "m1", "kind": "text", "text": "a"}) + "\n"
        + json.dumps({"t": "msg", "m": "m1", "blocks": [{"kind": "text", "text": "ab"}]}) + "\n",
        encoding="utf-8",
    )
    pos1, _sig1, frame1 = terminal_api._read_initial_compact(log_path)
    pos2, _sig2, frame2 = terminal_api._read_initial_compact(log_path)
    assert pos1 == pos2 == log_path.stat().st_size
    assert frame1 == frame2 and '"sync"' in frame1


def test_windows_bridge_spawn_keeps_venv_python(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(bridges.sys, "platform", "win32")
    monkeypatch.setattr(bridges, "base_python", lambda: "/base/python.exe")
    seen: dict[str, object] = {}

    def fake_run(argv, **kw):
        seen["launcher"] = argv
        seen["payload"] = json.loads(kw["input"])
        return subprocess.CompletedProcess(argv, 0, "4242\n", "")

    monkeypatch.setattr(bridges.subprocess, "run", fake_run)
    venv_py = bridges.sys.executable
    pid = bridges.spawn("deck-gemini-test", [venv_py, "chat_bridge.py", "agy", str(tmp_path), "deck-gemini-test"],
                        str(tmp_path))
    assert pid == 4242
    assert seen["payload"]["argv"][0] == venv_py
