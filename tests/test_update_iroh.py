import asyncio
import hashlib
import importlib.util
import sys
import zipfile
from pathlib import Path

import pytest
from aiohttp import web

from deck.api import update


def _load_script(name: str):
    from importlib.machinery import SourceFileLoader

    path = Path(__file__).resolve().parent.parent / "deploy" / name
    loader = SourceFileLoader(name.replace("-", "_"), str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_expected_and_staged_iroh_upgrade_with_swap(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "tunnel").mkdir(parents=True)
    (repo / "tunnel" / "Cargo.toml").write_text('[package]\nname = "deck-tunnel"\nversion = "0.2.0"\n')
    assert update.expected_iroh_version(repo) == "0.2.0"

    asset_bytes = b"fake-iroh-0.2.0-binary"
    sha = hashlib.sha256(asset_bytes).hexdigest()
    asset = update._iroh_asset_name()
    seen_staged_parents = []

    def fake_download(url: str, dst: Path) -> None:
        if url.endswith("SHA256SUMS"):
            dst.write_text(f"{sha}  {asset}\n")
        elif url.endswith(asset):
            dst.write_bytes(asset_bytes)
        else:
            raise OSError("404")

    def fake_smoke(staged: Path) -> str:
        seen_staged_parents.append(staged.parent.parent)
        return "0.2.0"

    exe = tmp_path / ("deck-iroh.exe" if sys.platform == "win32" else "deck-iroh")
    exe.write_bytes(b"old-binary")
    swapped, note = update.stage_and_swap_iroh(
        "0.2.0", exe_path=exe, download_fn=fake_download, smoke_fn=fake_smoke
    )
    assert swapped is True and "0.2.0" in note
    assert seen_staged_parents == [exe.parent]
    assert exe.read_bytes() == asset_bytes
    if sys.platform == "win32":
        assert exe.with_name(exe.name + ".old").read_bytes() == b"old-binary"


def test_staged_iroh_rejects_bad_checksum(tmp_path):
    asset = update._iroh_asset_name()

    def fake_download(url: str, dst: Path) -> None:
        if url.endswith("SHA256SUMS"):
            dst.write_text(f"{'0' * 64}  {asset}\n")
        else:
            dst.write_bytes(b"tampered")

    exe = tmp_path / ("deck-iroh.exe" if sys.platform == "win32" else "deck-iroh")
    exe.write_bytes(b"keep-me")
    swapped, note = update.stage_and_swap_iroh(
        "0.2.0", exe_path=exe, download_fn=fake_download, smoke_fn=lambda p: "0.2.0"
    )
    assert swapped is False and "checksum" in note
    assert exe.read_bytes() == b"keep-me"


async def test_api_update_upgrades_iroh_even_when_git_unchanged(aiohttp_client, monkeypatch):
    scheduled = []

    class FakeProc:
        returncode = 0

        async def communicate(self):
            return b"abc123\n", b""

    async def fake_exec(*args, **kwargs):
        return FakeProc()

    monkeypatch.setattr(update, "_running_commit", "abc123")
    monkeypatch.setattr(update.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(update, "maybe_upgrade_iroh", lambda: (True, "updated deck-iroh to 0.2.0"))
    monkeypatch.setattr(update, "schedule_iroh_restart", lambda: scheduled.append(True))

    app = web.Application()
    app.add_routes(update.routes())
    client = await aiohttp_client(app)
    r = await client.post("/api/update")
    assert r.status == 200
    body = await r.json()
    assert body["restarting"] is False and body["iroh_restarting"] is True
    assert not scheduled
    await asyncio.sleep(0.2)
    assert scheduled == [True]


def test_swap_binary_windows_rollback_and_cleanup(tmp_path, monkeypatch):
    dst = tmp_path / "deck-iroh.exe"
    staged = tmp_path / "staged.exe"
    dst.write_bytes(b"original")
    staged.write_bytes(b"replacement")
    real_replace = update.os.replace

    def fail_staged_replace(src, target):
        if Path(src) == staged:
            raise OSError("simulated swap failure")
        return real_replace(src, target)

    monkeypatch.setattr(update.sys, "platform", "win32")
    monkeypatch.setattr(update.os, "replace", fail_staged_replace)
    with pytest.raises(OSError, match="simulated"):
        update._swap_binary(staged, dst)
    assert dst.read_bytes() == b"original"

    old1 = tmp_path / "deck-iroh.exe.old"
    old2 = tmp_path / "deck-iroh.exe.99999.old"
    old1.write_bytes(b"old1")
    old2.write_bytes(b"old2")
    update.cleanup_old_iroh(dst)
    assert dst.exists() and not old1.exists() and not old2.exists()


def test_windows_zip_fallback_matches_deck_release_tag(tmp_path, monkeypatch):
    zip_src = tmp_path / "deck-v0.9.0-windows.zip"
    payload = b"windows-iroh-0.2.0"
    with zipfile.ZipFile(zip_src, "w") as zf:
        zf.writestr("deck-iroh.exe", payload)
    zip_bytes = zip_src.read_bytes()
    zip_sha = hashlib.sha256(zip_bytes).hexdigest()

    monkeypatch.setattr(update.sys, "platform", "win32")

    def fake_download(url: str, dst: Path) -> None:
        if "/latest/download/SHA256SUMS" in url:
            dst.write_text(f"{zip_sha}  deck-v0.9.0-windows.zip\n")
        elif "/latest/download/deck-v0.9.0-windows.zip" in url:
            dst.write_bytes(zip_bytes)
        else:
            raise OSError("404")

    exe = tmp_path / "deck-iroh.exe"
    exe.write_bytes(b"old")
    swapped, note = update.stage_and_swap_iroh(
        "0.2.0", exe_path=exe, download_fn=fake_download, smoke_fn=lambda p: "0.2.0"
    )
    assert swapped is True and "0.2.0" in note
    assert exe.read_bytes() == payload


def test_release_workflow_publishes_standalone_windows_iroh_and_maybe_upgrade(tmp_path, monkeypatch):
    wf = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "release.yml"
    assert "cp dl/deck-iroh-windows/deck-iroh.exe out/deck-iroh-windows-x86_64.exe" in wf.read_text(encoding="utf-8")

    called = []
    monkeypatch.setattr(update.links, "iroh_exe", lambda: None)
    monkeypatch.setattr(update, "expected_iroh_version", lambda: "0.2.0")
    monkeypatch.setattr(update, "stage_and_swap_iroh", lambda ver, exe_path=None: (called.append((ver, exe_path)), (True, "ok"))[1])
    assert update.maybe_upgrade_iroh() == (False, "")
    assert not called
    assert update.maybe_upgrade_iroh(install_missing=True) == (True, "ok")
    assert called == [("0.2.0", None)]


async def test_api_update_status_and_wait_until_back_readiness(aiohttp_client, monkeypatch):
    async def fake_daemon_info():
        return {"pid": 4321, "version": "0.2.0"}

    monkeypatch.setattr(update, "_running_commit", "newsha")
    monkeypatch.setattr(update, "installed_iroh_version", lambda: "0.2.0")
    monkeypatch.setattr(update.links, "daemon_info", fake_daemon_info)

    app = web.Application()
    app.add_routes(update.routes())
    client = await aiohttp_client(app)
    r = await client.get("/api/update")
    assert r.status == 200
    body = await r.json()
    assert body["commit"] == "newsha" and body["iroh_version"] == "0.2.0"
    assert body["iroh_pid"] == 4321 and isinstance(body["pid"], int)

    mod = _load_script("update-all")
    sleeps = []
    statuses = iter([
        {"commit": "oldsha", "pid": 100, "iroh_pid": 200},
        {"commit": "newsha", "pid": 101, "iroh_pid": 200},
        {"commit": "newsha", "pid": 101, "iroh_pid": 201},
    ])
    monkeypatch.setattr(mod.time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(mod, "fetch_hosts", lambda: [{"name": "host-a", "current": True}])
    monkeypatch.setattr(mod, "fetch_status", lambda _url: next(statuses))

    expect = {"host-a": {"deck": True, "commit": "newsha", "old_pid": 100, "iroh": True, "old_iroh_pid": 200}}
    mod.wait_until_back(expect, timeout=10.0)
    assert not expect
    assert sleeps[0] == 4.0 and len(sleeps) == 3

    sleeps.clear()
    monkeypatch.setattr(mod, "fetch_status", lambda _url: {"commit": "newsha", "pid": 102, "iroh_pid": 201})
    deck_only = {"host-a": {"deck": True, "commit": "newsha", "old_pid": 101, "iroh": False, "old_iroh_pid": 201}}
    mod.wait_until_back(deck_only, timeout=10.0)
    assert not deck_only and sleeps == [1.5]


def test_update_all_orders_remote_hosts_before_current():
    mod = _load_script("update-all")
    hosts = [
        {"name": "host-a", "current": True},
        {"name": "server-b", "current": False},
        {"name": "spot-1", "current": False, "temp": True},
        {"name": "laptop-c", "current": False},
    ]
    assert [h["name"] for h in mod.ordered_hosts(hosts)] == ["server-b", "laptop-c", "host-a"]


def test_update_all_exits_nonzero_on_timeout_and_polls_fallback_url(monkeypatch):
    mod = _load_script("update-all")
    assert mod._host_base_url({"name": "peer", "iroh": "a" * 64, "via": "tailscale", "url": "https://peer.example"}) == (
        "https://peer.example"
    )
    monkeypatch.setattr(mod, "fetch_hosts", lambda: [{"name": "host-a", "current": True}])
    monkeypatch.setattr(mod, "_update_host", lambda _h: (True, {"deck": True, "commit": "new", "old_pid": 1}))

    def fake_wait(expect, timeout=45.0, initial_wait=None):
        assert "host-a" in expect

    monkeypatch.setattr(mod, "wait_until_back", fake_wait)
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0})())
    assert mod.main() == 1


def test_install_sh_creates_systemd_dir_before_copying_iroh_service():
    text = (Path(__file__).resolve().parent.parent / "deploy" / "install.sh").read_text(encoding="utf-8")
    mk_pos = text.index('mkdir -p "$HOME/.config/systemd/user"')
    cp_pos = text.index('cp "$DECK/deploy/deck-iroh.service" "$HOME/.config/systemd/user/deck-iroh.service"')
    assert mk_pos < cp_pos
