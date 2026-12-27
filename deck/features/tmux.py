"""Run tmux: start terminals in it, list them and read their screens."""
import contextlib
import os
import re
import subprocess
import threading
import time

from ..core import config

_pane_lock = threading.Lock()
_pane_cache: dict[str, tuple[int, str, str, list[str]]] = {}
_empty_until = 0.0


def msys_command(argv: list[str]) -> str:
    def arg(a: str) -> str:
        return "".join("\"'\"" if p == "'" else f"'{p}'" for p in re.findall(r"'|[^']+", a)) or "''"
    return " ".join([f'"{argv[0]}"', *map(arg, argv[1:])])


def run(*args: str) -> subprocess.CompletedProcess[str]:
    argv = [config.TMUX, *args]
    try:
        return subprocess.run(msys_command(argv) if config.WINDOWS else argv, capture_output=True, encoding="utf-8",
                              errors="replace", stdin=subprocess.DEVNULL, timeout=10, **config.OWN_CONSOLE)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", "tmux timed out")
    except OSError as e:
        return subprocess.CompletedProcess(argv, 127, "", f"tmux: {e.strerror or e}")


EXTENDED_KEYS = (";", "set-option", "-s", "extended-keys", "on")


def start_server() -> None:
    if config.WINDOWS:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run([config.TMUX, "start-server", ";", "set-option", "-g", "exit-empty", "off",
                            ";", "set-environment", "-g", "-u", "MSYS",
                            ";", "set-environment", "-g", "PATH", os.environ["PATH"]], timeout=10, **config.OWN_CONSOLE,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def session_env(argv: list[str], name: str = "") -> list[str]:
    env = ["-e", "DECK_SESSION=1"]
    if name:
        env += ["-e", f"DECK_SESSION_NAME={name}"]
    if not config.WINDOWS:
        return env
    keep = [a for a in argv if "/" in a and ";" not in a]
    if any("/" in a and ";" in a for a in argv):
        keep.append("/")
    return env + (["-e", "MSYS2_ARG_CONV_EXCL=" + ";".join(dict.fromkeys(keep))] if keep else [])


def spawn(name: str, cwd: str, argv: list[str], *, env_argv: list[str] | None = None,
                extra_env: list[str] | None = None, opts: list[str] | None = None) -> None:
    global _empty_until
    _empty_until = 0.0
    r = run("new-session", "-d", "-s", name, "-c", config.tmux_path(cwd), "-x", "120", "-y", "40",
             *session_env(argv if env_argv is None else env_argv, name), *(extra_env or ()), "--", *argv,
             ";", "set-option", "-t", name, "status", "off",
             ";", "set-option", "-g", "window-size", "latest", *(opts or ()), *EXTENDED_KEYS)
    if r.returncode:
        raise RuntimeError(r.stderr.strip() or "tmux failed")


SESSION_FORMAT = "|~|".join(["#{session_name}", "#{session_created}", "#{pane_dead}", "#{pane_dead_status}",
                             "#{session_attached}", "#{window_activity}", "#{@deck_label}", "#{@deck_type}", "#{@deck_button}",
                             "#{pane_title}", "#{pane_current_path}", "#{@deck_title}", "#{@deck_project}",
                             "#{@deck_computer}", "#{@deck_folder}"])


def pane_lines(name: str, activity_i: int, dead: str, exit_status: str) -> list[str]:
    with _pane_lock:
        hit = _pane_cache.get(name)
        if hit is not None and hit[:3] == (activity_i, dead, exit_status):
            return hit[3]
    lines = run("capture-pane", "-p", "-t", f"={name}:").stdout.splitlines()
    with _pane_lock:
        _pane_cache[name] = (activity_i, dead, exit_status, lines)
    return lines


def session_lines(*, throttle_empty: bool) -> list[str]:
    """One line per tmux session. With throttle_empty, an empty answer is trusted for 4 seconds."""
    global _empty_until
    if throttle_empty and time.monotonic() < _empty_until:
        return []
    r = run("list-sessions", "-F", SESSION_FORMAT)
    lines = r.stdout.splitlines() if r.returncode == 0 and r.stdout.strip() else []
    _empty_until = 0.0 if lines else time.monotonic() + 4.0
    kept = {line.split("|~|", 1)[0] for line in lines}
    with _pane_lock:
        for gone in [k for k in _pane_cache if k not in kept]:
            _pane_cache.pop(gone, None)
    return lines


def forget_pane(name: str) -> None:
    with _pane_lock:
        _pane_cache.pop(name, None)


def set_option(name: str, opt: str, val: str) -> None:
    run("set-option", "-t", f"={name}:", *([opt, val] if val else ["-u", opt]))
