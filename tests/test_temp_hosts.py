import asyncio
import json
import time

import aiohttp
import pytest

from deck.api import live, site_peers
from deck.core import config, store
from deck.features import logins
from deck.hosts import host_list, links, site, temp_hosts

K = "d" * 64


@pytest.fixture
def pc(tmp_path, monkeypatch):
    inv = tmp_path / "inventory.toml"
    inv.write_text('[hosts.pc]\ndeck_url = "http://pc"\n[hosts.vm]\ndeck_url = "http://vm"\n')
    monkeypatch.setattr(config, "INVENTORY", str(inv))
    monkeypatch.setattr(config, "HOST_NAME", "pc")
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(links, "_fwd", {})
    monkeypatch.setattr(links, "_route", {})
    monkeypatch.setattr(site, "_state", {**site._state, "role": "follower", "misses": {}, "last_seen": {}})
    return tmp_path


def add(name="tmp-1", iroh=K, left=3600):
    return temp_hosts.add(name, iroh, int(time.time()) + left, set(host_list.permanent_hosts()))


def test_a_temp_host_is_listed_and_reached_only_over_iroh(pc):
    add()
    h = host_list.hosts()["hosts"][-1]
    assert (h["name"], h["temp"], h["url"], h["via"]) == ("tmp-1", True, "", "")
    assert links.inventory_keys(host_list.inventory())["tmp-1"] == K
    links._fwd[K] = {"url": "http://127.0.0.1:20001", "proc": None}
    for _ in range(links.ROUTE_OK):
        links.record(K, True)
    assert [p["url"] for p in host_list.peers()] == ["http://vm", "http://127.0.0.1:20001"]


def test_it_drops_off_at_its_end_time_without_a_write(pc, monkeypatch):
    add(left=60)
    later = time.time() + 61
    monkeypatch.setattr(temp_hosts.time, "time", lambda: later)
    assert set(host_list.inventory()) == {"pc", "vm"}


def test_remove(pc):
    add()
    assert temp_hosts.remove("tmp-1")["removed"] and not temp_hosts.remove("tmp-1")["removed"]
    assert "tmp-1" not in host_list.inventory()


def test_more_than_ten_temp_hosts_are_allowed(pc):
    for i in range(15):
        add(name=f"tmp-{i}")
    assert len(temp_hosts.live()) == 15


@pytest.mark.parametrize("bad", [{"name": "vm"}, {"name": "../x"}, {"iroh": "nope"}, {"left": -5}, {"left": 8 * 86400}])
def test_bad_entries_are_refused(pc, bad):
    with pytest.raises(ValueError):
        add(**bad)


def test_a_damaged_file_never_hides_the_permanent_hosts(pc):
    (pc / temp_hosts.FILE).write_text(json.dumps({"vm": {"iroh": K, "expires": int(time.time()) + 99}, "x": 3}))
    assert host_list.inventory()["vm"]["deck_url"] == "http://vm" and "x" not in host_list.inventory()


def test_temp_hosts_stay_last_and_never_become_the_main_copy(pc, monkeypatch):
    add()
    store.write_json(pc / "settings.json", {"order": ["tmp-1", "pc", "vm"]})
    assert site.order() == ["pc", "vm", "tmp-1"]
    monkeypatch.setattr(config, "HOST_NAME", "tmp-1")
    monkeypatch.setattr(config, "TEMP", True)
    site.become_writer()
    assert site.role() == "follower" and site.above() == ["pc", "vm"]


def test_a_temp_host_without_a_route_goes_offline(pc):
    add()
    seen = {"tmp-1": {"online": True, "sessions": [], "misses": 0}}

    async def poll():
        async with aiohttp.ClientSession() as http:
            app = {"peerstate": {"seen": seen}, "peer_http": http, "sessions_wake": None}
            peer = next(p for p in host_list.peers() if p["name"] == "tmp-1")
            for _ in range(site_peers.PEER_MISSES):
                await site_peers.refresh_peer(app, peer)
    live.notify, keep = (lambda _a: None), live.notify
    try:
        asyncio.run(poll())
    finally:
        live.notify = keep
    assert seen["tmp-1"]["online"] is False


@pytest.mark.parametrize("temp,kept", [(True, ""), (False, "r")])
def test_a_temp_host_cannot_refresh_the_shared_codex_login(pc, monkeypatch, temp, kept):
    monkeypatch.setattr(config, "HOME", pc)
    monkeypatch.setattr(config, "TEMP", temp)
    logins._apply_codex({"auth_json": json.dumps({"tokens": {"access_token": "a", "refresh_token": "r"}})})
    assert json.loads((pc / ".codex/auth.json").read_text())["tokens"] == {"access_token": "a", "refresh_token": kept}


def test_a_temp_host_does_not_take_the_shared_claude_login(pc, monkeypatch):
    monkeypatch.setattr(config, "HOME", pc)
    monkeypatch.setattr(config, "TEMP", True)
    logins._apply_claude({"credentials_json": "{}", "oauth_account": {"emailAddress": "a@b.c"}})
    assert not (pc / ".claude/.credentials.json").exists()


def test_extending_moves_the_end_up_to_the_providers_limit(pc):
    now = int(time.time())
    temp_hosts.add("tmp-1", K, now + 3600, set(), until=now + 3 * 3600, spot=False)
    assert temp_hosts.extend("tmp-1", 1.5)["expires"] == now + 9000
    row = host_list.hosts()["hosts"][-1]
    assert (row["expires"], row["spot"]) == (now + 9000, False)
    with pytest.raises(ValueError, match="0.5 more hours"):
        temp_hosts.extend("tmp-1", 1)
    with pytest.raises(ValueError, match="not a temporary host"):
        temp_hosts.extend("vm", 1)


@pytest.mark.parametrize("hours", [0, -1, 25, None, "2", True, float("nan")])
def test_bad_extensions_change_nothing(pc, hours):
    now = int(time.time())
    temp_hosts.add("tmp-1", K, now + 3600, set(), until=now + 6 * 86400)
    with pytest.raises(ValueError, match="hours"):
        temp_hosts.extend("tmp-1", hours)
    assert temp_hosts.live()["tmp-1"]["expires"] == now + 3600
