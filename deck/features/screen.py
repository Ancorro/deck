import json
import os
import socket
import subprocess
from pathlib import Path
from typing import Any, cast

from ..core import config, store

SCHTASKS = "/mnt/c/Windows/System32/schtasks.exe"
VNC_HOOK_SECONDS = 120
POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
PHONESCREEN = Path(__file__).parent.parent / "win" / "phonescreen.ps1"
_VNC_CACHE: store.FileCache[dict[str, Any] | None] = store.FileCache()


def _vnc_cfg() -> dict[str, Any] | None:
    def _read(p: Path) -> dict[str, Any] | None:
        cfg = store.read_json(p, None)
        return cast(dict[str, Any], cfg) if isinstance(cfg, dict) else None
    return _VNC_CACHE.get(Path(config.VNC_FILE), _read)


def screen() -> dict[str, Any]:
    d = _vnc_cfg()
    if d is None:
        return {"enabled": False}
    return {"enabled": True, "path": d.get("path", "/vnc/websockify"), "password": d.get("password", ""),
            "bridge": bool(d.get("bridge"))}


def vnc_bridge() -> str:
    d = _vnc_cfg()
    return str(d.get("bridge", "")) if d is not None else ""


def vnc_service(state: str) -> bool:
    d = _vnc_cfg() or {}
    hook = d.get(f"vnc_{state}")
    if isinstance(hook, list) and hook and all(isinstance(a, str) for a in cast(list[Any], hook)):
        try:
            r = subprocess.run([os.path.expanduser(a) for a in cast(list[str], hook)], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=VNC_HOOK_SECONDS, **config.OWN_CONSOLE)
            return r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False
    exe = os.path.join(os.environ.get("SystemRoot", "C:/Windows"), "System32", "schtasks.exe") if config.WINDOWS else SCHTASKS
    if not os.path.exists(exe):
        return False
    r = subprocess.run([exe, "/run", "/tn", f"Deck VNC {state}"], capture_output=True, text=True, timeout=15,
                       encoding="utf-8", errors="replace", **config.OWN_CONSOLE)
    return r.returncode == 0


def vnc_listening(addr: str = "127.0.0.1:5900") -> bool:
    host, _, port = addr.rpartition(":")
    try:
        socket.create_connection((host, int(port)), timeout=0.5).close()
        return True
    except OSError:
        return False


def phone_screen(action: str = "status", w: int = 0, h: int = 0) -> dict[str, Any] | list[Any] | None:
    if config.WINDOWS:
        root = os.environ.get("SystemRoot", "C:/Windows")
        ps, win = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"), str(PHONESCREEN)
    else:
        ps = POWERSHELL
        if not os.path.exists(ps):
            return None
        win = subprocess.run(["wslpath", "-w", str(PHONESCREEN)], capture_output=True, text=True,
                             timeout=5, encoding="utf-8", errors="replace").stdout.strip()
    args = [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", win, action]
    if action in ("on", "move"):
        args += [str(int(w)), str(int(h))]
    r = subprocess.run(args, capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace",
                       **config.OWN_CONSOLE)
    out = r.stdout.strip().splitlines()
    try:
        return cast(dict[str, Any] | list[Any], json.loads(out[-1]))
    except (IndexError, ValueError):
        if action == "status":
            return None
        said = (r.stderr or r.stdout).strip()
        raise RuntimeError(said.splitlines()[0] if said else "phone screen failed") from None
