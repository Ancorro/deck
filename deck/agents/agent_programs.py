"""Find each agent's program on this host, and install the adapters some of them need."""
import os
import shlex
import shutil
import subprocess
import threading
import time
from collections.abc import Iterable
from pathlib import Path

from ..core import config, settings
from . import agent_catalog

ACP_PACKAGES: dict[agent_catalog.AgentKind, tuple[str, str]] = {
    "claude": ("claude-agent-acp", "@agentclientprotocol/claude-agent-acp"),
    "codex": ("codex-acp", "@agentclientprotocol/codex-acp"),
}


def agy_path() -> str:
    if path := shutil.which("agy"):
        return path
    path = (Path(os.environ.get("LOCALAPPDATA", config.HOME / "AppData" / "Local")) / "agy" / "bin" / "agy.exe"
            if config.WINDOWS else config.HOME / ".local" / "bin" / "agy")
    return str(path) if path.is_file() else ""


def acp_command() -> str:
    return str(settings.load_settings().get("acp_command") or os.environ.get("DECK_ACP_CMD") or "").strip()


def split_command(raw: str) -> list[str]:
    try:
        parts = shlex.split(raw, posix=not config.WINDOWS)
    except ValueError:
        return []
    return [p[1:-1] if config.WINDOWS and len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]


def _extra_bin_dirs(cmd: str) -> list[Path]:
    dirs = [config.HOME / d for d in (".local/bin", ".opencode/bin", "AppData/Roaming/npm")]
    if config.WINDOWS:
        if appdata := os.environ.get("APPDATA"):
            dirs.append(Path(appdata) / "npm")
        if cmd == "npm":
            dirs.append(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "nodejs")
    return dirs


def find_binary(cmd: str) -> str:
    if cmd == "acp":
        exe = next(iter(split_command(acp_command())), "")
        return (shutil.which(exe) or (exe if Path(exe).is_file() else "")) if exe else ""
    if path := shutil.which(cmd):
        return path
    if cmd == "agy":
        return agy_path()
    if s := agent_catalog.spec(cmd):
        return next((str(p) for rel in s.bins if (p := config.HOME / rel).is_file()), "")
    names = (cmd, f"{cmd}.exe", f"{cmd}.cmd")
    return next((str(p) for d in _extra_bin_dirs(cmd) for name in names if (p := d / name).is_file()), "")


_installed_cache: tuple[float, str, str, list[str]] | None = None
_INSTALLED_TTL = 15.0
_acp_install_lock = threading.Lock()
_acp_installing = False


def clear_installed_cache() -> None:
    global _installed_cache
    _installed_cache = None


def agents_installed() -> list[str]:
    global _installed_cache
    now = time.monotonic()
    path_key = os.environ.get("PATH", "")
    acp_key = acp_command()
    if _installed_cache is not None and now - _installed_cache[0] < _INSTALLED_TTL \
            and _installed_cache[1] == path_key and _installed_cache[2] == acp_key:
        return list(_installed_cache[3])
    found = [a for a in agent_catalog.AGENTS if find_binary(agent_catalog.SPECS[a].launch_bin or a)]
    _installed_cache = (now, path_key, acp_key, found)
    return list(found)


def acp_packages(kinds: Iterable[str] | None = None, *, missing_only: bool = True) -> list[tuple[str, str]]:
    wanted = set(kinds) if kinds is not None else set(ACP_PACKAGES)
    return [(bin_name, pkg) for kind, (bin_name, pkg) in ACP_PACKAGES.items()
            if kind in wanted and find_binary(kind) and (not missing_only or not find_binary(bin_name))]


def missing_acp_packages() -> list[tuple[str, str]]:
    return acp_packages(missing_only=True)


def _npm_install_prefix(npm: str) -> list[str]:
    if config.WINDOWS:
        return []
    try:
        r = subprocess.run([npm, "prefix", "-g"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=10, stdin=subprocess.DEVNULL, **config.OWN_CONSOLE)
        prefix = r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        prefix = ""
    if prefix and os.access(prefix, os.W_OK):
        return []
    local = config.HOME / ".local"
    local.mkdir(parents=True, exist_ok=True)
    return ["--prefix", str(local)]


def ensure_acp_adapters(*, upgrade: bool = False, kinds: Iterable[str] | None = None) -> list[str]:
    global _acp_installing
    with _acp_install_lock:
        if _acp_installing:
            return []
        _acp_installing = True
    try:
        targets = acp_packages(kinds, missing_only=not upgrade)
        if not targets:
            return []
        npm = find_binary("npm")
        if not npm:
            print("skipping ACP adapter install: npm not found", flush=True)
            return []
        pkgs = [f"{pkg}@latest" if upgrade else pkg for _, pkg in targets]
        cmd = [npm, "install", "-g", "-s", *_npm_install_prefix(npm), *pkgs]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=300, stdin=subprocess.DEVNULL, **config.OWN_CONSOLE)
        if r.returncode != 0:
            tail = (r.stderr or r.stdout or "").strip()[-400:]
            print(f"ACP adapter install failed ({r.returncode}): {tail}", flush=True)
            return []
        clear_installed_cache()
        return [b for b, _ in targets]
    except (OSError, subprocess.SubprocessError) as e:
        print(f"ACP adapter install error: {e}", flush=True)
        return []
    finally:
        with _acp_install_lock:
            _acp_installing = False


def ensure_acp_adapters_bg() -> list[str]:
    missing = missing_acp_packages()
    if not missing or not find_binary("npm"):
        return []
    with _acp_install_lock:
        if _acp_installing:
            return []
    threading.Thread(target=ensure_acp_adapters, name="acp-install", daemon=True).start()
    return [b for b, _ in missing]


settings.register(acp_command=settings.text(300))
