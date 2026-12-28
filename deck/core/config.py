import os
import platform
import re
import subprocess
import sys
from pathlib import Path
from typing import TypedDict


class _OwnConsole(TypedDict, total=False):
    creationflags: int

PREFIX = "deck-"
HOME = Path.home()
DATA = Path(os.environ.get("DECK_DATA", HOME / ".config" / "deck"))


def _load_env_file() -> None:
    try:
        lines = (DATA / "env").read_text().splitlines()
    except FileNotFoundError:
        return
    for line in lines:
        k, sep, v = line.strip().partition("=")
        if sep and k.startswith("DECK_") and k not in os.environ:
            os.environ[k] = v


_load_env_file()
WORK = os.environ.get("DECK_WORK", str(HOME / "work"))
KEYS_DIR = os.path.join(WORK, "deck-keys")
UI_DIR = os.path.join(WORK, "deck-ui")
HOST_NAME = os.environ.get("DECK_HOST_NAME") or platform.node()
TEMP = os.environ.get("DECK_TEMP", "") == "1"
NOTES = Path(os.path.expanduser(os.environ.get("DECK_NOTES", str(HOME / "deck-notes"))))
INVENTORY = os.environ.get("DECK_INVENTORY", str(NOTES / "inventory.toml"))
BRAIN = os.path.expanduser(os.environ.get("DECK_BRAIN", "").strip())
SKILLS = Path(os.path.expanduser(os.environ.get("DECK_SKILLS", str(DATA / "skills"))))
VNC_FILE = os.environ.get("DECK_VNC_FILE", str(DATA / "vnc.json"))
COMPUTER_FILE = os.environ.get("DECK_COMPUTER_FILE", str(DATA / "computer.json"))

WINDOWS = sys.platform == "win32"
if sys.platform == "win32":
    _kit = Path(os.environ.get("DECK_MSYS", Path(__file__).parent.parent.parent / "msys")) / "usr" / "bin"
    TMUX = str(_kit / "tmux.exe")
    BASH = (_kit / "bash.exe").as_posix()
    _local = os.environ.get("LOCALAPPDATA", str(HOME))
    _extra = [str(HOME / ".local" / "bin"), os.path.join(os.environ.get("APPDATA", ""), "npm"),
              str(HOME / ".pi" / "agent" / "bin")]
    _inherited = [p for p in os.environ.get("PATH", "").split(os.pathsep)
                  if p and not re.search(r"[\\/]uv[\\/]cache[\\/]|[\\/]deck[\\/]server[\\/]\.venv", p, re.I)]
    _seen: set[str] = set()
    _merged: list[str] = []
    for _p in [str(_kit), *_inherited, *_extra]:
        if not _p:
            continue
        _key = os.path.normcase(os.path.normpath(_p))
        if _key not in _seen:
            _seen.add(_key)
            _merged.append(_p)
    os.environ.pop("VIRTUAL_ENV", None)
    os.environ.update({
        "PATH": os.pathsep.join(_merged),
        "HOME": str(HOME),
        "TMUX_TMPDIR": os.path.join(_local, "deck", "tmux"),
        "MSYS": "noglob",
        "MSYS2_PATH_TYPE": "inherit",
        "CHERE_INVOKING": "1",
        "LANG": os.environ.get("LANG") or "C.UTF-8",
    })
    os.makedirs(os.environ["TMUX_TMPDIR"], exist_ok=True)
    _git_bash = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe"
    if _git_bash.exists():
        os.environ.setdefault("CLAUDE_CODE_GIT_BASH_PATH", str(_git_bash))
else:
    TMUX = "tmux"
    BASH = "bash"
OWN_CONSOLE: _OwnConsole = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
# Windows creation flags for programs that outlive this server.
NEW_GROUP = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
DETACHED = NEW_GROUP | subprocess.DETACHED_PROCESS if sys.platform == "win32" else 0
CHAT_DIR = DATA / "chat"


HOST = os.environ.get("DECK_HOST", "127.0.0.1")
PORT = int(os.environ.get("DECK_PORT", "8787"))
TUNNEL_PORT = int(os.environ.get("DECK_TUNNEL_PORT", str(PORT + 1)))
TRANSCRIBE_URL = os.environ.get("DECK_TRANSCRIBE_URL", "").strip()
TRANSCRIBE_WS_URL = os.environ.get("DECK_TRANSCRIBE_WS_URL", "").strip()
TRANSCRIBE_CMD = os.environ.get("DECK_TRANSCRIBE_CMD", "").strip()
TEMP_HOST_CMD = os.environ.get("DECK_TEMP_HOST_CMD", "").strip()
IROH_ID = DATA / "iroh.id"
IROH_CTL = DATA / "iroh-ctl.json"
SITES_FILE = DATA / "sites.json"
REPO = Path(__file__).resolve().parent.parent.parent


def tmux_path(path: str | Path) -> str:
    s = Path(path).as_posix()
    return f"/{s[0].lower()}{s[2:]}" if WINDOWS and re.match(r"^[a-zA-Z]:/", s) else s


def win_path(path: str) -> str:
    m = re.match(r"^/([a-zA-Z])(/|$)", path) if WINDOWS else None
    return f"{m.group(1).upper()}:/{path[3:]}" if m else path


_home_resolved_cache: tuple[Path, Path] | None = None


def home_resolved() -> Path:
    global _home_resolved_cache
    if _home_resolved_cache is None or _home_resolved_cache[0] != HOME:
        _home_resolved_cache = (HOME, HOME.resolve())
    return _home_resolved_cache[1]


def shorten_home(path: str | Path) -> str:
    raw = str(path)
    if not raw or raw == "~" or raw.startswith(("~/", "~\\")):
        return raw
    home_res = home_resolved()
    try:
        rp = Path(os.path.expanduser(raw)).resolve()
        if rp == home_res:
            return "~"
        if rp.is_relative_to(home_res):
            return "~/" + rp.relative_to(home_res).as_posix()
    except OSError:
        pass
    home_s = str(HOME)
    if raw == home_s:
        return "~"
    if raw.startswith((home_s + os.sep, home_s + "/")):
        return "~/" + raw[len(home_s) + 1:].replace("\\", "/")
    return raw


def project_slug(cwd: str, style: str = "claude") -> str:
    if style == "pi":
        return "--" + re.sub(r"[/\\:]", "-", re.sub(r"^[/\\]", "", cwd)) + "--"
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def settings_path() -> Path:
    return DATA / "settings.json"


def buttons_path() -> Path:
    return DATA / "buttons.json"


def recent_path() -> Path:
    return DATA / "recent.json"


def run_log(name: str) -> Path:
    return DATA / "runs" / f"{name}.log"


def run_files(name: str) -> Path:
    return DATA / "runs" / f"{name}.files"
