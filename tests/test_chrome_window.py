"""The Chrome row in Settings → General → Logins (deck/chrome_window.py): the Deck Chrome window's own profile, signed in to Chrome from
Deck's settings (user 2026-12-10: "let me connect by the deck settings"). Only this PC may see or start it."""
import json

import pytest

from deck import chrome_pane, chrome_window, server
from deck.api import access


def test_account_comes_from_the_profile_preferences(tmp_path):
    assert chrome_window.signed_in_account(tmp_path) == ""  # no profile yet
    prefs = tmp_path / "Default" / "Preferences"
    prefs.parent.mkdir()
    prefs.write_text(json.dumps({"account_info": []}))
    assert chrome_window.signed_in_account(tmp_path) == ""
    prefs.write_text(json.dumps({"account_info": [{"email": "someone@example.com"}]}))
    assert chrome_window.signed_in_account(tmp_path) == "someone@example.com"
    prefs.write_text("{not json")
    assert chrome_window.signed_in_account(tmp_path) == ""


@pytest.mark.parametrize("env,want", [("", 9224), ("9300", 9300), ("junk", 9224), ("off", 0), ("0", 0)])
def test_cdp_port_matches_the_go_app(monkeypatch, env, want):
    monkeypatch.setenv("DECK_CHROME_CDP_PORT", env)
    assert chrome_window.cdp_port() == want


def test_signin_opens_a_tab_in_the_open_window(monkeypatch):
    tabs, started = [], []
    monkeypatch.delenv("DECK_CHROME_CDP_PORT", raising=False)
    monkeypatch.setattr(chrome_window, "_new_tab", lambda port, url: tabs.append((port, url)) or True)
    monkeypatch.setattr(chrome_window.subprocess, "Popen", lambda *a, **k: started.append(a))
    chrome_window.open_signin()
    assert tabs == [(9224, chrome_window.SIGNIN_PAGE)] and not started  # the window was open: no new Chrome


def test_signin_starts_the_window_when_it_is_closed(monkeypatch, tmp_path):
    answers = iter([False, False, True])
    started = []
    monkeypatch.delenv("DECK_CHROME_CDP_PORT", raising=False)
    monkeypatch.setattr(chrome_window, "_new_tab", lambda port, url: next(answers))
    monkeypatch.setattr(chrome_window, "chrome", lambda: "chrome.exe")
    monkeypatch.setattr(chrome_window, "profile", lambda: tmp_path)
    monkeypatch.setattr(chrome_window.time, "sleep", lambda s: None)
    monkeypatch.setattr(chrome_window.subprocess, "Popen", lambda argv, **k: started.append(argv))
    chrome_window.open_signin()
    argv = started[0]
    assert argv[0] == "chrome.exe" and f"--user-data-dir={tmp_path}" in argv
    assert "--remote-debugging-port=9224" in argv and "--remote-debugging-address=127.0.0.1" in argv


def test_signin_refuses_when_the_port_is_off(monkeypatch):
    monkeypatch.setenv("DECK_CHROME_CDP_PORT", "off")
    with pytest.raises(ValueError):
        chrome_window.open_signin()


@pytest.fixture
async def client(aiohttp_client):
    return await aiohttp_client(server.make_app())


async def test_routes_answer_only_this_pc(client, monkeypatch):
    opened = []
    monkeypatch.setattr(chrome_window, "status", lambda: {"installed": True, "account": ""})
    monkeypatch.setattr(chrome_window, "open_signin", lambda: opened.append(1))
    monkeypatch.setattr(access, "is_local", lambda r: False)  # a phone or another host
    assert (await client.get("/api/chrome")).status in (401, 403)
    assert (await client.post("/api/chrome/signin")).status in (401, 403)
    assert not opened
    monkeypatch.setattr(access, "is_local", lambda r: True)
    r = await client.get("/api/chrome")
    assert r.status == 200 and await r.json() == {"installed": True, "account": ""}
    assert (await client.post("/api/chrome/signin")).status == 200 and opened == [1]


async def test_signin_route_reports_a_failure(client, monkeypatch):
    monkeypatch.setattr(access, "is_local", lambda r: True)

    def fail():
        raise ValueError("Chrome (or Edge) isn't installed on this PC")
    monkeypatch.setattr(chrome_window, "open_signin", fail)
    r = await client.post("/api/chrome/signin")
    assert r.status == 400 and "isn't installed" in (await r.json())["error"]


async def test_pane_route_is_local_only_and_validates_url(client, monkeypatch):
    monkeypatch.setattr(access, "is_local", lambda r: False)
    assert (await client.post("/api/chrome/pane", json={"t": "hide"})).status in (401, 403)
    monkeypatch.setattr(access, "is_local", lambda r: True)

    async def fake_handle(msg):
        if msg.get("url") and not chrome_pane.valid_url(msg["url"]):
            raise ValueError("only http(s) URLs are allowed")
        return {"ok": True, "got": msg.get("t")}

    monkeypatch.setattr(chrome_pane, "handle", fake_handle)
    r = await client.post("/api/chrome/pane", json={"t": "web", "url": "javascript:alert(1)"})
    assert r.status == 400
    r = await client.post("/api/chrome/pane", json={"t": "web", "url": "https://www.google.com/"})
    assert r.status == 200 and await r.json() == {"ok": True, "got": "web"}
