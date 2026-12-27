import os
import re
import subprocess
import threading
import time
from pathlib import Path

from ..core import config

_lock = threading.Lock()
_projects: dict[str, tuple[float, str]] = {}
_ORIGIN_RE = re.compile(r"^(?:[a-z][a-z0-9+.-]*://(?:[^@/]+@)?([^/:]+)(?::\d+)?/|[\w.-]+@([^:/]+):)(.+?)(?:\.git)?/*$", re.I)


def project_of(folder: str) -> str:
    if not folder:
        return ""
    native = config.win_path(os.path.expanduser(folder))
    cache_key = os.path.normcase(os.path.normpath(native))
    now = time.time()
    with _lock:
        hit = _projects.get(cache_key)
        if hit and now - hit[0] < 60:
            return hit[1]
    key = ""
    try:
        r = subprocess.run(["git", "-C", native, "remote", "get-url", "origin"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=5, **config.OWN_CONSOLE)
        url = r.stdout.strip() if r.returncode == 0 else ""
        m = _ORIGIN_RE.match(url)
        if m:
            key = f"{m[1] or m[2]}/{m[3]}".lower()
        else:
            r = subprocess.run(["git", "-C", native, "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=5, **config.OWN_CONSOLE)
            root = Path(r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else native).resolve()
            home_res = config.home_resolved()
            if root.is_relative_to(home_res) and root not in (home_res, Path(config.WORK).resolve()):
                key = "~/" + root.relative_to(home_res).as_posix()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    with _lock:
        if cache_key not in _projects and len(_projects) >= 512:
            _projects.pop(next(iter(_projects)))
        _projects[cache_key] = (time.time(), key)
    return key
