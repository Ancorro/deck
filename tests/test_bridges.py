import json
import os
import subprocess
import sys
import time

import pytest

from deck.agents import agent_launch, bridges
from deck.bridge import util
from deck.core import config
from deck.features import open_sessions, session_info, session_restore, sessions, tmux

FAKE = r'''
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
from deck.bridge.main import hold_lock, write_exit
lock = hold_lock()
q = os.path.join(sys.argv[2], sys.argv[3] + ".in.jsonl")
while True:
    try:
        lines = open(q, encoding="utf-8").read().splitlines()
    except OSError:
        lines = []
    if any(json.loads(l).get("t") == "quit" for l in lines):
        write_exit(0)
        os._exit(0)
    time.sleep(0.05)
'''


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "CHAT_DIR", tmp_path / "chat")
    monkeypatch.setattr(tmux, "run", lambda *a: subprocess.CompletedProcess(a, 1, "", "no tmux"))


def fake_argv(tmp_path, name):
    script = tmp_path / "fake_bridge.py"
    script.write_text(FAKE, encoding="utf-8")
    return [sys.executable, str(script), str(config.REPO), str(config.CHAT_DIR), name]


def wait(cond, secs=10.0):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_a_detached_chat_is_listed_while_it_runs_and_gone_after_kill(tmp_path):
    name = "deck-chat-1"
    bridges.start(name, fake_argv(tmp_path, name), str(tmp_path), label="Claude", type="claude", yolo=True)
    assert wait(lambda: bridges.alive(name))
    row = next(s for s in session_info.list_sessions() if s["name"] == name)
    assert row["chat"] and row["running"] and row["type"] == "claude" and row["state"] == "your_turn"
    assert session_info.session_exists(name) and session_info.is_chat(name) and session_info.yolo(name)
    sessions.rename_session(name, "my chat")
    assert next(s for s in session_info.list_sessions() if s["name"] == name)["title"] == "my chat"
    sessions.kill_session(name)
    assert not bridges.alive(name) and not session_info.session_exists(name)
    assert all(s["name"] != name for s in session_info.list_sessions())


def test_a_bridge_outlives_the_process_that_started_it(tmp_path):
    name = "deck-chat-2"
    code = (f"import sys; sys.path.insert(0, {str(config.REPO)!r})\n"
            f"from deck.agents import bridges; from deck.core import config; from pathlib import Path\n"
            f"config.DATA = Path({str(tmp_path)!r}); config.CHAT_DIR = config.DATA / 'chat'\n"
            f"bridges.start({name!r}, {fake_argv(tmp_path, name)!r}, {str(tmp_path)!r}, type='claude')\n")
    subprocess.run([sys.executable, "-c", code], check=True, timeout=30)
    try:
        assert wait(lambda: bridges.alive(name))
        time.sleep(0.5)
        assert bridges.alive(name)
    finally:
        bridges.remove(name)
    assert not bridges.alive(name)


def test_a_bridge_that_ended_shows_its_exit_and_stays_till_cleared(tmp_path):
    name = "deck-chat-3"
    bridges.start(name, fake_argv(tmp_path, name), str(tmp_path), type="codex")
    assert wait(lambda: bridges.alive(name))
    bridges.chat_command(name, {"t": "quit"})
    assert wait(lambda: not bridges.alive(name))
    row = next(s for s in session_info.list_sessions() if s["name"] == name)
    assert not row["running"] and row["exit"] == 0 and row["state"] == "done"


def test_a_bridge_killed_without_a_word_is_failed(tmp_path):
    name = "deck-chat-4"
    (tmp_path / "bridges").mkdir()
    (tmp_path / "bridges" / f"{name}.json").write_text(json.dumps({"name": name, "type": "pi", "cwd": str(tmp_path)}))
    row = next(s for s in session_info.list_sessions() if s["name"] == name)
    assert not row["running"] and row["state"] == "failed"


def test_a_chat_command_line_has_no_tmux_or_msys_in_front_on_windows(monkeypatch):
    monkeypatch.setattr(config, "WINDOWS", True)
    argv = agent_launch.build_argv({"type": "claude", "text": "hi", "chat": True, "session": "s", "label": "c", "cwd": ""})
    assert argv[0] == sys.executable and config.BASH not in argv


def test_env_prefix_moves_into_the_environment():
    argv, env = bridges.split_env(["env", "A=1", 'B={"x": "C:\\\\y"}', "python", "-c", "x=1"])
    assert argv == ["python", "-c", "x=1"] and env == {"A": "1", "B": '{"x": "C:\\\\y"}'}


def test_a_bridge_gets_no_msys_or_tmux_variables(tmp_path, monkeypatch):
    monkeypatch.setenv("MSYS", "noglob")
    monkeypatch.setenv("TMUX", "/tmp/x,1,0")
    out = tmp_path / "env.json"
    code = f"import json, os; json.dump(dict(os.environ), open({str(out)!r}, 'w'))"
    bridges.start("deck-env", [sys.executable, "-c", code], str(tmp_path), type="claude")
    assert wait(lambda: out.exists() and out.stat().st_size > 0)
    time.sleep(0.2)
    env = json.loads(out.read_text())
    assert "MSYS" not in env and "TMUX" not in env
    assert env["DECK_SESSION_NAME"] == "deck-env" and env["DECK_SESSION"] == "1"


def test_the_bridge_drops_msys_that_importing_config_sets_again(tmp_path):
    out = tmp_path / "env.json"
    code = f"""
import json, os, sys
os.environ["MSYS"] = "noglob"  # as importing deck.config leaves it on Windows
from deck.bridge import main as m
class Stop(Exception): pass
def fake(b, args, resume, cwd):
    json.dump({{"MSYS": os.environ.get("MSYS")}}, open({str(out)!r}, "w"))
    raise Stop
m.ADAPTERS["claude"] = fake
try:
    m.main(["claude", {str(tmp_path)!r}, "deck-msys-test", "0", ""])
except Stop:
    pass
"""
    env = {k: v for k, v in os.environ.items() if k not in ("MSYS", "DECK_BRIDGE_LOCK")}
    r = subprocess.run([sys.executable, "-c", code], cwd=os.path.dirname(os.path.dirname(__file__)), env=env,
                       timeout=60, capture_output=True, text=True)
    assert out.exists(), r.stderr[-2000:]
    assert json.loads(out.read_text()) == {"MSYS": None}


@pytest.mark.parametrize("explicit", [False, True])
def test_agents_start_without_msys_set_after_the_bridge_started(tmp_path, monkeypatch, explicit):
    monkeypatch.setenv("MSYS", "noglob")
    env = dict(os.environ) if explicit else None
    p = util.popen([sys.executable, "-c", "import os; print(os.environ.get('MSYS'))"], str(tmp_path), env=env)
    out, _ = p.communicate(timeout=30)
    assert out.strip() == b"None"


def test_a_bridge_has_no_living_parent(tmp_path):
    name = "deck-chat-orphan"
    bridges.start(name, fake_argv(tmp_path, name), str(tmp_path), type="claude")
    try:
        assert wait(lambda: bridges.alive(name))
        pid = bridges.meta(name)["pid"]
        if config.WINDOWS:
            parent = windows_parent(pid)
            assert parent and not windows_running(parent), "its launcher is still running: a tree kill would reach it"
        else:
            ppid = int(subprocess.check_output(["ps", "-o", "ppid=", "-p", str(pid)], text=True).strip())
            assert ppid != os.getpid()
    finally:
        bridges.remove(name)


def windows_parent(pid: int) -> int:
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_char * 260)]
    k = ctypes.windll.kernel32
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k.CreateToolhelp32Snapshot(2, 0)
    e = Entry()
    e.dwSize = ctypes.sizeof(Entry)
    ok = k.Process32First(snap, ctypes.byref(e))
    try:
        while ok:
            if e.th32ProcessID == pid:
                return e.th32ParentProcessID
            ok = k.Process32Next(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)
    return 0


def windows_running(pid: int) -> bool:
    return f" {pid} " in subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout


def test_restart_agent_restarts_detached_chat_and_rejects_non_bridge(tmp_path, monkeypatch):
    name = "deck-chat-1"
    with pytest.raises(ValueError, match="not an agent session"):
        sessions.restart_agent(name)
    bridges.folder().mkdir(parents=True, exist_ok=True)
    bridges.store.write_json(bridges._path(name, ".json"), {
        "name": name, "type": "claude", "cwd": str(tmp_path), "yolo": True,
    }, indent=None)
    config.CHAT_DIR.mkdir(parents=True, exist_ok=True)
    (config.CHAT_DIR / f"{name}.state").write_text(json.dumps({"resume": "conv-1"}))
    stopped, spawned = [], []
    monkeypatch.setattr(bridges, "stop", lambda n: stopped.append(n))
    monkeypatch.setattr(bridges, "spawn", lambda n, argv, cwd: spawned.append((n, argv, cwd)) or 5678)
    sessions.restart_agent(name)
    assert stopped == [name] and len(spawned) == 1 and bridges.meta(name)["pid"] == 5678
    assert (config.CHAT_DIR / f"{name}.state").exists(), "Restart must keep the chat's files (its conversation id)"

def test_a_new_chat_is_not_failed_while_it_starts(tmp_path):
    name = "deck-starting"
    (tmp_path / "bridges").mkdir()
    (tmp_path / "bridges" / f"{name}.json").write_text(json.dumps({"name": name, "type": "pi", "created": int(time.time())}))
    row = next(s for s in session_info.list_sessions() if s["name"] == name)
    assert row["running"] and row["state"] != "failed"


def test_kill_right_after_start_waits_for_the_bridge(tmp_path):
    name = "deck-quick-kill"
    slow = tmp_path / "slow.py"
    slow.write_text("import time, runpy, sys; time.sleep(1.5); sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0])")
    bridges.start(name, [sys.executable, str(slow), *fake_argv(tmp_path, name)[1:]], str(tmp_path), type="claude")
    assert not bridges.alive(name)
    sessions.kill_session(name)
    time.sleep(2.5)
    assert not bridges.alive(name) and not session_info.session_exists(name)
    assert all(s["name"] != name for s in session_info.list_sessions())


def test_the_trash_is_this_hosts_own(tmp_path, monkeypatch):
    from deck.features import session_trash
    from deck.hosts import site
    monkeypatch.setattr(config, "HOST_NAME", "here")
    assert not site._shared("session-trash-local.json")
    name = "deck-trash"
    (tmp_path / "bridges").mkdir()
    (tmp_path / "bridges" / f"{name}.json").write_text(json.dumps({"name": name, "type": "claude", "cwd": str(tmp_path)}))
    config.CHAT_DIR.mkdir()
    (config.CHAT_DIR / f"{name}.state").write_text(json.dumps({"resume": "conv"}))
    kept = session_trash.keep(name)
    assert kept["host"] == "here"
    assert [x["id"] for x in session_trash.load()] == [kept["id"]]


def test_background_swap_returns_immediately_and_preserves_mid_swap_messages(tmp_path, monkeypatch):
    import threading

    from deck.bridge.bridge import Bridge

    name = "deck-swap-bg"
    bridges.folder().mkdir(parents=True, exist_ok=True)
    bridges.store.write_json(bridges._path(name, ".json"), {
        "name": name, "type": "claude", "cwd": str(tmp_path), "yolo": True, "pid": 1111,
    }, indent=None)
    config.CHAT_DIR.mkdir(parents=True, exist_ok=True)
    (config.CHAT_DIR / f"{name}.state").write_text(json.dumps({"state": "working", "resume": "old-conv"}))
    in_path = config.CHAT_DIR / f"{name}.in.jsonl"
    in_path.write_text(json.dumps({"t": "say", "text": "before swap"}) + "\n", encoding="utf-8")

    stop_entered = threading.Event()
    release_stop = threading.Event()
    done_ev = threading.Event()
    spawned = []

    def fake_stop(_n):
        stop_entered.set()
        release_stop.wait(5)

    monkeypatch.setattr(bridges, "stop", fake_stop)
    monkeypatch.setattr(bridges, "spawn", lambda n, argv, cwd: spawned.append((n, argv, cwd)) or 2222)
    monkeypatch.setattr(bridges, "alive", lambda _n: False)

    res = sessions.swap_agent(name, "codex", background=True, on_done=done_ev.set)
    assert res == {"ok": True, "type": "codex", "model": ""}
    assert stop_entered.wait(2), "swap worker should start stopping the old bridge in the background"
    assert not spawned, "swap_agent should return before the slow stop/spawn completes"

    row = session_info.bridge_row(name)
    assert row["running"] and row["type"] == "codex" and row["state"] == "your_turn"

    bridges.chat_command(name, {"t": "say", "text": "during swap"})
    release_stop.set()
    assert done_ev.wait(5)
    assert len(spawned) == 1 and bridges.meta(name)["pid"] == 2222 and not bridges.meta(name).get("swapping")

    b = Bridge(str(config.CHAT_DIR), name)
    try:
        cmds = []
        with open(in_path, "rb") as f:
            f.seek(b.command_pos)
            cmds.extend(json.loads(line) for line in f.read().splitlines())
        assert [c["text"] for c in cmds if c.get("t") == "say"] == ["during swap"]
    finally:
        b.out.close()


def test_swap_agent_clears_saved_prefs_so_modes_do_not_leak_across_agents(tmp_path, monkeypatch):
    name = "deck-swap-prefs"
    bridges.folder().mkdir(parents=True, exist_ok=True)
    bridges.store.write_json(bridges._path(name, ".json"), {
        "name": name, "type": "agy", "cwd": str(tmp_path), "yolo": False, "pid": 1111,
    }, indent=None)
    config.CHAT_DIR.mkdir(parents=True, exist_ok=True)
    (config.CHAT_DIR / f"{name}.state").write_text(json.dumps({
        "state": "your_turn",
        "resume": "agy-conv",
        "prefs": {"mode": "accept-edits", "model": "gemini-4-neon", "effort": "high", "yolo": False, "orchestrator": {"planner": "p"}},
    }), encoding="utf-8")

    monkeypatch.setattr(bridges, "stop", lambda _n: None)
    monkeypatch.setattr(bridges, "spawn", lambda n, argv, cwd: 2222)
    sessions.swap_agent(name, "claude", model="opus", background=False)
    st = session_info.chat_state(name)
    assert "resume" not in st
    assert st.get("prefs") == {}


def test_restore_open_sessions_reopens_chats_and_shells_after_reboot(tmp_path, monkeypatch):
    monkeypatch.setattr(open_sessions, "boot_id", lambda: "id:boot-1")
    monkeypatch.setattr(open_sessions, "_shell_missing", {})
    bridges.folder().mkdir(parents=True, exist_ok=True)
    config.CHAT_DIR.mkdir(parents=True, exist_ok=True)
    work = tmp_path / "proj"
    work.mkdir()

    for name, exited in (("deck-open-chat", False), ("deck-done-chat", True)):
        bridges.store.write_json(bridges._path(name, ".json"), {
            "name": name, "type": "claude", "cwd": str(work), "yolo": True, "created": 100,
        }, indent=None)
        (config.CHAT_DIR / f"{name}.state").write_text(
            json.dumps({"state": "done" if exited else "your_turn", "resume": f"conv-{name}", "name": "Keep title"}),
            encoding="utf-8",
        )
        if exited:
            bridges._path(name, ".exit").write_text("0", encoding="utf-8")

    open_sessions.record([
        {"name": "deck-open-chat", "chat": True, "running": True, "type": "claude"},
        {"name": "deck-done-chat", "chat": True, "running": False, "type": "claude"},
        {"name": "deck-shell", "chat": False, "running": True, "type": "terminal",
         "label": "Shell", "folder": str(work), "title": "work", "project": "proj"},
    ])

    monkeypatch.setattr(open_sessions, "boot_id", lambda: "id:boot-2")
    monkeypatch.setattr(bridges, "alive", lambda _n: False)
    monkeypatch.setattr(bridges, "stop", lambda _n: None)
    spawned = []
    monkeypatch.setattr(bridges, "spawn", lambda n, argv, cwd: spawned.append((n, cwd)) or 4321)
    shells_started = []
    monkeypatch.setattr(sessions, "start_shell",
                        lambda n, label, cwd, title="", project="": shells_started.append((n, label, cwd, title, project)) or n)

    reopened = session_restore.restore_open_sessions()
    assert reopened == ["deck-open-chat", "deck-shell"]
    assert spawned == [("deck-open-chat", str(work))]
    assert shells_started == [("deck-shell", "Shell", str(work), "work", "proj")]

    spawned.clear()
    shells_started.clear()
    monkeypatch.setattr(bridges, "alive", lambda n: n == "deck-open-chat")
    assert session_restore.restore_open_sessions() == []
    assert not spawned and not shells_started


def test_restore_open_sessions_does_nothing_when_none_open_and_respects_kill(tmp_path, monkeypatch):
    monkeypatch.setattr(open_sessions, "boot_id", lambda: "id:boot-a")
    monkeypatch.setattr(open_sessions, "_shell_missing", {})
    assert session_restore.restore_open_sessions() == []

    bridges.folder().mkdir(parents=True, exist_ok=True)
    bridges.store.write_json(bridges._path("deck-closed", ".json"), {
        "name": "deck-closed", "type": "codex", "cwd": str(tmp_path), "created": 100,
    }, indent=None)
    open_sessions.record([{"name": "deck-closed", "chat": True, "running": True, "type": "codex"}])
    sessions.kill_session("deck-closed")

    monkeypatch.setattr(open_sessions, "boot_id", lambda: "id:boot-b")
    spawned = []
    monkeypatch.setattr(bridges, "spawn", lambda n, argv, cwd: spawned.append(n) or 1)
    assert session_restore.restore_open_sessions() == []
    assert not spawned


def test_restore_open_sessions_handles_missing_cwd_and_same_boot_tolerance(tmp_path, monkeypatch):
    assert open_sessions.same_boot("ts:10000", "ts:10050")
    assert not open_sessions.same_boot("ts:10000", "ts:10500")
    assert open_sessions.same_boot("id:abc", "id:abc") and not open_sessions.same_boot("id:abc", "id:def")

    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(open_sessions, "boot_id", lambda: "id:boot-new")
    bridges.folder().mkdir(parents=True, exist_ok=True)
    bridges.store.write_json(bridges._path("deck-gone-dir", ".json"), {
        "name": "deck-gone-dir", "type": "pi", "cwd": str(tmp_path / "deleted-dir"), "created": 100,
    }, indent=None)
    monkeypatch.setattr(bridges, "alive", lambda _n: False)
    monkeypatch.setattr(bridges, "stop", lambda _n: None)
    spawned = []
    monkeypatch.setattr(bridges, "spawn", lambda n, argv, cwd: spawned.append((n, cwd)) or 999)

    assert session_restore.restore_open_sessions() == ["deck-gone-dir"]
    assert spawned == [("deck-gone-dir", str(tmp_path))]


def test_restart_agent_preserves_original_model_and_effort_over_global_default(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_launch, "_saved", lambda key, kind: {"model": "gemini-4-neon-high", "effort": "high"}[key])
    monkeypatch.setattr(bridges, "stop", lambda _n: None)
    spawned = []
    monkeypatch.setattr(bridges, "spawn", lambda n, argv, cwd: spawned.append((n, argv, cwd)) or 5555)

    name = sessions._start_chat(
        {"type": "agy", "label": "Worker", "text": "go", "yolo": True, "model": "gemini-helium-high"},
        "deck-worker-keep-model", str(tmp_path), False, "", None,
    )
    assert bridges.meta(name)["model"] == "gemini-helium-high"
    spawned.clear()

    sessions.restart_agent(name)
    assert len(spawned) == 1
    argv = spawned[0][1]
    assert "--model" in argv and argv[argv.index("--model") + 1] == "gemini-helium-high"

    # Legacy bridge meta without explicit "model" field still recovers --model from argv
    legacy = "deck-legacy-model"
    bridges.store.write_json(bridges._path(legacy, ".json"), {
        "name": legacy, "type": "agy", "cwd": str(tmp_path), "yolo": True,
        "argv": ["python", "chat_bridge.py", "agy", str(config.CHAT_DIR), legacy, "0", "hi",
                 "--", "--dangerously-skip-permissions", "--model", "gemini-4-neon-medium"],
    }, indent=None)
    spawned.clear()
    sessions.restart_agent(legacy)
    assert len(spawned) == 1
    argv_legacy = spawned[0][1]
    assert "--model" in argv_legacy and argv_legacy[argv_legacy.index("--model") + 1] == "gemini-4-neon-medium"
    assert "--effort" not in argv_legacy

    # Swapping to a different agent does NOT leak old model
    spawned.clear()
    sessions.swap_agent(name, "claude", background=False)
    assert len(spawned) == 1
    argv_swap = spawned[0][1]
    assert "gemini-helium-high" not in argv_swap
    assert bridges.meta(name).get("model") is None


@pytest.fixture
def brain(tmp_path, monkeypatch):
    folder = tmp_path / "second-brain"
    folder.mkdir()
    monkeypatch.setattr(config, "BRAIN", str(folder))
    monkeypatch.setattr(bridges, "stop", lambda _n: None)
    monkeypatch.setattr(bridges, "spawn", lambda _n, _argv, _cwd: 5555)
    return folder


def brain_chat(tmp_path, name, **fields):
    return sessions._start_chat({"type": "claude", "label": "Claude", "text": "", **fields}, name, str(tmp_path), False, "", None)


def context_of(name):
    return (config.DATA / f"{name}-context.md").read_text(encoding="utf-8")


def test_brain_toggle_is_saved_tells_the_agent_and_survives_a_restart(tmp_path, brain):
    name = brain_chat(tmp_path, "deck-brain")
    assert session_info.bridge_row(name)["brain"] is False and "second brain" not in context_of(name)
    assert sessions.session_brain(name) == {"brain": False}
    assert sessions.set_session_brain(name, True) is True
    sessions.set_session_brain(name, True)
    got = sessions.session_brain(name)
    assert got["brain"] is True and brain.as_posix() in got["subagent"] and "Don't write" in got["subagent"]
    sent = [json.loads(x) for x in (config.CHAT_DIR / f"{name}.in.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(sent) == 1 and sent[0]["t"] == "attach" and sent[0]["key"] == "brain" and brain.as_posix() in sent[0]["text"]
    sessions.restart_agent(name)
    assert session_info.bridge_row(name)["brain"] is True and "is attached to" in context_of(name)
    assert "session_launch inherit this" in context_of(name) and "put " + brain.as_posix() in context_of(name)
    sessions.set_session_brain(name, False)
    sessions.restart_agent(name)
    assert session_info.bridge_row(name)["brain"] is False and "is not attached to" in context_of(name)


def test_a_chat_can_start_with_the_brain_attached(tmp_path, brain):
    name = brain_chat(tmp_path, "deck-brain-new", brain=True)
    assert session_info.bridge_row(name)["brain"] is True and brain.as_posix() in context_of(name)


def test_brain_is_absent_without_a_folder_or_in_a_clean_chat(tmp_path, brain, monkeypatch):
    clean = brain_chat(tmp_path, "deck-brain-clean", clean=True)
    assert "brain" not in session_info.bridge_row(clean)
    with pytest.raises(ValueError, match="agent chats"):
        sessions.set_session_brain(clean, True)
    monkeypatch.setattr(config, "BRAIN", "")
    name = brain_chat(tmp_path, "deck-no-brain")
    assert "brain" not in session_info.bridge_row(name)
    with pytest.raises(ValueError, match="DECK_BRAIN"):
        sessions.set_session_brain(name, True)
