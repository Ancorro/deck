"""Reopen the sessions that were open before Deck or the computer restarted."""
import os
from typing import Any, cast

from ..agents import agent_catalog, bridges
from ..core import config, settings, store
from . import open_sessions, session_info, sessions


def _should_reopen_chat(name: str, saved_chats: set[str], saved_boot: str, rebooted: bool) -> bool:
    if bridges.alive(name) or bridges.starting(name):
        return False
    if name in saved_chats and (rebooted or bridges.exit_code(name) is None):
        return True
    if rebooted or not saved_boot:
        return bridges.exit_code(name) is None and session_info.chat_state(name).get("state") not in ("done", "failed")
    return False


def _reopen_chat(name: str) -> bool:
    m = bridges.meta(name)
    if str(m.get("type") or "") not in agent_catalog.AGENTS:
        return False
    if not m.get("wsl"):
        cwd = str(m.get("cwd") or "")
        if not cwd or not os.path.isdir(cwd):
            bridges.update(name, cwd=str(config.HOME))
    try:
        sessions.restart_agent(name)
        return True
    except (OSError, ValueError, RuntimeError) as e:
        print(f"restore {name}: {e!r}", flush=True)
        return False


def _reopen_shell(sh: dict[str, Any]) -> bool:
    name = str(sh.get("name") or "")
    if not bridges.valid_session_name(name) or session_info.session_exists(name):
        return False
    try:
        sessions.start_shell(name, str(sh.get("label") or name), str(sh.get("cwd") or ""),
                     str(sh.get("title") or ""), str(sh.get("project") or ""))
        return True
    except (OSError, ValueError, RuntimeError) as e:
        print(f"restore {name}: {e!r}", flush=True)
        return False


def _restore_shells(saved: dict[str, Any], rebooted: bool) -> tuple[list[str], list[dict[str, Any]]]:
    raw = store.dict_list(saved.get("shells"))
    if not rebooted:
        return [], raw
    opened: list[str] = []
    kept: list[dict[str, Any]] = []
    for sh in raw:
        name = str(sh.get("name") or "")
        if _reopen_shell(sh):
            opened.append(name)
            kept.append(sh)
        elif name and session_info.session_exists(name):
            kept.append(sh)
    return opened, kept


def restore_open_sessions() -> list[str]:
    if not settings.settings().get("hosting", True):
        return []
    with open_sessions.lock:
        saved = open_sessions.read()
        cur_boot = open_sessions.boot_id()
        saved_boot = str(saved.get("boot") or "")
        rebooted = bool(saved_boot) and bool(cur_boot) and not open_sessions.same_boot(saved_boot, cur_boot)
        saved_chats = {str(n) for n in cast(list[Any], saved.get("chats") or []) if isinstance(n, str)}
        reopened_chats = [n for n in bridges.names()
                          if _should_reopen_chat(n, saved_chats, saved_boot, rebooted) and _reopen_chat(n)]
        reopened_shells, kept_shells = _restore_shells(saved, rebooted)
        reopened = [*reopened_chats, *reopened_shells]
        alive_chats = sorted({n for n in bridges.names() if bridges.alive(n) or bridges.starting(n)} | set(reopened_chats))
        if cur_boot or saved:
            open_sessions.write({"boot": cur_boot, "chats": alive_chats, "shells": kept_shells})
        return reopened
