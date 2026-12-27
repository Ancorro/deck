from __future__ import annotations

import base64
import concurrent.futures
import importlib
import json
import os
import re
import select
import shlex
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from ..agents import agent_programs
from ..core import changes, config, store

if sys.platform != "win32":
    import pty

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_URL_RE = re.compile(r"https://[^\s\"'<>()]+")
_CODE_RE = re.compile(r"\b([A-Z0-9]{4}-[A-Z0-9]{4,5})\b")
_GH_USER_RE = re.compile(r"^\s+user:\s*([^\s#]+)", re.M)
_IGNORE_URL_RE = re.compile(r"https://(?:gh\.io/|docs\.|help\.|github\.com/cli/)", re.I)
_AUTH_URL_RE = re.compile(
    r"(?:oauth|login|device|authorize|auth\.openai\.com|claude\.ai|accounts\.google\.com|huggingface\.co)", re.I
)
_INPUT_PROMPT_RE = re.compile(
    r"(?:paste\s+(?:code|the\s+code|your)|code\s+here\s+if\s+prompted|enter\s+.*(?:code|token)|token\s*:)", re.I
)
_GENERIC_ACCOUNTS = {"Signed in", "OAuth token", "HF token", "env token", "API key"}
_TOKEN_ENV_VARS = ("CLAUDE_CODE_OAUTH_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "HF_TOKEN")


@dataclass(frozen=True, slots=True)
class LoginTool:
    name: str
    status: tuple[str, ...]
    login: str
    switch: str
    what: str
    optional: bool = False
    token_hint: str = ""
    token_providers: tuple[str, ...] = ()


TOOLS: dict[str, LoginTool] = {
    "claude": LoginTool("Claude Code", ("claude", "auth", "status"), "claude auth login",
                        "claude auth logout; claude auth login", "Anthropic account: Claude Code sessions",
                        token_hint="sk-ant-oat01-... (from claude setup-token)"),
    "codex": LoginTool("Codex", ("codex", "login", "status"), "codex login --device-auth",
                       "codex logout; codex login --device-auth", "ChatGPT account: Codex sessions",
                       token_hint="sk-... (OpenAI API key)"),
    "opencode": LoginTool("OpenCode", ("opencode", "auth", "list"), "opencode auth login",
                          "opencode auth logout; opencode auth login",
                          "model providers for OpenCode (its free model needs none)", optional=True,
                          token_hint="API key for provider", token_providers=("openrouter", "opencode", "meta")),
    "gh": LoginTool("GitHub", ("gh", "auth", "status"),
                    "printf 'Y\\n' | gh auth login --hostname github.com --git-protocol https --web",
                    "printf 'Y\\n' | gh auth login --hostname github.com --git-protocol https --web",
                    "GitHub account: agents push code and open pull requests",
                    token_hint="ghp_... or github_pat_..."),
    "agy": LoginTool("Gemini", ("agy", "models"), "agy", "agy logout; agy",
                     "Google account: Gemini (agy) sessions", optional=True),
    "hf": LoginTool("Hugging Face", ("hf", "auth", "whoami"), "hf auth login",
                    "hf auth logout; hf auth login", "Hugging Face account: models and datasets", optional=True,
                    token_hint="hf_... (Hugging Face access token)"),
}

_FLOW_ARGS: dict[str, tuple[str, ...]] = {
    "claude": ("auth", "login", "--claudeai"),
    "codex": ("login", "--device-auth"),
    "opencode": ("auth", "login"),
    "gh": ("auth", "login", "--hostname", "github.com", "--git-protocol", "https", "--web"),
    "agy": (),
    "hf": ("auth", "login"),
}

_cache: dict[str, Any] = {"at": 0.0, "list": []}
_lock = threading.Lock()
_profiles_lock = threading.RLock()
_flows_lock = threading.Lock()
_flows: dict[str, dict[str, Any]] = {}
TTL = 20
FLOW_TTL = 600


def profiles_path() -> Path:
    return config.DATA / "auth-profiles.json"


def _applied_path() -> Path:
    return config.DATA / "auth-applied.json"


def _load_applied() -> dict[str, int]:
    return {k: int(v) for k, v in store.read_dict(_applied_path()).items() if isinstance(v, (int, float))}


def _mark_applied(tool: str, saved_at: int) -> None:
    if saved_at <= 0:
        return
    cur = _load_applied()
    if cur.get(tool, 0) >= saved_at:
        return
    cur[tool] = saved_at
    try:
        store.write_json(_applied_path(), cur, indent=2, mode=0o600)
    except OSError:
        pass


def find(tool: str) -> str:
    return agent_programs.find_binary(tool)


def _find_real(tool: str) -> str:
    found = find(tool)
    if found and "shims" not in Path(found).parts:
        return found
    exts = (".exe", ".cmd", ".bat", "") if config.WINDOWS else ("",)
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry or "shims" in Path(entry).parts:
            continue
        for ext in exts:
            cand = Path(entry) / f"{tool}{ext}"
            if cand.is_file() and (config.WINDOWS or os.access(cand, os.X_OK)):
                return str(cand)
    return found


def _opencode_auth_path() -> Path:
    if config.WINDOWS:
        return config.HOME / ".local" / "share" / "opencode" / "auth.json"
    xdg = os.environ.get("XDG_DATA_HOME")
    return (Path(xdg) if xdg else config.HOME / ".local" / "share") / "opencode" / "auth.json"


def _gh_hosts_path() -> Path:
    if config.WINDOWS:
        appdata = os.environ.get("APPDATA")
        p = (Path(appdata) if appdata else config.HOME / "AppData" / "Roaming") / "GitHub CLI" / "hosts.yml"
        if p.is_file():
            return p
    return config.HOME / ".config" / "gh" / "hosts.yml"


def _hf_token_path() -> Path:
    p = config.HOME / ".cache" / "huggingface" / "token"
    if p.is_file():
        return p
    alt = config.HOME / ".huggingface" / "token"
    return alt if alt.is_file() else p


def _codex_auth_path() -> Path:
    return config.HOME / ".codex" / "auth.json"


def _agy_token_path() -> Path:
    return config.HOME / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    return cast(dict[str, Any], raw) if isinstance(raw, dict) else {}


def _decode_jwt_payload(token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    try:
        seg = parts[1]
        raw = base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4))
        d = json.loads(raw.decode("utf-8", "replace"))
        return cast(dict[str, Any], d) if isinstance(d, dict) else {}
    except (ValueError, OSError):
        return {}


def _status_claude() -> tuple[bool, str, str] | None:
    d = _read_json_dict(config.HOME / ".claude" / ".credentials.json")
    oa = store.as_dict(d.get("claudeAiOauth"))
    if oa.get("accessToken") or oa.get("refreshToken"):
        acc = store.as_dict(_read_json_dict(config.HOME / ".claude.json").get("oauthAccount"))
        email = str(acc.get("emailAddress") or "")
        sub = str(oa.get("subscriptionType") or "")
        label = f"{email} ({sub})" if email and sub else (email or sub or "Claude OAuth")
        return True, label, "file"
    if os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        return True, "OAuth token", "env"
    return None


def _status_codex() -> tuple[bool, str, str] | None:
    d = _read_json_dict(_codex_auth_path())
    if toks := store.as_dict(d.get("tokens")):
        claims = _decode_jwt_payload(str(toks.get("id_token") or ""))
        email = str(claims.get("email") or "")
        plan = str(store.as_dict(claims.get("https://api.openai.com/auth")).get("chatgpt_plan_type") or "")
        if email or toks.get("access_token") or toks.get("refresh_token"):
            label = f"{email} ({plan})" if email and plan else (email or "ChatGPT")
            return True, label, "file"
    return (True, "API key", "file") if d.get("OPENAI_API_KEY") else None


def _status_agy() -> tuple[bool, str, str] | None:
    d = _read_json_dict(_agy_token_path())
    return (True, str(d.get("id_token_email") or "Google"), "file") if d.get("token") else None


def _status_opencode() -> tuple[bool, str, str] | None:
    d = _read_json_dict(_opencode_auth_path())
    provs = sorted(str(k) for k, v in d.items() if v)
    return (True, ", ".join(provs[:4]), "file") if provs else None


def _status_gh() -> tuple[bool, str, str] | None:
    p = _gh_hosts_path()
    if p.is_file() and (m := _GH_USER_RE.search(p.read_text(encoding="utf-8", errors="replace"))):
        return True, m.group(1), "file"
    return (True, "env token", "env") if (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")) else None


def _status_hf() -> tuple[bool, str, str] | None:
    p = _hf_token_path()
    if p.is_file() and p.read_text(encoding="utf-8", errors="replace").strip():
        return True, "HF token", "file"
    return (True, "env token", "env") if os.environ.get("HF_TOKEN") else None


_STATUS_READERS: dict[str, Callable[[], tuple[bool, str, str] | None]] = {
    "claude": _status_claude,
    "codex": _status_codex,
    "opencode": _status_opencode,
    "gh": _status_gh,
    "agy": _status_agy,
    "hf": _status_hf,
}


def _file_status(tool: str) -> tuple[bool, str, str] | None:
    reader = _STATUS_READERS.get(tool)
    if not reader:
        return None
    try:
        return reader()
    except (OSError, ValueError, TypeError):
        return None


def _signed_in(tool: str, path: str) -> bool:
    argv = [path, *TOOLS[tool].status[1:]]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
                           stdin=subprocess.DEVNULL, env={**os.environ, "NO_COLOR": "1"}, **config.OWN_CONSOLE)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if tool == "opencode":
        clean = _ANSI_RE.sub("", r.stdout)
        return r.returncode == 0 and any(w.isdigit() and int(w) > 0 for line in clean.splitlines()
                                         if "credential" in line for w in line.split())
    if tool == "agy":
        return r.returncode == 0 and "sign in" not in (r.stdout + r.stderr).lower() and "\t" in r.stdout
    return r.returncode == 0


def _check_one(tool: str, path: str) -> tuple[bool, str, str]:
    fast = _file_status(tool)
    if fast is not None:
        return fast
    ok = _signed_in(tool, path)
    return ok, ("Signed in" if ok else ""), ("cli" if ok else "")


def invalidate_cache() -> None:
    with _lock:
        _cache["at"] = 0.0


def status(fresh: bool = False) -> list[dict[str, Any]]:
    with _lock:
        if not fresh and time.time() - float(_cache["at"]) < TTL:
            return list(_cache["list"])
        found = {t: find(t) for t in TOOLS}
        here = [t for t in TOOLS if found[t]]
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(here) or 1, 4)) as pool:
            checked = dict(zip(here, pool.map(_check_one, here, [found[t] for t in here])))
        out: list[dict[str, Any]] = []
        for t in here:
            spec = TOOLS[t]
            ok, account, source = checked[t]
            out.append({
                "tool": t,
                "name": spec.name,
                "what": spec.what,
                "optional": spec.optional,
                "signedin": ok,
                "account": account,
                "source": source,
                "token_hint": spec.token_hint,
                "token_providers": list(spec.token_providers),
            })
        _cache.update(at=time.time(), list=out)
        return out


def merge(per_host: list[tuple[str, list[dict[str, Any]]]]) -> list[dict[str, Any]]:
    by_tool: dict[str, dict[str, Any]] = {}
    all_profiles = list_profiles()
    for host, items in per_host:
        for item in items or []:
            tool = str(item.get("tool") or "")
            if not tool:
                continue
            spec = TOOLS.get(tool)
            entry = by_tool.setdefault(tool, {
                "tool": tool,
                "name": item.get("name") or (spec.name if spec else tool),
                "what": item.get("what") or (spec.what if spec else ""),
                "optional": bool(item.get("optional", spec.optional if spec else False)),
                "token_hint": item.get("token_hint") or (spec.token_hint if spec else ""),
                "token_providers": list(item.get("token_providers") or (spec.token_providers if spec else ())),
                "hosts": [],
                "missing": [],
                "per_host": [],
                "account": "",
                "profiles": all_profiles.get(tool, []),
            })
            if host not in entry["hosts"]:
                entry["hosts"].append(host)
            signed = bool(item.get("signedin"))
            acc = str(item.get("account") or "")
            if not signed and host not in entry["missing"]:
                entry["missing"].append(host)
            if signed and acc and (not entry["account"] or entry["account"] in _GENERIC_ACCOUNTS):
                entry["account"] = acc
            entry["per_host"].append({"host": host, "signedin": signed, "account": acc})
    ordered = [k for k in TOOLS if k in by_tool] + [k for k in by_tool if k not in TOOLS]
    out: list[dict[str, Any]] = []
    for k in ordered:
        e = by_tool[k]
        specific = {h["account"] for h in e["per_host"]
                    if h["signedin"] and h["account"] and h["account"] not in _GENERIC_ACCOUNTS}
        out.append({**e, "signedin": not e["missing"], "mismatch": len(specific) > 1})
    return out


def _capture_claude(account: str) -> tuple[str, dict[str, Any]]:
    cred_p = config.HOME / ".claude" / ".credentials.json"
    if cred_p.is_file():
        d = _read_json_dict(cred_p)
        oa = store.as_dict(d.get("claudeAiOauth"))
        if oa.get("accessToken") or oa.get("refreshToken"):
            payload: dict[str, Any] = {"credentials_json": cred_p.read_text(encoding="utf-8", errors="replace")}
            try:
                acc = _read_json_dict(config.HOME / ".claude.json").get("oauthAccount")
                if isinstance(acc, dict):
                    payload["oauth_account"] = acc
            except (OSError, ValueError):
                pass
            return account or "Claude OAuth", payload
    if tok := os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        return account or "Claude token", {"oauth_token": tok}
    raise ValueError("No active Claude credentials file on this host — sign in first")


def _file_capturer(locate: Callable[[], Path], key: str, label: str,
                   missing: str) -> Callable[[str], tuple[str, dict[str, Any]]]:
    def capture(account: str) -> tuple[str, dict[str, Any]]:
        p = locate()
        if not p.is_file():
            raise ValueError(missing)
        return account or label, {key: p.read_text(encoding="utf-8", errors="replace")}
    return capture


def _capture_gh(account: str) -> tuple[str, dict[str, Any]]:
    p = _gh_hosts_path()
    payload: dict[str, Any] = {}
    if p.is_file():
        payload["hosts_yml"] = p.read_text(encoding="utf-8", errors="replace")
    if exe := _find_real("gh"):
        try:
            env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
            r = subprocess.run([exe, "auth", "token", "--hostname", "github.com"],
                               capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
                               env=env, **config.OWN_CONSOLE)
            if r.returncode == 0 and r.stdout.strip():
                payload["token"] = r.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
    if not payload:
        raise ValueError("GitHub credentials not found on this host")
    return account or "GitHub", payload


def _capture_hf(account: str) -> tuple[str, dict[str, Any]]:
    p = _hf_token_path()
    tok = p.read_text(encoding="utf-8", errors="replace").strip() if p.is_file() else os.environ.get("HF_TOKEN", "")
    if not tok:
        raise ValueError("Hugging Face token not found on this host")
    return account or "HF token", {"token": tok}


_CAPTURERS: dict[str, Callable[[str], tuple[str, dict[str, Any]]]] = {
    "claude": _capture_claude,
    "codex": _file_capturer(_codex_auth_path, "auth_json", "ChatGPT", "Codex auth.json not found on this host"),
    "opencode": _file_capturer(_opencode_auth_path, "auth_json", "OpenCode", "OpenCode auth.json not found on this host"),
    "gh": _capture_gh,
    "agy": _file_capturer(_agy_token_path, "oauth_token_json", "Google",
                          "Gemini (agy) token file not found on this host (Windows keyring tokens cannot be exported)"),
    "hf": _capture_hf,
}


def capture_payload(tool: str) -> tuple[str, dict[str, Any]]:
    fn = _CAPTURERS.get(tool)
    if not fn:
        raise ValueError(f"unknown tool: {tool}")
    fast = _file_status(tool)
    return fn(fast[1] if fast and fast[0] else "")


def _write_secret_file(path: Path, text: str) -> None:
    store.write_bytes(path, text.encode("utf-8"), mode=0o600)


def _apply_claude(payload: dict[str, Any]) -> None:
    if "credentials_json" in payload and not config.TEMP:  # a temporary host uses CLAUDE_CODE_OAUTH_TOKEN (see _apply_codex)
        _write_secret_file(config.HOME / ".claude" / ".credentials.json", str(payload["credentials_json"]))
    if isinstance(payload.get("oauth_account"), dict):
        cfg_p = config.HOME / ".claude.json"
        try:
            cfg = _read_json_dict(cfg_p)
        except (OSError, ValueError):
            cfg = {}
        cfg["oauthAccount"] = payload["oauth_account"]
        store.write_json(cfg_p, cfg, indent=2, mode=0o600)
    if tok := str(payload.get("oauth_token") or "").strip():
        cred: dict[str, Any] = {"claudeAiOauth": {"accessToken": tok, "refreshToken": "", "expiresAt": 0, "scopes": []}}
        store.write_json(config.HOME / ".claude" / ".credentials.json", cred, indent=2, mode=0o600)


def _apply_codex(payload: dict[str, Any]) -> None:
    if "auth_json" in payload:
        text = str(payload["auth_json"])
        if config.TEMP:  # a refresh here would replace the shared refresh token and sign the other hosts out
            data = store.as_dict(json.loads(text))
            if isinstance(data.get("tokens"), dict):
                data["tokens"]["refresh_token"] = ""
                text = json.dumps(data)
        _write_secret_file(_codex_auth_path(), text)
    elif tok := str(payload.get("api_key") or "").strip():
        store.write_json(_codex_auth_path(), {"auth_mode": "api_key", "OPENAI_API_KEY": tok}, indent=2, mode=0o600)


def _apply_agy(payload: dict[str, Any]) -> None:
    if "oauth_token_json" in payload:
        _write_secret_file(_agy_token_path(), str(payload["oauth_token_json"]))


def _apply_opencode(payload: dict[str, Any]) -> None:
    if "auth_json" in payload:
        _write_secret_file(_opencode_auth_path(), str(payload["auth_json"]))


def _apply_gh(payload: dict[str, Any]) -> None:
    if "hosts_yml" in payload:
        _write_secret_file(_gh_hosts_path(), str(payload["hosts_yml"]))
    if tok := str(payload.get("token") or "").strip():
        if exe := _find_real("gh"):
            try:
                env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
                subprocess.run([exe, "auth", "login", "--with-token"], input=tok + "\n",
                               capture_output=True, text=True, timeout=15, env=env, **config.OWN_CONSOLE)
            except (OSError, subprocess.TimeoutExpired):
                pass
        elif "hosts_yml" not in payload:
            _write_secret_file(_gh_hosts_path(), f"github.com:\n    oauth_token: {tok}\n    git_protocol: https\n")


def _apply_hf(payload: dict[str, Any]) -> None:
    if tok := str(payload.get("token") or "").strip():
        _write_secret_file(config.HOME / ".cache" / "huggingface" / "token", tok)


_APPLIERS: dict[str, Callable[[dict[str, Any]], None]] = {
    "claude": _apply_claude,
    "codex": _apply_codex,
    "opencode": _apply_opencode,
    "gh": _apply_gh,
    "agy": _apply_agy,
    "hf": _apply_hf,
}


def apply_payload(tool: str, payload: dict[str, Any]) -> str:
    fn = _APPLIERS.get(tool)
    if not fn:
        raise ValueError(f"unknown tool: {tool}")
    if not payload:
        raise ValueError("empty credential payload")
    fn(payload)
    _mark_applied(tool, int(time.time()))
    invalidate_cache()
    fast = _file_status(tool)
    return fast[1] if fast and fast[0] else TOOLS[tool].name


def _load_profiles_raw() -> dict[str, Any]:
    return {"tools": store.as_dict(store.read_dict(profiles_path()).get("tools"))}


def _save_profiles_raw(data: dict[str, Any]) -> None:
    store.write_json(profiles_path(), data, indent=2, mode=0o600)


def export_profiles_raw() -> dict[str, Any]:
    with _profiles_lock:
        return _load_profiles_raw()


def replace_profiles_raw(data: dict[str, Any]) -> None:
    if not isinstance(data.get("tools"), dict):
        raise ValueError("invalid profiles bundle")
    with _profiles_lock:
        _save_profiles_raw({"tools": data["tools"]})


def apply_synced_profiles() -> list[str]:
    """Apply active profiles from auth-profiles.json when newer than last applied or missing locally."""
    applied_tools: list[str] = []
    with _profiles_lock:
        data: dict[str, Any] = _load_profiles_raw()["tools"]
        seen = _load_applied()
        for tool, raw in data.items():
            entry = store.as_dict(raw)
            if tool not in TOOLS:
                continue
            if not (prof := _find_profile(entry, str(entry.get("active") or ""))):
                continue
            saved_at = int(prof.get("saved_at") or 0)
            local_ok = bool((fast := _file_status(tool)) and fast[0])
            if local_ok and saved_at <= seen.get(tool, 0):
                continue
            try:
                apply_payload(tool, cast(dict[str, Any], prof["payload"]))
                _mark_applied(tool, saved_at or int(time.time()))
                applied_tools.append(tool)
            except (ValueError, OSError):
                continue
    return applied_tools


def _find_profile(entry: dict[str, Any], profile_id: str) -> dict[str, Any] | None:
    """The saved profile with this id, if it holds a payload."""
    prof = next((p for p in store.dict_list(entry.get("profiles")) if p.get("id") == profile_id), None)
    return prof if prof and isinstance(prof.get("payload"), dict) else None


def _public_profile(p: dict[str, Any], active_id: str) -> dict[str, Any]:
    return {
        "id": str(p.get("id") or ""),
        "label": str(p.get("label") or p.get("account") or "Account"),
        "account": str(p.get("account") or ""),
        "saved_at": int(p.get("saved_at") or 0),
        "active": str(p.get("id") or "") == active_id,
    }


def list_profiles(tool: str | None = None) -> dict[str, list[dict[str, Any]]]:
    with _profiles_lock:
        data = _load_profiles_raw()["tools"]
        out: dict[str, list[dict[str, Any]]] = {}
        for k in ([tool] if tool else list(data.keys())):
            entry = store.as_dict(data.get(k))
            active = str(entry.get("active") or "")
            if isinstance(entry.get("profiles"), list):
                out[k] = [_public_profile(p, active) for p in store.dict_list(entry["profiles"])]
        return out


def save_profile_payload(tool: str, account: str, payload: dict[str, Any], label: str = "") -> dict[str, Any]:
    clean_label = (label.strip() or account.strip() or TOOLS[tool].name)[:60]
    now = int(time.time())
    with _profiles_lock:
        data = _load_profiles_raw()
        entry = data["tools"].setdefault(tool, {"active": "", "profiles": []})
        profs: list[dict[str, Any]] = entry.setdefault("profiles", [])
        existing = next(
            (p for p in profs if (account and p.get("account") == account) or p.get("label") == clean_label),
            None,
        )
        if existing:
            existing.update(label=clean_label, account=account or existing.get("account", ""),
                            payload=payload, saved_at=now)
            pid = str(existing["id"])
        else:
            pid = uuid.uuid4().hex[:8]
            existing = {"id": pid, "label": clean_label, "account": account, "saved_at": now, "payload": payload}
            profs.append(existing)
        entry["active"] = pid
        _save_profiles_raw(data)
        _mark_applied(tool, now)
        return _public_profile(existing, pid)


def save_current_profile(tool: str, label: str = "") -> tuple[dict[str, Any], dict[str, Any]]:
    account, payload = capture_payload(tool)
    return save_profile_payload(tool, account, payload, label=label), payload


def activate_profile(tool: str, profile_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    with _profiles_lock:
        data = _load_profiles_raw()
        entry = store.as_dict(data["tools"].get(tool))
        if not entry:
            raise ValueError(f"no saved profiles for {tool}")
        if not (prof := _find_profile(entry, profile_id)):
            raise ValueError("profile not found")
        payload = cast(dict[str, Any], prof["payload"])
        if account := apply_payload(tool, payload):
            prof["account"] = account
        now = int(time.time())
        prof["saved_at"] = now
        entry["active"] = profile_id
        _save_profiles_raw(data)
        _mark_applied(tool, now)
        return _public_profile(prof, profile_id), payload


def delete_profile(tool: str, profile_id: str) -> None:
    with _profiles_lock:
        data = _load_profiles_raw()
        entry = store.as_dict(data["tools"].get(tool))
        if not entry:
            return
        entry["profiles"] = [p for p in store.dict_list(entry.get("profiles")) if p.get("id") != profile_id]
        if entry.get("active") == profile_id:
            entry["active"] = ""
        _save_profiles_raw(data)


def active_payloads() -> list[tuple[str, dict[str, Any]]]:
    out: list[tuple[str, dict[str, Any]]] = []
    seen: set[str] = set()
    for tool in TOOLS:
        try:
            account, payload = capture_payload(tool)
            save_profile_payload(tool, account, payload)
            out.append((tool, payload))
            seen.add(tool)
        except ValueError:
            pass
    with _profiles_lock:
        data: dict[str, Any] = _load_profiles_raw()["tools"]
        for tool, raw in data.items():
            entry = store.as_dict(raw)
            if tool in seen or tool not in TOOLS:
                continue
            if prof := _find_profile(entry, str(entry.get("active") or "")):
                out.append((tool, cast(dict[str, Any], prof["payload"])))
    return out


def _token_hf(tok: str, label: str, _provider: str) -> tuple[dict[str, Any], dict[str, Any]]:
    payload: dict[str, Any] = {"token": tok}
    account = apply_payload("hf", payload)
    if exe := _find_real("hf"):
        try:
            r = subprocess.run([exe, "auth", "whoami"], capture_output=True, text=True, timeout=8,
                               stdin=subprocess.DEVNULL, **config.OWN_CONSOLE)
            if r.returncode == 0 and r.stdout.strip():
                account = r.stdout.strip().splitlines()[0].strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
    return save_profile_payload("hf", account, payload, label=label), payload


def _token_gh(tok: str, label: str, _provider: str) -> tuple[dict[str, Any], dict[str, Any]]:
    payload: dict[str, Any] = {"token": tok}
    account = apply_payload("gh", payload)
    try:
        cap_acc, cap_pay = capture_payload("gh")
        account, payload = cap_acc or account, {**cap_pay, "token": tok}
    except ValueError:
        pass
    return save_profile_payload("gh", account, payload, label=label), payload


def _token_opencode(tok: str, label: str, provider: str) -> tuple[dict[str, Any], dict[str, Any]]:
    prov = (provider.strip() or "openrouter").lower()
    try:
        cur = _read_json_dict(_opencode_auth_path())
    except (OSError, ValueError):
        cur = {}
    cur[prov] = {"type": "api", "key": tok}
    payload = {"auth_json": json.dumps(cur, indent=2)}
    account = apply_payload("opencode", payload)
    return save_profile_payload("opencode", account, payload, label=label or account), payload


def _token_simple(tool: str, key: str, default_label: str) -> Callable[[str, str, str], tuple[dict[str, Any], dict[str, Any]]]:
    def _run(tok: str, label: str, _provider: str) -> tuple[dict[str, Any], dict[str, Any]]:
        payload: dict[str, Any] = {key: tok}
        account = apply_payload(tool, payload)
        return save_profile_payload(tool, account, payload, label=label or default_label), payload
    return _run


_TOKEN_HANDLERS: dict[str, Callable[[str, str, str], tuple[dict[str, Any], dict[str, Any]]]] = {
    "hf": _token_hf,
    "gh": _token_gh,
    "opencode": _token_opencode,
    "claude": _token_simple("claude", "oauth_token", "Claude token"),
    "codex": _token_simple("codex", "api_key", "OpenAI API key"),
}


def token_login(tool: str, token: str, label: str = "", provider: str = "") -> tuple[dict[str, Any], dict[str, Any]]:
    tok = token.strip()
    if not tok:
        raise ValueError("token is required")
    if tool not in TOOLS:
        raise ValueError(f"unknown tool: {tool}")
    fn = _TOKEN_HANDLERS.get(tool)
    if not fn:
        raise ValueError(f"{TOOLS[tool].name} uses browser sign-in, not a direct token")
    return fn(tok, label, provider)


class _FlowProc:
    def __init__(self, cmd: list[str], env: dict[str, str]) -> None:
        self._fd: int | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._winpty: Any = None
        if sys.platform != "win32":
            master, slave = pty.openpty()
            try:
                self._proc = subprocess.Popen(cmd, stdin=slave, stdout=slave, stderr=slave, env=env, close_fds=True)
            finally:
                os.close(slave)
            self._fd = master
            return
        try:
            pty_cls: Any = importlib.import_module("winpty").PtyProcess
            self._winpty = pty_cls.spawn(cmd, env=env)
            return
        except (ImportError, OSError, RuntimeError):
            self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.STDOUT, env=env, **config.OWN_CONSOLE)

    def _read_pty_fd(self, fd: int) -> str | None:
        while True:
            r, _, _ = select.select([fd], [], [], 0.5)
            if r:
                try:
                    chunk = os.read(fd, 1024)
                except OSError:
                    return None
                return chunk.decode("utf-8", "replace") if chunk else None
            if self._proc and self._proc.poll() is not None:
                return None

    def read(self) -> str | None:
        if self._winpty is not None:
            try:
                data = self._winpty.read(512)
                return str(data) if data else None
            except (EOFError, OSError):
                return None
        if self._fd is not None:
            return self._read_pty_fd(self._fd)
        assert self._proc is not None and self._proc.stdout is not None
        chunk = self._proc.stdout.read(256)
        return chunk.decode("utf-8", "replace") if chunk else None

    def write(self, text: str) -> None:
        if self._winpty is not None:
            self._winpty.write(text)
            return
        if self._fd is not None:
            os.write(self._fd, text.encode("utf-8"))
            return
        if self._proc and self._proc.stdin:
            self._proc.stdin.write(text.encode("utf-8"))
            self._proc.stdin.flush()

    def wait(self) -> int:
        if self._winpty is not None:
            while self._winpty.isalive():
                time.sleep(0.1)
            return int(getattr(self._winpty, "exitstatus", 0) or 0)
        assert self._proc is not None
        return self._proc.wait(timeout=10)

    def terminate(self) -> None:
        if self._winpty is not None:
            try:
                self._winpty.terminate(force=True)
            except (OSError, RuntimeError):
                pass
            return
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except OSError:
                pass
        self.close()

    def close(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None


def _prune_flows() -> None:
    cutoff = time.time() - FLOW_TTL
    for fid in [k for k, v in _flows.items() if float(v.get("created", 0)) < cutoff and v.get("status") != "waiting"]:
        _flows.pop(fid, None)


def _pick_auth_url(buf: str) -> str:
    urls = [m.group(0).rstrip(".,);]") for m in _URL_RE.finditer(buf)]
    filtered = [u for u in urls if not _IGNORE_URL_RE.match(u)]
    for u in filtered:
        if _AUTH_URL_RE.search(u):
            return u
    return filtered[0] if filtered else ""


def _logout_for_switch(tool: str, exe: str, clean_env: dict[str, str]) -> None:
    try:
        save_current_profile(tool)
    except ValueError:
        pass
    if tool not in ("claude", "codex", "agy"):
        return
    logout_cmd = [exe, "auth", "logout"] if tool == "claude" else [exe, "logout"]
    try:
        subprocess.run(logout_cmd, capture_output=True, timeout=10, stdin=subprocess.DEVNULL,
                       env=clean_env, **config.OWN_CONSOLE)
    except (OSError, subprocess.TimeoutExpired):
        pass
    invalidate_cache()


def _finish_flow(flow: dict[str, Any], rc: int, buf: str) -> None:
    tool = str(flow["tool"])
    invalidate_cache()
    on_done: Callable[[dict[str, Any], str, dict[str, Any]], None] | None = None
    payload_out: dict[str, Any] | None = None
    with _flows_lock:
        if flow["status"] == "cancelled":
            return
        if rc != 0:
            flow["status"] = "error"
            lines = [ln.strip() for ln in buf.splitlines() if ln.strip()]
            flow["error"] = (lines[-1] if lines else f"exited with code {rc}")[:240]
            return
        try:
            meta, payload = save_current_profile(tool)
            flow.update(account=meta["account"], profile=meta, payload=payload)
            payload_out = payload
            on_done = cast(Callable[[dict[str, Any], str, dict[str, Any]], None] | None, flow.get("on_done"))
        except ValueError:
            fast = _file_status(tool)
            flow["account"] = fast[1] if fast and fast[0] else TOOLS[tool].name
        flow["status"] = "done"
    if on_done and payload_out:
        on_done(flow, tool, payload_out)


def _watch_flow_proc(flow: dict[str, Any], proc: _FlowProc) -> None:
    buf, sent_enter = "", False
    try:
        while (text := proc.read()) is not None:
            clean = _ANSI_RE.sub("", text).replace("\r", "")
            buf = (buf + clean)[-3200:]
            if flow["tool"] == "gh" and not sent_enter and "press enter" in buf.lower():
                sent_enter = True
                try:
                    proc.write("\n")
                except OSError:
                    pass
            with _flows_lock:
                flow["output"] = buf
                if url := _pick_auth_url(buf):
                    flow["url"] = url
                if not flow["code"] and (m := _CODE_RE.search(buf)):
                    flow["code"] = m.group(1)
                if _INPUT_PROMPT_RE.search(buf[-300:]):
                    flow["needs_input"] = True
                if (flow["url"] or flow["code"] or flow["needs_input"]) and flow["status"] == "starting":
                    flow["status"] = "waiting"
        rc = proc.wait()
    except (OSError, subprocess.TimeoutExpired, ValueError, RuntimeError) as exc:
        with _flows_lock:
            if flow["status"] != "cancelled":
                flow.update(status="error", error=str(exc))
        return
    finally:
        proc.close()
    _finish_flow(flow, rc, buf)


def start_flow(
    tool: str, *, switch: bool = False,
    on_done: Callable[[dict[str, Any], str, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    spec = TOOLS.get(tool)
    if not spec:
        raise ValueError(f"unknown tool: {tool}")
    exe = _find_real(tool)
    if not exe:
        raise ValueError(f"{spec.name} isn't installed on {config.HOST_NAME}")
    clean_env = {k: v for k, v in os.environ.items() if k not in _TOKEN_ENV_VARS}
    if switch:
        _logout_for_switch(tool, exe, clean_env)

    cmd = [exe, *_FLOW_ARGS[tool]]
    env = {**clean_env, "NO_COLOR": "1", "BROWSER": "echo", "GH_BROWSER": "echo", "TERM": "dumb"}
    proc = _FlowProc(cmd, env)

    fid = uuid.uuid4().hex[:10]
    flow: dict[str, Any] = {
        "id": fid, "tool": tool, "name": spec.name, "status": "starting",
        "url": "", "code": "", "needs_input": False, "output": "", "error": "", "account": "",
        "profile": None, "payload": None, "synced": False, "synced_hosts": [], "failed_hosts": [],
        "created": time.time(), "proc": proc, "on_done": on_done,
    }
    with _flows_lock:
        _prune_flows()
        _flows[fid] = flow
    threading.Thread(target=_watch_flow_proc, args=(flow, proc), daemon=True, name=f"login-{tool}-{fid}").start()
    return _public_flow(flow)


def _public_flow(flow: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "tool", "name", "status", "url", "code", "needs_input", "output", "error", "account", "profile",
            "synced_hosts", "failed_hosts")
    return {k: flow[k] for k in keys}


def set_flow_sync_result(flow_id: str, synced: list[str], failed: list[str]) -> None:
    with _flows_lock:
        if flow := _flows.get(flow_id):
            flow["synced"] = True
            flow["synced_hosts"] = list(synced)
            flow["failed_hosts"] = list(failed)


def get_flow(flow_id: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    with _flows_lock:
        flow = _flows.get(flow_id)
        if not flow:
            raise KeyError("login flow not found")
        payload: dict[str, Any] | None = None
        if flow["status"] == "done" and not flow["synced"] and isinstance(flow.get("payload"), dict):
            flow["synced"] = True
            payload = cast(dict[str, Any], flow["payload"])
        return _public_flow(flow), payload


def send_flow_input(flow_id: str, text: str) -> dict[str, Any]:
    with _flows_lock:
        flow = _flows.get(flow_id)
        if not flow:
            raise KeyError("login flow not found")
        proc = cast(_FlowProc | None, flow.get("proc"))
        flow["needs_input"] = False
    if not proc:
        raise ValueError("login flow is not running")
    line = text.strip() + ("\r\n" if config.WINDOWS else "\n")
    proc.write(line)
    return _public_flow(flow)


def cancel_flow(flow_id: str) -> None:
    with _flows_lock:
        flow = _flows.get(flow_id)
        if not flow:
            return
        flow["status"] = "cancelled"
        proc = cast(_FlowProc | None, flow.get("proc"))
    if proc:
        proc.terminate()


def fleet_switch(tool: str) -> str:
    script = config.NOTES / "bin" / "switch-login.py"
    if not script.is_file():
        return ""
    try:
        r = subprocess.run([sys.executable, str(script), "--tools"], capture_output=True, text=True, timeout=20,
                           stdin=subprocess.DEVNULL, **config.OWN_CONSOLE)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if r.returncode != 0 or tool not in r.stdout.split():
        return ""
    return f"{shlex.quote(Path(sys.executable).as_posix())} {shlex.quote(script.as_posix())} {tool}"


def login_key(tool: str, switch: bool = False) -> dict[str, Any]:
    spec = TOOLS.get(tool)
    if not spec:
        raise ValueError(f"unknown tool: {tool}")
    exe = find(tool)
    if not exe:
        raise ValueError(f"{spec.name} isn't installed on {config.HOST_NAME}")
    if _signed_in(tool, exe) and not switch:
        raise ValueError(f"{spec.name} is already signed in on {config.HOST_NAME}")
    invalidate_cache()
    run = (fleet_switch(tool) or spec.switch) if switch else spec.login
    status_cmd = " ".join(spec.status)
    match tool:
        case "opencode":
            check = (f'esc=$(printf "\\033"); {status_cmd} 2>/dev/null | sed "s/${{esc}}\\[[0-9;]*m//g" '
                     "| grep -Eq '(^|[[:space:]])[1-9][0-9]*[[:space:]]+credential'")
        case "agy":
            check = (f"_out=$({status_cmd} 2>&1) && ! printf '%s' \"$_out\" | grep -qi 'sign in' "
                     "&& printf '%s' \"$_out\" | grep -q \"$(printf '\\t')\"")
        case _:
            check = f"{status_cmd} >/dev/null 2>&1"
    done = f"echo; {check} && echo 'Signed in. You can close this tab.' " \
           "|| echo 'Not signed in yet: run it again from Settings → General → Logins.'"
    what = "account switch" if switch else "login"
    return {"id": f"login-{tool}", "label": f"{spec.name} {what}", "type": "shell",
            "cwd": str(Path.home()), "text": f"{run}; {done}"}


changes.on_synced("auth-profiles.json", lambda: apply_synced_profiles())
