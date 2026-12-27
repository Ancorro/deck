import json
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any, cast

from ..core import config

SIGNIN_PAGE = "chrome://settings/syncSetup"


def profile() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", str(config.HOME))) / "deck" / "chrome"


def chrome() -> str:
    for env, rel in (("ProgramFiles", "Google/Chrome/Application/chrome.exe"),
                     ("ProgramFiles(x86)", "Google/Chrome/Application/chrome.exe"),
                     ("LOCALAPPDATA", "Google/Chrome/Application/chrome.exe"),
                     ("ProgramFiles(x86)", "Microsoft/Edge/Application/msedge.exe"),
                     ("ProgramFiles", "Microsoft/Edge/Application/msedge.exe")):
        if (d := os.environ.get(env)) and (p := Path(d) / rel).is_file():
            return str(p)
    for name in ("google-chrome", "google-chrome-stable", "chromium", "microsoft-edge"):
        if p := shutil.which(name):
            return p
    return ""


def signed_in_account(prof: Path | None = None) -> str:
    try:
        prefs = json.loads(((prof or profile()) / "Default" / "Preferences").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    accounts = cast(dict[str, Any], prefs).get("account_info") if isinstance(prefs, dict) else None
    for acct in cast(list[Any], accounts) if isinstance(accounts, list) else []:
        if isinstance(acct, dict) and (email := cast(dict[str, Any], acct).get("email")):
            return str(email)
    return ""


def status() -> dict[str, Any]:
    return {"installed": bool(chrome()), "account": signed_in_account()}


def cdp_port() -> int:
    v = os.environ.get("DECK_CHROME_CDP_PORT", "").strip().lower()
    if v in ("0", "off", "false"):
        return 0
    return int(v) if v.isdigit() and 0 < int(v) < 65536 else 9224


def _new_tab(port: int, url: str) -> bool:
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?{url}", method="PUT")
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status == 200
    except OSError:
        return False


def open_signin() -> None:
    port = cdp_port()
    if not port:
        raise ValueError("the Chrome window's DevTools port is off (DECK_CHROME_CDP_PORT)")
    if _new_tab(port, SIGNIN_PAGE):
        return
    exe = chrome()
    if not exe:
        raise ValueError("Chrome (or Edge) isn't installed on this PC")
    subprocess.Popen([exe, f"--app=http://127.0.0.1:{config.PORT}/?pc", f"--user-data-dir={profile()}",
                      "--no-first-run", "--no-default-browser-check", "--window-size=1500,950",
                      f"--remote-debugging-port={port}", "--remote-debugging-address=127.0.0.1"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(40):
        time.sleep(0.25)
        if _new_tab(port, SIGNIN_PAGE):
            return
    raise ValueError("the Chrome window didn't answer on its DevTools port")
