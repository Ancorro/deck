"""Where Deck lives on this host: its folders and files, the host's name, the platform it runs on, and the
environment its sessions need. Every module reads these through this module (config.DATA, never a copied name), so
a test can point Deck at a temporary folder by patching one place."""
import os
import platform
import re
import subprocess
import sys
from pathlib import Path
from typing import TypedDict


class _OwnConsole(TypedDict, total=False):
    creationflags: int

PREFIX = "deck-"  # every tmux session Deck starts is named deck-...
HOME = Path.home()
DATA = Path(os.environ.get("DECK_DATA", HOME / ".config" / "deck"))


def _load_env_file() -> None:
    """The service gets ~/.config/deck/env from systemd; CLI tools (deck-notes, deck-key) read it here."""
    try:
        lines = (DATA / "env").read_text().splitlines()
    except FileNotFoundError:
        return
    for line in lines:
        k, sep, v = line.strip().partition("=")
        if sep and k.startswith("DECK_") and k not in os.environ:
            os.environ[k] = v


_load_env_file()
WORK = os.environ.get("DECK_WORK", str(HOME / "work"))  # default folder for agent keys
KEYS_DIR = os.path.join(WORK, "deck-keys")  # where the key-builder agent writes scripts
HOST_NAME = os.environ.get("DECK_HOST_NAME") or platform.node()
# Machine notes: a git repo every Deck host keeps a full copy of and syncs with its peers (deploy/deck-notes).
NOTES = Path(os.path.expanduser(os.environ.get("DECK_NOTES", str(HOME / "deck-notes"))))
INVENTORY = os.environ.get("DECK_INVENTORY", str(NOTES / "inventory.toml"))
# One skills folder for every agent CLI (deck/skills.py links each skill into each agent's own folder)
SKILLS = Path(os.path.expanduser(os.environ.get("DECK_SKILLS", str(DATA / "skills"))))
# Plugin roots (Antigravity-compatible plugins: plugin.json, mcp_config.json, skills/, rules/, hooks.json)
PLUGINS_ENV = os.environ.get("DECK_PLUGINS", "").strip()
VNC_FILE = os.environ.get("DECK_VNC_FILE", str(DATA / "vnc.json"))
# Computer sessions (agents.computer_args): how this host's desktop is driven; absent = none offered here
COMPUTER_FILE = os.environ.get("DECK_COMPUTER_FILE", str(DATA / "computer.json"))  # {"password", "path"}; absent = no Screen tab

# Windows (the PC app, no WSL): sessions run in the MSYS2 tmux and bash the app ships (DECK_MSYS: the kit's root,
# desktop/msys-kit.sh). Agents are the native Windows builds; Claude Code uses Git for Windows' bash for its tools.
WINDOWS = sys.platform == "win32"
if sys.platform == "win32":
    _kit = Path(os.environ.get("DECK_MSYS", Path(__file__).parent.parent / "msys")) / "usr" / "bin"
    TMUX = str(_kit / "tmux.exe")
    # The kit's own bash, by path: PATH finds Git for Windows' first, whose MSYS runtime can't see this tmux's
    # terminal, so a pane's shell got pipes and typed input never reached it.
    BASH = (_kit / "bash.exe").as_posix()
    _local = os.environ.get("LOCALAPPDATA", str(HOME))
    _extra = [str(HOME / ".local" / "bin"), os.path.join(os.environ.get("APPDATA", ""), "npm"),
              str(HOME / ".pi" / "agent" / "bin")]
    # `uv run --with` puts throwaway cache venvs first on PATH; agents' `python` then had no packages and lost installs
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
        "PATH": os.pathsep.join(_merged),  # a restarted server inherits the last one's PATH
        "HOME": str(HOME),  # MSYS2's ~ would otherwise be inside the kit
        "TMUX_TMPDIR": os.path.join(_local, "deck", "tmux"),  # the kit may be read-only (Program Files)
        "MSYS": "noglob",  # MSYS programs started from Windows would glob and brace-expand their arguments
        "MSYS2_PATH_TYPE": "inherit",  # login bash keeps Windows' PATH (where the agents are)
        "CHERE_INVOKING": "1",  # and stays in the session's folder
        "LANG": os.environ.get("LANG") or "C.UTF-8",  # else tmux treats the agents' output as ASCII
    })
    os.makedirs(os.environ["TMUX_TMPDIR"], exist_ok=True)
    _git_bash = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe"
    if _git_bash.exists():
        os.environ.setdefault("CLAUDE_CODE_GIT_BASH_PATH", str(_git_bash))
else:
    TMUX = "tmux"
    BASH = "bash"
# Windows: tmux gets its own (hidden) console. Sharing Deck's would let a Ctrl+C sent in a pane stop Deck itself.
OWN_CONSOLE: _OwnConsole = {"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {}
CHAT_DIR = DATA / "chat"  # chat sessions' event logs, command queues and state (deck/chat_bridge.py)


# The server: its address and ports, and what the environment adds
HOST = os.environ.get("DECK_HOST", "127.0.0.1")  # tailscale serve fronts it; never bind the LAN
PORT = int(os.environ.get("DECK_PORT", "8787"))
# deck-iroh (tunnel/) forwards here: requests on this port come from the internet, so they're never "local" and always
# need a paired device, even before the first one is approved.
TUNNEL_PORT = int(os.environ.get("DECK_TUNNEL_PORT", str(PORT + 1)))
# Local speech-to-text for the browser mic (POST audio file -> {"text"}, e.g. WhisperWriter's /transcribe, or
# live streaming WebSocket at /ws/transcribe derived from DECK_TRANSCRIBE_URL or DECK_TRANSCRIBE_WS_URL); unset =
# browsers use their own speech recognition. Optional DECK_TRANSCRIBE_CMD starts/restarts the service on demand.
TRANSCRIBE_URL = os.environ.get("DECK_TRANSCRIBE_URL", "").strip()
TRANSCRIBE_WS_URL = os.environ.get("DECK_TRANSCRIBE_WS_URL", "").strip()
TRANSCRIBE_CMD = os.environ.get("DECK_TRANSCRIBE_CMD", "").strip()
IROH_ID = DATA / "iroh.id"  # this host's iroh key, while deck-iroh runs (pairing over iroh)
REPO = Path(__file__).resolve().parent.parent  # this checkout (the update route pulls it)


def tmux_path(path: str | Path) -> str:
    """A folder as tmux takes it: on Windows the MSYS form (C:\\Users\\x -> /c/Users/x); tmux ignores a drive path."""
    s = Path(path).as_posix()
    return f"/{s[0].lower()}{s[2:]}" if WINDOWS and re.match(r"^[a-zA-Z]:/", s) else s


def win_path(path: str) -> str:
    """An MSYS path (/c/Users/...) as Windows writes it (C:/Users/...); other paths unchanged."""
    m = re.match(r"^/([a-zA-Z])(/|$)", path) if WINDOWS else None
    return f"{m.group(1).upper()}:/{path[3:]}" if m else path


def shorten_home(path: str | Path) -> str:
    """Collapse HOME prefix to ~ when path is under HOME, else return unchanged."""
    raw = str(path)
    if not raw or raw == "~" or raw.startswith(("~/", "~\\")):
        return raw
    home_res = HOME.resolve()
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
    """Folder name an agent uses for a project's session directory ('claude' or 'pi')."""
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
    """Where a script key's output is kept (its pane pipes it there)."""
    return DATA / "runs" / f"{name}.log"


def run_files(name: str) -> Path:
    """A script key's DECK_OUT: the files it hands to the device that pressed it (the key's window saves them)."""
    return DATA / "runs" / f"{name}.files"
