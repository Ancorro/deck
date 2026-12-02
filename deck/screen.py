"""The Screen tab: the VNC server and its bridge, and the phone screen (a virtual monitor on a Windows or WSL host)."""
import json
import os
import socket
import subprocess
from pathlib import Path

from . import config, store


def screen() -> dict:
    """Screen tab config. The VNC server is loopback-only; the bridge is served on this origin at `path`."""
    cfg = store.read_json(Path(config.VNC_FILE), None)
    if not isinstance(cfg, dict):
        return {"enabled": False}
    return {"enabled": True, "path": cfg.get("path", "/vnc/websockify"), "password": cfg.get("password", ""),
            "bridge": bool(cfg.get("bridge"))}


def vnc_bridge() -> str:
    """websockify's local address from vnc.json, or "" (none: the Screen tab isn't served over iroh)."""
    cfg = store.read_json(Path(config.VNC_FILE), {})
    return str(cfg.get("bridge", "")) if isinstance(cfg, dict) else ""


SCHTASKS = "/mnt/c/Windows/System32/schtasks.exe"
VNC_HOOK_SECONDS = 120  # how long a vnc.json vnc_on/vnc_off command may take (it may start a whole desktop)


def vnc_service(state: str) -> bool:
    """Start ("on") or stop ("off") the VNC server using vnc.json hook or scheduled task."""
    cfg = store.read_json(Path(config.VNC_FILE), {})
    hook = cfg.get(f"vnc_{state}") if isinstance(cfg, dict) else None
    if isinstance(hook, list) and hook and all(isinstance(a, str) for a in hook):
        try:
            subprocess.run([os.path.expanduser(a) for a in hook], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=VNC_HOOK_SECONDS, **config.OWN_CONSOLE)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return True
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


POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
PHONESCREEN = Path(__file__).parent / "win" / "phonescreen.ps1"


def phone_screen(action: str = "status", w: int = 0, h: int = 0) -> dict | list | None:
    """Screen tab's phone screen: a portrait virtual monitor on a Windows or WSL host."""
    if config.WINDOWS:
        root = os.environ.get("SystemRoot", "C:/Windows")
        ps, win = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"), str(PHONESCREEN)
    else:
        ps = POWERSHELL
        if not os.path.exists(ps):
            return None
        win = subprocess.run(["wslpath", "-w", str(PHONESCREEN)], capture_output=True, text=True,
                             encoding="utf-8", errors="replace").stdout.strip()
    args = [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", win, action]
    if action in ("on", "move"):
        args += [str(int(w)), str(int(h))]
    r = subprocess.run(args, capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace",
                       **config.OWN_CONSOLE)
    out = r.stdout.strip().splitlines()
    try:
        return json.loads(out[-1])
    except (IndexError, ValueError):
        if action == "status":
            return None
        said = (r.stderr or r.stdout).strip()
        raise RuntimeError(said.splitlines()[0] if said else "phone screen failed") from None
