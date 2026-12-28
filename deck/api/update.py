"""Update this host to the newest Deck (and deck-iroh) and restart safely."""
import asyncio
import contextlib
import hashlib
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from aiohttp import web

from ..agents import agent_programs
from ..core import config
from ..hosts import links

LAUNCHD_LABEL = "dev.deck.server"
IROH_LAUNCHD_LABEL = "dev.deck.iroh"
IROH_RELEASE_BASE = "https://github.com/Ancorro/deck/releases"
_running_commit: str | None = None
_TOML_VER_RE = re.compile(r'(?m)^version\s*=\s*"([^"]+)"')
_BIN_VER_RE = re.compile(r"deck-iroh\s+(\S+)")
_WIN_ZIP_RE = re.compile(r"deck-v[^/\s]+-windows\.zip")


def running_commit() -> str:
    global _running_commit
    if _running_commit is None:
        try:
            r = subprocess.run(["git", "-C", str(config.REPO), "rev-parse", "--short", "HEAD"], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=5, **config.OWN_CONSOLE)
            _running_commit = r.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            _running_commit = ""
    return _running_commit


def cleanup_old_iroh(exe: str | Path | None = None) -> None:
    target = Path(exe) if exe else (Path(p) if (p := links.iroh_exe()) else None)
    if target is None or not target.parent.is_dir():
        return
    for old in target.parent.glob(f"{target.name}*.old"):
        try:
            old.unlink()
        except OSError:
            pass


def expected_iroh_version(repo: Path | None = None) -> str:
    cargo = (repo or config.REPO) / "tunnel" / "Cargo.toml"
    try:
        text = cargo.read_text(encoding="utf-8")
    except OSError:
        return ""
    m = _TOML_VER_RE.search(text)
    return m.group(1).strip() if m else ""


def installed_iroh_version(exe: str | Path | None = None) -> str:
    path = str(exe) if exe else (links.iroh_exe() or "")
    if not path or not os.path.isfile(path):
        return ""
    try:
        r = subprocess.run([path, "--version"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=5, **config.OWN_CONSOLE)
    except (OSError, subprocess.SubprocessError):
        return ""
    if r.returncode != 0:
        return ""
    m = _BIN_VER_RE.search((r.stdout or "").strip())
    return m.group(1).strip() if m else ""


def _iroh_asset_name() -> str:
    machine = platform.machine().lower()
    if sys.platform == "win32":
        return "deck-iroh-windows-x86_64.exe"
    if sys.platform == "darwin":
        arch = "arm64" if machine in ("arm64", "aarch64") else "x86_64"
        return f"deck-iroh-macos-{arch}"
    arch = "aarch64" if machine in ("arm64", "aarch64") else "x86_64"
    return f"deck-iroh-linux-{arch}"


def _default_download(url: str, dst: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "deck-updater"})
    with urllib.request.urlopen(req, timeout=60) as r:
        dst.write_bytes(r.read())


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_checksums(text: str, filename: str) -> str:
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == filename:
            return parts[0].lower()
    return ""


def _find_windows_zip_checksum(text: str) -> tuple[str, str]:
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and _WIN_ZIP_RE.fullmatch(parts[-1].lstrip("*")):
            return parts[-1].lstrip("*"), parts[0].lower()
    return "", ""


def _swap_binary(staged: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        old = dst.with_name(dst.name + ".old")
        if old.exists():
            try:
                old.unlink()
            except OSError:
                old = dst.with_name(f"{dst.name}.{os.getpid()}.old")
        moved_old = False
        if dst.exists():
            os.replace(dst, old)
            moved_old = True
        try:
            os.replace(staged, dst)
        except OSError:
            if moved_old:
                with contextlib.suppress(OSError):
                    os.replace(old, dst)
            raise
    else:
        os.chmod(staged, 0o755)
        os.replace(staged, dst)


def _fetch_win_zip(
    base: str,
    zip_name: str,
    zip_want: str,
    tmp: Path,
    fetch: Callable[[str, Path], None],
) -> tuple[bool, str]:
    zip_path = tmp / zip_name
    try:
        fetch(f"{base}/{zip_name}", zip_path)
    except (OSError, urllib.error.URLError):
        return False, ""
    if _sha256_file(zip_path).lower() != zip_want:
        return False, f"checksum mismatch for {zip_name}"
    try:
        with zipfile.ZipFile(zip_path) as zf:
            zf.extract("deck-iroh.exe", tmp)
    except (KeyError, zipfile.BadZipFile, OSError):
        return False, f"deck-iroh.exe missing in {zip_name}"
    return True, ""


def _fetch_release_binary(
    base: str,
    asset: str,
    tmp: Path,
    staged: Path,
    fetch: Callable[[str, Path], None],
) -> tuple[bool, str]:
    sums_path = tmp / "SHA256SUMS"
    try:
        fetch(f"{base}/SHA256SUMS", sums_path)
        sums_text = sums_path.read_text(encoding="utf-8", errors="replace")
    except (OSError, urllib.error.URLError, ValueError):
        return False, ""
    want = _parse_checksums(sums_text, asset)
    if want:
        try:
            fetch(f"{base}/{asset}", staged)
        except (OSError, urllib.error.URLError):
            return False, ""
        if _sha256_file(staged).lower() != want:
            return False, f"checksum mismatch for {asset}"
        return True, ""
    if sys.platform == "win32":
        zip_name, zip_want = _find_windows_zip_checksum(sums_text)
        if zip_name:
            return _fetch_win_zip(base, zip_name, zip_want, tmp, fetch)
    return False, ""


def stage_and_swap_iroh(
    target_version: str,
    *,
    exe_path: Path | None = None,
    download_fn: Callable[[str, Path], None] | None = None,
    smoke_fn: Callable[[Path], str] | None = None,
) -> tuple[bool, str]:
    """Download, checksum-verify, smoke-test, and swap deck-iroh safely."""
    if not target_version:
        return False, ""
    dst = exe_path or (Path(p) if (p := links.iroh_exe()) else (
        (config.REPO.parent / "deck-iroh.exe") if config.WINDOWS else (config.HOME / ".local/bin/deck-iroh")
    ))
    dst.parent.mkdir(parents=True, exist_ok=True)
    fetch = download_fn or _default_download
    smoke = smoke_fn or installed_iroh_version
    asset = _iroh_asset_name()
    rel_urls = [f"{IROH_RELEASE_BASE}/latest/download", f"{IROH_RELEASE_BASE}/download/v{target_version}"]
    with tempfile.TemporaryDirectory(prefix=".deck-iroh-upd-", dir=dst.parent) as td:
        tmp = Path(td)
        staged = tmp / ("deck-iroh.exe" if sys.platform == "win32" else "deck-iroh")
        fetched = False
        for base in rel_urls:
            ok, err = _fetch_release_binary(base, asset, tmp, staged, fetch)
            if err:
                return False, err
            if ok:
                fetched = True
                break
        if not fetched:
            return False, f"no release binary for {target_version}"
        if sys.platform != "win32":
            os.chmod(staged, 0o755)
        ver = smoke(staged)
        if not ver or ver != target_version:
            return False, f"staged binary version mismatch ({ver or 'failed'} != {target_version})"
        _swap_binary(staged, dst)
        return True, f"updated deck-iroh to {target_version}"


def maybe_upgrade_iroh(*, install_missing: bool = False) -> tuple[bool, str]:
    exe = links.iroh_exe()
    if not exe and not install_missing:
        return False, ""
    if exe:
        cleanup_old_iroh(exe)
    want = expected_iroh_version()
    have = installed_iroh_version(exe) if exe else ""
    if not want or have == want:
        return False, ""
    return stage_and_swap_iroh(want, exe_path=Path(exe) if exe else None)


def _schedule_iroh_shutdown_fallback() -> None:
    ctl = str(config.IROH_CTL)
    code = (
        "import json, time, urllib.request; "
        "time.sleep(2); "
        f"c = json.load(open({ctl!r}, encoding='utf-8')); "
        "req = urllib.request.Request(f'http://127.0.0.1:{c[\"port\"]}/shutdown', method='POST', "
        "data=b'{}', headers={'Authorization': 'Bearer ' + c['token']}); "
        "urllib.request.urlopen(req, timeout=3).read()"
    )
    kw: dict[str, Any] = {"creationflags": config.DETACHED} if sys.platform == "win32" else {"start_new_session": True}
    subprocess.Popen(
        [sys.executable, "-c", code],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw,
    )


def schedule_iroh_restart() -> None:
    """Trigger a detached delayed restart so HTTP responses flush before deck-iroh bounces."""
    if sys.platform == "win32":
        ctl_ps = str(config.IROH_CTL).replace("'", "''")
        ps = (
            "Start-Sleep -Seconds 2; "
            "if (Get-ScheduledTask -TaskName 'Deck Iroh' -ErrorAction SilentlyContinue) { "
            "Stop-ScheduledTask -TaskName 'Deck Iroh' -ErrorAction SilentlyContinue; "
            "for ($i = 0; $i -lt 20; $i++) { "
            "if ((Get-ScheduledTask -TaskName 'Deck Iroh').State -ne 'Running') { break }; "
            "Start-Sleep -Milliseconds 250 }; "
            "Start-ScheduledTask -TaskName 'Deck Iroh' "
            f"}} elseif (Test-Path '{ctl_ps}') {{ "
            f"$c = Get-Content -Raw '{ctl_ps}' | ConvertFrom-Json; "
            "Invoke-RestMethod -Method Post -Uri ('http://127.0.0.1:' + $c.port + '/shutdown') "
            "-Headers @{ Authorization = 'Bearer ' + $c.token } -Body '{}' -TimeoutSec 3 | Out-Null }"
        )
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=config.DETACHED,
        )
        return
    if os.environ.get("XPC_SERVICE_NAME") == LAUNCHD_LABEL:
        cmd = f"sleep 2; launchctl kickstart -k gui/{os.getuid()}/{IROH_LAUNCHD_LABEL}"
        subprocess.Popen(["sh", "-c", cmd], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return
    if shutil.which("systemctl"):
        try:
            active = subprocess.run(
                ["systemctl", "--user", "is-active", "--quiet", "deck-iroh"],
                timeout=3, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            active = None
        if active is not None and active.returncode == 0:
            if shutil.which("systemd-run"):
                try:
                    subprocess.Popen(
                        ["systemd-run", "--user", "--on-active=2", "systemctl", "--user", "restart", "deck-iroh"],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                    return
                except OSError:
                    pass
            subprocess.Popen(
                ["sh", "-c", "sleep 2; systemctl --user restart deck-iroh"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return
    if config.IROH_CTL.is_file():
        _schedule_iroh_shutdown_fallback()


async def update_status(_request: web.Request) -> web.Response:
    info = await links.daemon_info()
    return web.json_response({
        "host": config.HOST_NAME,
        "commit": await asyncio.to_thread(running_commit),
        "pid": os.getpid(),
        "iroh_version": await asyncio.to_thread(installed_iroh_version),
        "iroh_pid": int(info["pid"]) if info and isinstance(info.get("pid"), int) else None,
    })


async def update_deck(_request: web.Request) -> web.Response:
    async def git(*args: str) -> tuple[int | None, str]:
        p = await asyncio.create_subprocess_exec("git", "-C", str(config.REPO), *args, stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.STDOUT, **config.OWN_CONSOLE)
        out = (await p.communicate())[0].decode("utf-8", "replace").strip()
        return p.returncode, out

    old = _running_commit if _running_commit is not None else (await git("rev-parse", "--short", "HEAD"))[1]
    code, out = await git("pull", "--ff-only", "-q")
    if code:
        return web.json_response({"error": out or "git pull failed"}, status=500)
    new = (await git("rev-parse", "--short", "HEAD"))[1]
    iroh_swapped, iroh_note = await asyncio.to_thread(maybe_upgrade_iroh)
    body: dict[str, Any] = {
        "host": config.HOST_NAME,
        "old": old,
        "new": new,
        "restarting": new != old,
    }
    if iroh_swapped:
        body["iroh_restarting"] = True
    if iroh_note:
        body["iroh_note"] = iroh_note
    loop = asyncio.get_running_loop()
    if iroh_swapped:
        loop.call_later(0.1, schedule_iroh_restart)
    if new != old:
        loop.call_later(0.5, restart_windows if config.WINDOWS else restart_unix)
    elif installing := await asyncio.to_thread(agent_programs.ensure_acp_adapters_bg):
        body["installing_acp"] = installing
    return web.json_response(body)


def restart_unix() -> None:
    if os.environ.get("XPC_SERVICE_NAME") == LAUNCHD_LABEL:
        signal.raise_signal(signal.SIGINT)
    elif sys.platform != "win32" and shutil.which("systemctl"):
        subprocess.Popen(["systemctl", "--user", "restart", "deck"])


def restart_windows() -> None:
    if not os.environ.get("DECK_SUPERVISED"):
        uv = config.REPO.parent / "uv.exe"
        log_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "deck"
        log_dir.mkdir(parents=True, exist_ok=True)
        with open(log_dir / "server.log", "a", encoding="utf-8") as log:
            subprocess.Popen([str(uv) if uv.exists() else "uv", "run", "--no-project", "--python", "3.12", "--with",
                              "aiohttp", "--with", "qrcode", "--with", "pywinpty", "python", "-m", "deck.server"],
                             cwd=config.REPO, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             creationflags=config.NEW_GROUP)
    signal.raise_signal(signal.SIGINT)


def routes() -> list[web.AbstractRouteDef]:
    return [
        web.get("/api/update", update_status),
        web.post("/api/update", update_deck),
    ]
