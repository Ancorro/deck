import os
import subprocess
import sys
import time

import pytest

from deck.core import config
from deck.hosts import host_list, links

KX, KY = "a" * 64, "b" * 64


@pytest.fixture
def inv(tmp_path, monkeypatch):
    p = tmp_path / "inventory.toml"
    p.write_text(f'[hosts.me]\ndeck_url = "https://me.x.ts.net"\niroh = "{"c" * 64}"\n'
                 f'[hosts.x]\ndeck_url = "https://x.x.ts.net"\niroh = "{KX}"\n'
                 f'[hosts.y]\ndeck_url = "https://y.x.ts.net"\niroh = "not-a-key"\n'
                 f'[hosts.z]\ndeck_url = "http://10.0.0.5:8787"\n')
    monkeypatch.setattr(config, "INVENTORY", str(p))
    monkeypatch.setattr(config, "HOST_NAME", "me")
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(links, "_fwd", {})
    monkeypatch.setattr(links, "_route", {})
    return p


def by_name():
    return {h["name"]: h for h in host_list.hosts()["hosts"]}


def test_only_other_hosts_with_a_real_key_are_routed(inv):
    assert links.inventory_keys(host_list.inventory()) == {"x": KX}


def test_a_host_goes_over_iroh_after_answers_in_a_row_and_back_at_the_first_miss(inv):
    links._fwd[KX] = {"url": "http://127.0.0.1:20001", "proc": None}
    h = by_name()
    assert (h["x"]["url"], h["x"]["via"], h["x"]["iroh"]) == ("https://x.x.ts.net", "tailscale", KX)
    for _ in range(links.ROUTE_OK - 1):
        links.record(KX, True)
    assert by_name()["x"]["via"] == "tailscale"
    links.record(KX, True)
    h = by_name()
    assert (h["x"]["url"], h["x"]["via"], h["x"]["web"]) == ("http://127.0.0.1:20001", "iroh", "https://x.x.ts.net")
    links.record(KX, False)
    assert by_name()["x"]["url"] == "https://x.x.ts.net"


def test_the_switch_back_beats_the_sites_takeover():
    from deck.hosts import site
    assert links.ROUTE_POLL * 2 < site.POLL * site.MISSES / 2


def test_hosts_without_a_key_and_this_host_keep_their_address(inv):
    h = by_name()
    assert h["z"]["url"] == "http://10.0.0.5:8787" and h["z"]["via"] == "address" and "iroh" not in h["z"]
    assert h["y"]["via"] == "tailscale" and "iroh" not in h["y"]
    assert "via" not in h["me"] and h["me"]["url"] == "https://me.x.ts.net"


def test_the_page_and_phone_get_the_hosts_own_address():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    start = (root / "deck/static/app/14-start.js").read_text(encoding="utf-8")
    assert "const web = x.web || x.url || \"\";" in start and "new URL(web).origin" in start
    site_peers_py = (root / "deck/api/site_peers.py").read_text(encoding="utf-8")
    assert '"writer_url": w.get("web") or w.get("url", "")' in site_peers_py


async def test_a_failed_check_counts_as_a_miss(inv, aiohttp_client):
    import aiohttp
    from aiohttp import web

    from deck.core import auth, store
    store.write_bytes(auth.host_key_path(), b"test-host-key\n", mode=0o600)

    async def role(_):
        return web.json_response({"role": "writer"})
    app = web.Application()
    app.router.add_get("/api/site/role", role)
    c = await aiohttp_client(app)
    links._fwd[KX] = {"url": str(c.make_url("")).rstrip("/"), "proc": None}
    async with aiohttp.ClientSession() as http:
        for _ in range(links.ROUTE_OK):
            await links.check(http, "x", KX)
        assert by_name()["x"]["via"] == "iroh"
        links._fwd[KX]["url"] = "http://127.0.0.1:9"
        await links.check(http, "x", KX)
    assert by_name()["x"]["via"] == "tailscale"


@pytest.mark.skipif(not (sys.platform == "win32" or sys.platform.startswith("linux")), reason="Windows and Linux only")
def test_a_forwarder_ends_when_its_server_is_killed(tmp_path):
    child = tmp_path / "child.pid"
    code = f"""
import asyncio, sys
sys.path.insert(0, {str(config.REPO)!r})
from deck.core import config
from deck.hosts import links
async def main():
    p = await asyncio.create_subprocess_exec(sys.executable, "-c", "import time; time.sleep(60)",
                                             preexec_fn=links._die_with_parent())
    if config.WINDOWS:
        links._end_with_me(p.pid)
    open({str(child)!r}, "w").write(str(p.pid))
    await asyncio.sleep(60)
asyncio.run(main())
"""
    server = subprocess.Popen([sys.executable, "-c", code])
    try:
        for _ in range(100):
            if child.exists() and child.read_text():
                break
            time.sleep(0.1)
        pid = int(child.read_text())
        assert alive(pid)
        server.kill()
        server.wait()
        for _ in range(50):
            if not alive(pid):
                break
            time.sleep(0.1)
        assert not alive(pid), "the forwarder outlived its server"
    finally:
        server.kill()


def alive(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True)
        return f'"{pid}"' in out.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return open(f"/proc/{pid}/stat").read().split()[2] != "Z"


def test_stopping_the_server_with_forwarders_open_prints_no_tracebacks():
    code = f"""
import asyncio, gc, sys
sys.path.insert(0, {str(config.REPO)!r})
from deck.hosts import links
async def main():
    for key in ("a", "b"):
        proc = await asyncio.create_subprocess_exec(sys.executable, "-c", "import time; time.sleep(60)",
                                                    stdout=asyncio.subprocess.PIPE)
        links._fwd[key] = {{"url": None, "proc": proc, "task": asyncio.ensure_future(proc.stdout.readline())}}
    await asyncio.sleep(0.2)
    links.stop("a")
    await links.stop_all()
    assert not links._fwd
asyncio.run(main())
gc.collect()
"""
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert (r.returncode, r.stderr) == (0, "")


def test_iroh_only_inventory_host_is_included(tmp_path, monkeypatch):
    p = tmp_path / "inventory.toml"
    key = "d" * 64
    p.write_text(f'[hosts.irohonly]\niroh = "{key}"\n')
    monkeypatch.setattr(config, "INVENTORY", str(p))
    monkeypatch.setattr(config, "HOST_NAME", "me")
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(links, "_fwd", {})
    monkeypatch.setattr(links, "_route", {})
    got = by_name()
    assert "irohonly" in got and got["irohonly"]["iroh"] == key and got["irohonly"]["web"] == ""
    assert got["irohonly"]["via"] == "" and got["irohonly"]["url"] == ""
    links._fwd[key] = {"url": "http://127.0.0.1:22345", "proc": None, "daemon": True}
    for _ in range(links.ROUTE_OK):
        links.record(key, True)
    got = by_name()
    assert (got["irohonly"]["url"], got["irohonly"]["via"]) == ("http://127.0.0.1:22345", "iroh")


async def test_daemon_backed_forward_close_and_ephemeral(tmp_path, monkeypatch, aiohttp_server):
    import json

    from aiohttp import web

    opened, closed = [], []
    pid_state = {"pid": 1111}

    async def handle_status(request):
        if request.headers.get("Authorization") != "Bearer tok":
            return web.json_response({"error": "unauth"}, status=401)
        return web.json_response({"pid": pid_state["pid"], "version": "0.2.0"})

    async def handle_open(request):
        body = await request.json()
        key = body["key"]
        opened.append(key)
        return web.json_response({"port": links.preferred_port(key), "url": f"http://127.0.0.1:{links.preferred_port(key)}"})

    async def handle_close(request):
        body = await request.json()
        closed.append(body["key"])
        return web.json_response({"closed": True})

    ctl_app = web.Application()
    ctl_app.router.add_get("/status", handle_status)
    ctl_app.router.add_post("/open", handle_open)
    ctl_app.router.add_post("/close", handle_close)
    srv = await aiohttp_server(ctl_app)

    ctl_file = tmp_path / "iroh-ctl.json"
    ctl_file.write_text(json.dumps({"pid": 1111, "port": srv.port, "token": "tok"}))
    monkeypatch.setattr(config, "IROH_CTL", ctl_file)
    monkeypatch.setattr(links, "_fwd", {})
    monkeypatch.setattr(links, "_route", {})

    url = await links.forward(KX)
    assert url == f"http://127.0.0.1:{links.preferred_port(KX)}"
    assert links._fwd[KX]["daemon"] is True and links._fwd[KX]["proc"] is None

    async with links.ephemeral_forward(KY) as eurl:
        assert eurl == f"http://127.0.0.1:{links.preferred_port(KY)}"
    assert KY in closed

    links.stop(KX)
    await links.stop_all()
    assert KX in closed and KX in opened


def test_alerts_and_pair_emit_deck_links_without_deck_url(tmp_path, monkeypatch):
    from deck import auth as deck_pair
    from deck.core import auth
    from deck.features import alerts

    msg = alerts.message({"title": "Chat", "label": "Claude", "state": "your_turn"}, "my-pc", f"deck://open?key={KX}&name=my-pc")
    assert msg["click"] == f"deck://open?key={KX}&name=my-pc"

    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "IROH_ID", tmp_path / "iroh.id")
    monkeypatch.setattr(config, "HOST_NAME", "my-pc")
    (tmp_path / "iroh.id").write_text(f"{KX}\n")
    monkeypatch.delenv("DECK_ORIGINS", raising=False)
    printed = []
    monkeypatch.setattr("builtins.print", lambda *a, **k: printed.append(" ".join(map(str, a))))
    monkeypatch.setattr("builtins.input", lambda _: "y")
    monkeypatch.setattr(deck_pair, "_print_qr", lambda _link: None)
    monkeypatch.setattr(auth, "new_code", lambda by: {"code": "ABC123", "expires": time.time() + 10})
    monkeypatch.setattr(auth, "pending", lambda code: {"name": "Phone"})
    monkeypatch.setattr(auth, "decide", lambda code, by, ok: None)
    assert deck_pair.main([]) == 0
    assert any(f"deck://pair?key={KX}&name=my-pc&code=ABC123" in line for line in printed)


async def test_ephemeral_forward_refcounts_concurrent_callers_and_checks_ctl_pid(tmp_path, monkeypatch, aiohttp_server):
    import asyncio
    import json

    from aiohttp import web

    closed = []
    state = {"pid": 5555}

    async def handle_status(request):
        return web.json_response({"pid": state["pid"], "version": "0.2.0"})

    async def handle_open(request):
        body = await request.json()
        p = links.preferred_port(body["key"])
        return web.json_response({"port": p, "url": f"http://127.0.0.1:{p}"})

    async def handle_close(request):
        body = await request.json()
        closed.append(body["key"])
        return web.json_response({"closed": True})

    app = web.Application()
    app.router.add_get("/status", handle_status)
    app.router.add_post("/open", handle_open)
    app.router.add_post("/close", handle_close)
    srv = await aiohttp_server(app)
    ctl_file = tmp_path / "iroh-ctl.json"
    ctl_file.write_text(json.dumps({"pid": 5555, "port": srv.port, "token": "tok"}))
    monkeypatch.setattr(config, "IROH_CTL", ctl_file)
    monkeypatch.setattr(links, "_fwd", {})
    monkeypatch.setattr(links, "_ephemeral_refs", {})
    monkeypatch.setattr(links, "iroh_exe", lambda: None)

    entered = asyncio.Event()
    release = asyncio.Event()

    async def first():
        async with links.ephemeral_forward(KY):
            entered.set()
            await release.wait()

    t1 = asyncio.create_task(first())
    await entered.wait()
    async with links.ephemeral_forward(KY):
        assert closed == []
    assert closed == []
    release.set()
    await t1
    assert closed == [KY]

    # Stale ctl_pid in _fwd must not be reused.
    links._fwd[KX] = {"url": "http://127.0.0.1:29999", "proc": None, "daemon": True, "ctl_pid": 1111}
    async with links.ephemeral_forward(KX) as url:
        assert url == f"http://127.0.0.1:{links.preferred_port(KX)}"


def test_iroh_only_host_routes_immediately_when_forward_open(tmp_path, monkeypatch):
    p = tmp_path / "inventory.toml"
    key = "f" * 64
    p.write_text(f'[hosts.onlyiroh]\niroh = "{key}"\n')
    monkeypatch.setattr(config, "INVENTORY", str(p))
    monkeypatch.setattr(config, "HOST_NAME", "me")
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(links, "_fwd", {key: {"url": "http://127.0.0.1:24444", "proc": None, "daemon": True}})
    monkeypatch.setattr(links, "_route", {})
    h = by_name()["onlyiroh"]
    assert h["url"] == "http://127.0.0.1:24444" and h["via"] == "iroh"

