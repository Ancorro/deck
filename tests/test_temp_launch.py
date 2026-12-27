import sys
import threading
import time
from collections import deque

import pytest

from deck.core import config
from deck.hosts import temp_hosts, temp_launch


@pytest.fixture
def cmd(tmp_path, monkeypatch):
    script = tmp_path / "launch.py"
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "TEMP", False)
    monkeypatch.setattr(config, "TEMP_HOST_CMD", f'"{sys.executable}" "{script}"')
    monkeypatch.setattr(temp_launch, "_jobs", {})
    monkeypatch.setattr(temp_launch, "_queue", deque())
    monkeypatch.setattr(temp_launch, "_running", False)
    monkeypatch.setattr(temp_launch, "_kept", [])
    monkeypatch.setattr(temp_launch, "_kept_gen", 0)

    def write(body):
        script.write_text(f"import sys, pathlib, time\nhere = pathlib.Path(__file__).parent\n{body}\n")
        return tmp_path
    return write


def settle(want):
    for _ in range(200):
        if want(temp_launch.jobs()):
            return temp_launch.jobs()
        time.sleep(0.05)
    raise AssertionError(temp_launch.jobs())


def test_start_runs_the_command_and_clears_when_done(cmd):
    d = cmd("if sys.argv[1] == 'kept': sys.exit(1)\n(here / 'args').write_text(' '.join(sys.argv[1:]))\nwhile not (here / 'go').exists(): time.sleep(.02)")
    name = temp_launch.start(1.5, keep=True)["name"]
    assert [(j["name"], j["state"]) for j in temp_launch.jobs()] == [(name, "starting")]
    with pytest.raises(ValueError, match="already"):
        temp_launch.stop(name, {name})
    (d / "go").touch()
    settle(lambda js: not js)
    assert (d / "args").read_text() == f"up {name} --hours 1.5 --keep"


def test_a_failure_is_kept_with_its_reason_and_can_be_retried(cmd):
    cmd("sys.exit('no quota')")
    name = temp_launch.stop("spot-1", {"spot-1"})["name"]
    assert settle(lambda js: js[0]["state"] == "failed")[0]["error"] == "no quota"
    assert temp_launch.stop(name, {name})["ok"]
    settle(lambda js: js[0]["state"] == "failed")


@pytest.mark.parametrize("hours", [0, -1, 25, None, "4", True, float("nan"), float("inf")])
def test_bad_hours_start_nothing(cmd, hours):
    cmd("")
    with pytest.raises(ValueError, match="hours"):
        temp_launch.start(hours)
    assert temp_launch.jobs() == []


def test_only_a_listed_temporary_host_can_be_deleted(cmd):
    cmd("")
    with pytest.raises(ValueError, match="not a temporary host"):
        temp_launch.stop("server-1", {"spot-1"})


@pytest.mark.parametrize(("command", "temp"), [("", False), ("x", True)])
def test_a_host_without_the_command_or_a_temporary_one_cannot_launch(cmd, monkeypatch, command, temp):
    monkeypatch.setattr(config, "TEMP_HOST_CMD", command)
    monkeypatch.setattr(config, "TEMP", temp)
    assert not temp_launch.ready()
    with pytest.raises(ValueError, match="cannot start"):
        temp_launch.start(1)


def test_only_a_host_past_its_last_known_end_is_reaped(monkeypatch):
    rows = {"a": {"expires": 100}, "b": {"expires": 100}, "c": {"expires": 500}}
    monkeypatch.setattr(temp_hosts, "live", lambda: rows)
    seen: dict[str, int] = {}
    assert temp_launch.ended(seen, 50) == []
    rows = {"b": {"expires": 900}}  # a ended, b was extended, c left the list early
    assert temp_launch.ended(seen, 200) == ["a"]
    assert temp_launch.ended(seen, 300) == []


def test_a_stopped_host_is_listed_and_can_be_resumed_or_deleted(cmd):
    d = cmd("""if sys.argv[1] == 'kept': print('[{"name": "spot-1", "usd_month": 3.0}]')
else: (here / sys.argv[1]).write_text(' '.join(sys.argv[2:]))""")
    with pytest.raises(ValueError, match="not a stopped"):
        temp_launch.resume("spot-1", 4)
    assert temp_launch.overview(True)["kept"] == [{"name": "spot-1", "usd_month": 3.0}]
    temp_launch.resume("spot-1", 4)
    settle(lambda js: not js)
    temp_launch.stop("spot-1", set())
    settle(lambda js: not js)
    assert (d / "resume").read_text() == "spot-1 --hours 4" and (d / "down").read_text() == "spot-1 --force"


def test_power_off_stops_running_host_and_refreshes_kept(cmd):
    d = cmd("""if sys.argv[1] == 'kept':
    if (here / 'stop').exists(): print('[{"name": "spot-1", "usd_month": 3.0}]')
    else: print('[]')
else:
    (here / sys.argv[1]).write_text(' '.join(sys.argv[2:]))
    while not (here / 'go').exists(): time.sleep(.02)""")
    with pytest.raises(ValueError, match="not a running"):
        temp_launch.power_off("spot-1", set())
    assert temp_launch.power_off("spot-1", {"spot-1"})["name"] == "spot-1"
    assert [(j["name"], j["state"]) for j in temp_launch.jobs()] == [("spot-1", "stopping")]
    (d / "go").touch()
    settle(lambda js: not js)
    assert (d / "stop").read_text() == "spot-1 --force"
    assert temp_launch.overview()["kept"] == [{"name": "spot-1", "usd_month": 3.0}]


def test_reap_retries_when_expiry_coincides_with_an_active_job(cmd, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    cmd("")
    calls = []
    ticks = iter([60, 400])

    async def tick(_delay):
        now = next(ticks, None)
        if now is None:
            raise asyncio.CancelledError
        monkeypatch.setattr(temp_launch, "time", SimpleNamespace(time=lambda: now, monotonic=lambda: now))
        temp_launch._jobs = {"busy": {"state": "starting"}} if now == 60 else {}

    monkeypatch.setattr(asyncio, "sleep", tick)
    monkeypatch.setattr(temp_launch, "ended", lambda *_: [] if calls else ["busy", "free"])
    monkeypatch.setattr(temp_launch, "refresh_kept", lambda: None)
    monkeypatch.setattr(temp_launch, "_run", lambda *a: calls.append(a) or SimpleNamespace(stdout="", stderr="", returncode=0))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(temp_launch.reap_loop(None))
    assert calls == [("reap", "free"), ("reap", "busy")]


def test_multiple_starts_queue_one_at_a_time_with_unique_names_and_skip_kept_storm(cmd):
    d = cmd("""if sys.argv[1] == 'kept':
    with open(here / 'kept-calls', 'a') as f: f.write('k\\n')
    print('[]')
    sys.exit(0)
name = sys.argv[2]
with open(here / 'order', 'a') as f: f.write(f'start:{name}\\n')
while not (here / f'go-{name}').exists(): time.sleep(.02)
with open(here / 'order', 'a') as f: f.write(f'end:{name}\\n')""")
    first = temp_launch.start(2)["name"]
    second = temp_launch.start(4)["name"]
    assert first != second
    assert [(j["name"], j["state"]) for j in temp_launch.jobs()] == [(first, "starting"), (second, "queued")]
    # Opening the dialog while a launch runs must not spawn a competing `kept` subprocess.
    assert temp_launch.overview(True)["kept"] == []
    assert not (d / "kept-calls").exists()
    # Second launch must not start until the first finishes.
    for _ in range(100):
        if (d / "order").exists():
            break
        time.sleep(0.02)
    assert (d / "order").read_text().splitlines() == [f"start:{first}"]
    (d / f"go-{first}").touch()
    settle(lambda js: len(js) == 1 and js[0]["name"] == second and js[0]["state"] == "starting")
    (d / f"go-{second}").touch()
    settle(lambda js: not js)
    assert (d / "order").read_text().splitlines() == [f"start:{first}", f"end:{first}", f"start:{second}", f"end:{second}"]
    assert not (d / "kept-calls").exists()


def test_concurrent_refresh_kept_calls_coalesce_into_one_subprocess(cmd):
    d = cmd("""with open(here / 'kept-calls', 'a') as f: f.write('k\\n')
time.sleep(0.15)
print('[{"name": "spot-1", "usd_month": 3.0}]')""")
    threads = [threading.Thread(target=temp_launch.refresh_kept) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len((d / "kept-calls").read_text().splitlines()) == 1
    assert temp_launch.overview()["kept"] == [{"name": "spot-1", "usd_month": 3.0}]
