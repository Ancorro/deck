import io
import json
import os
import tarfile

import pytest

from deck.core import auth, config, settings, store
from deck.hosts import host_list, site


@pytest.fixture
def nodes(tmp_path, monkeypatch):
    dirs = {n: tmp_path / n for n in ("a", "b")}
    states = {n: {"role": "follower", "rev": 0, "since": 0.0, "misses": {}, "last_seen": {},
                  "caught_up": False, "synced_from": ""} for n in dirs}
    seens = {n: {} for n in dirs}
    dirties = {n: set() for n in dirs}
    sents = {n: {} for n in dirs}
    for d in dirs.values():
        (d / "chat").mkdir(parents=True)
    monkeypatch.setattr(host_list, "hosts", lambda: {"hosts": [{"name": "a", "url": "http://a", "current": config.HOST_NAME == "a"},
                                                          {"name": "b", "url": "http://b", "current": config.HOST_NAME == "b"}]})

    def on(name):
        monkeypatch.setattr(config, "DATA", dirs[name])
        monkeypatch.setattr(config, "HOST_NAME", name)
        monkeypatch.setattr(settings, "load_settings",
                            lambda: store.read_json(dirs[name] / "settings.json", {}))
        monkeypatch.setattr(site, "_state", states[name])
        monkeypatch.setattr(site, "_seen", seens[name])
        monkeypatch.setattr(site, "_dirty", dirties[name])
        monkeypatch.setattr(site, "_sent", sents[name])
        return dirs[name]
    return on


def test_order_is_the_setting_then_the_inventory(nodes):
    d = nodes("b")
    assert site.order() == ["a", "b"] and site.above() == ["a"]
    (d / "settings.json").write_text(json.dumps({"order": ["b"]}))
    assert site.order() == ["b", "a"] and site.above() == []
    nodes("a")
    assert site.above() == []


def test_rev_persists_across_restarts_and_ignores_non_shared_files(nodes):
    a = nodes("a")
    site.become_writer()
    site.scan(True)
    (a / "buttons.json").write_bytes(b'[{"id": "k1"}]')
    assert site.bump("buttons.json") == 1
    site.scan(True)
    (a / "env").write_text("X=1")
    assert site.scan() == 0
    assert store.read_json(a / "site-rev.json", {}) == {"rev": 1}
    site._state["rev"] = 0
    site._state["role"] = "follower"
    site.become_writer()
    assert site.rev() == 1
    (a / "board.json").write_bytes(b"[]")
    assert site.scan() == 1 and site.rev() == 2


def test_chats_stay_on_their_node(nodes):
    a = nodes("a")
    site.become_writer()
    site.scan(True)
    (a / "chat" / "s1.jsonl").write_text('{"t":"user"}\n')
    assert site.scan() == 0 and site.rev() == 0
    snap = site.snapshot()
    b = nodes("b")
    site.restore(snap)
    assert not (b / "chat" / "s1.jsonl").exists()
    a = nodes("a")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = b"x\n"
        info = tarfile.TarInfo("chat/s1.jsonl")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    assert site.replay_tar(buf.getvalue()) == 0 and site.rev() == 0


def test_snapshot_restores_shared_files_deletes_stale_dirs_files_and_keeps_per_node(nodes):
    a = nodes("a")
    (a / "shelf.json").write_text("[1]")
    (a / "settings.json").write_text(json.dumps({"alias": "Deck", "led": "#111111", "folder": "/a"}))
    (a / "shelf-files").mkdir()
    (a / "shelf-files" / "x.txt").write_text("doc")
    (a / "shelf-files" / ".part.tmp").write_text("ignored")
    (a / "env").write_text("SECRET=1")
    site.bump("shelf.json")
    snap = site.snapshot()

    b = nodes("b")
    (b / "settings.json").write_text(json.dumps({"led": "#222222", "folder": "/b", "order": ["a", "b"]}))
    (b / "shelf-files").mkdir()
    (b / "shelf-files" / "gone.txt").write_text("deleted on writer")
    (b / "shelf-files" / ".local.tmp").write_text("keep local tmp")
    assert site.restore(snap) == 1 and site.rev() == 1
    assert (b / "shelf.json").read_text() == "[1]"
    assert (b / "shelf-files" / "x.txt").read_text() == "doc"
    assert not (b / "shelf-files" / ".part.tmp").exists()
    assert not (b / "shelf-files" / "gone.txt").exists()
    assert (b / "shelf-files" / ".local.tmp").exists()
    assert not (b / "env").exists()
    s = json.loads((b / "settings.json").read_text())
    assert s["alias"] == "Deck" and s["led"] == "#222222" and s["folder"] == "/b" and s["order"] == ["a", "b"]


def test_scan_detects_dir_deletions_and_ignores_temp_files(nodes):
    a = nodes("a")
    site.become_writer()
    (a / "shelf-files").mkdir()
    (a / "shelf-files" / "doc.txt").write_text("hi")
    site.scan(True)
    (a / "shelf-files" / ".x.tmp").write_text("tmp")
    assert site.scan() == 0
    (a / "shelf-files" / "doc.txt").unlink()
    assert site.scan() == 1 and site.rev() == 1


def test_replay_hands_over_what_a_lower_node_wrote(nodes):
    b = nodes("b")
    site.become_writer()
    (b / "buttons.json").write_text("[9]")
    site.bump("buttons.json")
    (b / "shelf.json").write_text("[2]")
    site.bump("shelf.json")
    pkg = site.pack_handover()
    assert pkg is not None
    a = nodes("a")
    site.become_writer()
    (a / "shelf.json").write_text("[1]")
    assert site.replay_tar(pkg) == 2
    assert (a / "buttons.json").read_text() == "[9]" and (a / "shelf.json").read_text() == "[2]"
    assert site.rev() == 1 and store.read_json(a / "site-rev.json", {}) == {"rev": 1}


def test_writer_and_follower_roles_and_standalone_without_host_key(nodes, monkeypatch):
    import asyncio
    nodes("b")
    monkeypatch.setattr(auth, "host_key", lambda: "")
    monkeypatch.setattr(site, "above", lambda name="": ["a"])
    assert site.role() == "follower" and site.writer() is None
    site.become_writer()
    assert site.role() == "writer" and site.writer()["name"] == "b" and site.status()["ready"]
    site.become_follower("a")
    assert site.role() == "follower" and site.status()["ready"] is False
    monkeypatch.setattr(asyncio, "sleep", lambda _s: (_ for _ in ()).throw(asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(site.loop({}))
    assert site.role() == "writer"


def test_store_write_bytes_retries_transient_lock_and_raises_permanent(tmp_path, monkeypatch):
    real, calls = store.os.replace, []

    def flaky(a, b):
        calls.append(a)
        if len(calls) < 3:
            raise PermissionError(13, "locked")
        real(a, b)

    monkeypatch.setattr(store.os, "replace", flaky)
    monkeypatch.setattr(store.time, "sleep", lambda _s: None)
    p = tmp_path / "settings.json"
    store.write_bytes(p, b'{"theme": "dark"}')
    assert len(calls) == 3 and json.loads(p.read_text()) == {"theme": "dark"}

    monkeypatch.setattr(store.os, "replace", lambda a, b: (_ for _ in ()).throw(PermissionError(13, "stuck")))
    with pytest.raises(PermissionError):
        store.write_bytes(p, b"{}")


def test_an_empty_settings_copy_never_wipes_a_follower(nodes):
    a = nodes("a")
    site.become_writer()
    (a / "settings.json").write_text("")
    site.scan()
    assert site.rev() == 0
    (a / "settings.json").write_text(json.dumps({"alias": "Deck"}))
    snap = site.snapshot()
    b = nodes("b")
    (b / "settings.json").write_text(json.dumps({"order": ["a", "b"], "theme": "dark"}))
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("settings.json")
        info.size = 0
        tar.addfile(info, io.BytesIO(b""))
    assert site.replay_tar(buf.getvalue()) == 0
    assert json.loads((b / "settings.json").read_text())["theme"] == "dark"
    site.restore(snap)
    s = json.loads((b / "settings.json").read_text())
    assert s["alias"] == "Deck" and s["order"] == ["a", "b"]


def test_a_node_with_no_order_takes_the_writers(nodes, monkeypatch):
    saved = {}
    monkeypatch.setattr(settings, "save_settings", lambda raw: saved.update(raw))
    nodes("b")
    assert not site.adopt_order({"role": "follower", "saved": True, "order": ["b", "a"]})
    assert not site.adopt_order({"role": "writer", "saved": False, "order": ["b", "a"]})
    assert site.adopt_order({"role": "writer", "saved": True, "order": ["b", "a"]}) and saved == {"order": ["b", "a"]}


def test_follower_ahead_of_its_writer_takes_a_snapshot(nodes):
    import asyncio
    a = nodes("a")
    site.become_writer()
    (a / "settings.json").write_text(json.dumps({"yolo": True}))
    site.bump("settings.json")
    snap = site.snapshot()

    b = nodes("b")
    (b / "settings.json").write_text(json.dumps({"yolo": False}))
    site._state["rev"] = 999

    class R:
        status = 200
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def read(self): return snap

    class Http:
        def get(self, url, **kw):
            assert url.endswith("/api/site/snapshot")
            return R()

    asyncio.run(site._pull(Http(), {"name": "a", "url": "http://a"}, {"role": "writer", "rev": 1}))
    assert json.loads((b / "settings.json").read_text())["yolo"] is True and site.rev() == 1


def test_pack_handover_and_replay_tar_replicate_files_and_deletions(nodes):
    a = nodes("a")
    site.become_writer()
    (a / "shelf-files").mkdir(exist_ok=True)
    f_keep = a / "shelf-files" / "keep.txt"
    f_del = a / "shelf-files" / "gone.txt"
    f_keep.write_text("kept", encoding="utf-8")
    f_del.write_text("bye", encoding="utf-8")
    site.scan(True)
    site._dirty.add("shelf-files/keep.txt")
    f_del.unlink()
    site.scan()
    pkg = site.pack_handover()
    assert pkg is not None

    b = nodes("b")
    site.become_writer()
    (b / "shelf-files").mkdir(exist_ok=True)
    (b / "shelf-files" / "gone.txt").write_text("still here", encoding="utf-8")
    applied = site.replay_tar(pkg)
    assert applied >= 2
    assert (b / "shelf-files" / "keep.txt").read_text(encoding="utf-8") == "kept"
    assert not (b / "shelf-files" / "gone.txt").exists()


def test_handover_failure_retries_before_stepping_down(nodes, monkeypatch):
    import asyncio
    a = nodes("a")
    site.become_writer()
    (a / "buttons.json").write_text("[]", encoding="utf-8")
    site.scan(True)
    site._dirty.add("buttons.json")
    monkeypatch.setattr(site, "above", lambda name="": ["b"])

    async def fail_poll(http, name):
        return {"role": "writer", "ready": True, "rev": 1}

    async def fail_handover(http, h):
        return False

    monkeypatch.setattr(site, "_poll", fail_poll)
    monkeypatch.setattr(site, "_handover", fail_handover)
    monkeypatch.setattr(site, "_push", lambda http: asyncio.sleep(0))

    class Http:
        pass

    for i in range(5):
        asyncio.run(site.tick(Http()))
        assert site.role() == "writer" and site._state["handover_fails"] == i + 1

    async def noop_pull(*_a):
        return None
    monkeypatch.setattr(site, "_pull", noop_pull)
    asyncio.run(site.tick(Http()))
    assert site.role() == "follower"


def test_restore_and_replay_tar_are_atomic_on_corrupt_or_oversized_archive(nodes, monkeypatch):
    import io
    import tarfile

    b = nodes("b")
    site.become_writer()
    (b / "settings.json").write_text('{"alias": "Keep"}', encoding="utf-8")
    site.scan(True)

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = b'{"alias": "Replaced"}'
        info = tarfile.TarInfo("settings.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    valid_bytes = buf.getvalue()
    truncated = valid_bytes[:len(valid_bytes) // 2]

    with pytest.raises((tarfile.TarError, EOFError, ValueError, OSError)):
        site.restore(truncated)
    assert json.loads((b / "settings.json").read_text())["alias"] == "Keep"

    monkeypatch.setattr(site, "MAX_RESTORE_BYTES", 5)
    with pytest.raises(ValueError):
        site.replay_tar(valid_bytes)
    assert json.loads((b / "settings.json").read_text())["alias"] == "Keep"


def test_board_delete_and_restore_bump_site_rev_and_invalidate_snapshot(nodes):
    from deck.core import bundled

    board = bundled.get("board").load("server")

    nodes("a")
    site.become_writer()
    site.scan(True)
    card = board.post({"kind": "note", "title": "Hello", "text": "World"})
    rev_post = site.rev()
    snap_before = site.snapshot()
    assert snap_before

    board.delete(card["id"])
    rev_del = site.rev()
    assert rev_del > rev_post, "board.delete must advance site rev when it saves"
    snap_del = site.snapshot()

    b = nodes("b")
    site.become_follower("a")
    site.restore(snap_del)
    replicated = json.loads((b / "board.json").read_text(encoding="utf-8"))
    assert replicated[0]["id"] == card["id"] and replicated[0].get("deleted")

    nodes("a")
    site.become_writer()
    board.restore(card["id"])
    rev_restore = site.rev()
    assert rev_restore > rev_del, "board.restore must advance site rev when it saves"
    snap_restore = site.snapshot()
    nodes("b")
    site.become_follower("a")
    site.restore(snap_restore)
    replicated_after = json.loads((b / "board.json").read_text(encoding="utf-8"))
    assert replicated_after[0]["id"] == card["id"] and not replicated_after[0].get("deleted")


def test_store_read_bytes_retries_transient_lock_and_cache_skips_racing_write(tmp_path, monkeypatch):
    p = tmp_path / "settings.json"
    p.write_text('{"pcfont": 20}', encoding="utf-8")
    real_read_bytes = store.Path.read_bytes
    calls = 0

    def flaky(self):
        nonlocal calls
        if self == p:
            calls += 1
            if calls < 3:
                raise PermissionError(13, "locked")
        return real_read_bytes(self)

    monkeypatch.setattr(store.Path, "read_bytes", flaky)
    monkeypatch.setattr(store.time, "sleep", lambda _s: None)
    assert store.read_json(p) == {"pcfont": 20} and calls == 3

    cache: store.FileCache[dict[str, int]] = store.FileCache()

    stamp = p.stat().st_mtime_ns

    def racing_load(path):
        path.write_text('{"pcfont": 22}', encoding="utf-8")
        os.utime(path, ns=(stamp, stamp))  # Equal size and timestamp, different content.
        return {}

    assert cache.get(p, racing_load) == {}
    assert cache.peek(p) is None
    assert cache.get(p, store.read_dict) == {"pcfont": 22}


def test_settings_lock_keeps_cached_prefs_and_never_wipes_on_save(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    p = config.settings_path()
    p.write_text(json.dumps({"order": ["a", "b"], "pcfont": 20, "composer": False}), encoding="utf-8")
    stamp = p.stat().st_mtime_ns
    loaded = settings.settings()
    assert loaded["pcfont"] == 20 and loaded["composer"] is False and loaded["order"] == ["a", "b"]

    p.write_text(json.dumps({"order": ["a", "b"], "pcfont": 22, "composer": False}), encoding="utf-8")
    os.utime(p, ns=(stamp, stamp))
    real_read_bytes = store.read_bytes
    monkeypatch.setattr(store, "read_bytes", lambda path: (_ for _ in ()).throw(PermissionError(13, "locked"))
                        if path == p else real_read_bytes(path))

    # Readers fall back to the last known good settings instead of defaults.
    during_lock = settings.settings()
    assert during_lock["pcfont"] == 20 and during_lock["composer"] is False and during_lock["order"] == ["a", "b"]

    # Writers refuse to overwrite settings.json with an empty fallback.
    with pytest.raises(PermissionError):
        settings.save_settings({"order": ["a", "b"]})

    # Once unlocked, the cache picks up the new file cleanly.
    monkeypatch.setattr(store, "read_bytes", real_read_bytes)
    after_lock = settings.settings()
    assert after_lock["pcfont"] == 22 and after_lock["composer"] is False


def test_restore_skips_unchanged_and_corrupt_settings(nodes):
    a = nodes("a")
    site.become_writer()
    (a / "settings.json").write_text(json.dumps({"alias": "Deck", "pcfont": 20}), encoding="utf-8")
    site.bump("settings.json")
    snap = site.snapshot()

    b = nodes("b")
    (b / "settings.json").write_text(json.dumps({"led": "#222222", "order": ["a", "b"]}), encoding="utf-8")
    site.restore(snap)
    first_mtime = (b / "settings.json").stat().st_mtime_ns
    site.restore(snap)
    assert (b / "settings.json").stat().st_mtime_ns == first_mtime

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        bad = b"{broken json"
        info = tarfile.TarInfo("settings.json")
        info.size = len(bad)
        tar.addfile(info, io.BytesIO(bad))
    assert site.replay_tar(buf.getvalue()) == 0
    kept = json.loads((b / "settings.json").read_text(encoding="utf-8"))
    assert kept["alias"] == "Deck" and kept["pcfont"] == 20 and kept["led"] == "#222222"


def test_concurrent_save_settings_and_site_restore_never_deadlock(tmp_path, monkeypatch):
    import threading

    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(site, "_state", {
        "role": "writer", "rev": 0, "since": 0.0, "misses": {}, "last_seen": {},
        "caught_up": True, "synced_from": "", "handover_fails": 0,
    })
    (tmp_path / "settings.json").write_text(json.dumps({"order": ["a", "b"], "pcfont": 20}), encoding="utf-8")

    def make_tar(font_val: int) -> bytes:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            raw = json.dumps({"order": ["a", "b"], "pcfont": font_val}).encode("utf-8")
            info = tarfile.TarInfo("settings.json")
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
        return buf.getvalue()

    snaps = [make_tar(20), make_tar(21)]
    errors: list[Exception] = []

    def saver() -> None:
        try:
            for i in range(40):
                settings.save_settings({"pcfont": 20 + (i % 2)})
        except Exception as exc:
            errors.append(exc)

    def replayer() -> None:
        try:
            for i in range(40):
                site.replay_tar(snaps[i % 2])
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=saver)
    t2 = threading.Thread(target=replayer)
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)
    assert not t1.is_alive() and not t2.is_alive(), "deadlock between settings.lock and site._lock"
    assert not errors, errors
