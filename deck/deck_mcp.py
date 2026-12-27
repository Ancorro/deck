from __future__ import annotations

import base64
import json
import os
import platform
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Collection
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, cast

if __package__:
    from .core import bundled
    from .core.prompts import described
    from .core.prompts import parse as _parse_prompts
    from .core.prompts import prompt as _prompt
    from .core.prompts import tool_descriptions as _tool_descriptions
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from deck.core import bundled
    from deck.core.prompts import described
    from deck.core.prompts import parse as _parse_prompts
    from deck.core.prompts import prompt as _prompt
    from deck.core.prompts import tool_descriptions as _tool_descriptions

PROTOCOL = "2025-06-18"
UI_GUIDE = Path(__file__).resolve().parent.parent / "docs" / "custom-ui.md"
UI_TEXT = (".css", ".js", ".json", ".svg")
UI_TYPES = (*UI_TEXT, ".png", ".jpg", ".webp", ".gif", ".woff2")
UI_VERSION = ".deck-version"
RETRY_DELAY = 1.5
TIMEOUT = 15.0


def _q(segment: str) -> str:
    s = segment.strip()
    if not s or "/" in s or "\\" in s or s in (".", ".."):
        raise ValueError(f"invalid path segment: {segment!r}")
    return urllib.parse.quote(s, safe="")


def _require_str(a: dict[str, Any], key: str, tool_name: str, *, strip: bool = True) -> str:
    val = a.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"{tool_name}: '{key}' must be a non-empty string")
    return val.strip() if strip else val


def _with_session_hint(exc: RuntimeError) -> RuntimeError:
    msg = str(exc)
    if msg.startswith("Deck API 404:"):
        return RuntimeError(f"{msg} (session may be closed, archived, or on another host; call sessions_list)")
    if msg.startswith("Deck API 409:") and "waiting on the user" in msg.lower():
        return RuntimeError(f"{msg} (session is paused on a user question; wait for the user or inspect with session_read)")
    return exc


def _parse_json_dict(raw: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return cast(dict[str, Any], parsed) if isinstance(parsed, dict) else None


def _launch_payload(a: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {"background_launch": True}
    for key in ("agent", "text", "cwd", "label", "model", "effort"):
        value = a.get(key, "")
        if not isinstance(value, str):
            raise ValueError(f"{key} must be a string")
        if value.strip():
            payload[key] = value.strip()
    if "agent" not in payload or "text" not in payload:
        raise ValueError("agent and text are required")
    repo = a.get("repo", "")
    branch = a.get("branch", "")
    if not isinstance(repo, str) or not isinstance(branch, str):
        raise ValueError("repo and branch must be strings")
    if repo.strip():
        payload["workspace"] = {
            "repo": repo.strip(),
            "branch": branch.strip(),
            "worktree": a.get("worktree", True) is not False,
        }
    elif a.get("worktree") is True:
        payload["worktree"] = True
    return payload


def _read_ui(folder: Path) -> dict[str, str]:
    """An interface's files as Deck stores them: text as it is, pictures and fonts as base64."""
    if not folder.is_dir():
        return {}
    return {p.name: p.read_text(encoding="utf-8-sig") if p.suffix in UI_TEXT else base64.b64encode(p.read_bytes()).decode()
            for p in sorted(folder.iterdir()) if p.is_file() and p.suffix in UI_TYPES}


def _write_ui(folder: Path, files: dict[str, str]) -> str:
    """Write saved files into folder; local files that differ move to a subfolder. Returns its name, or nothing."""
    folder.mkdir(parents=True, exist_ok=True)
    mine = [name for name, body in _read_ui(folder).items() if files.get(name) != body]
    kept = f"before-{time.strftime('%Y%m%d-%H%M%S')}" if mine else ""
    for name in mine:
        (folder / kept).mkdir(exist_ok=True)
        (folder / name).replace(folder / kept / name)
    for name, body in files.items():
        (folder / name).write_bytes(body.encode("utf-8") if Path(name).suffix in UI_TEXT else base64.b64decode(body))
    return kept


class DeckClient:
    def __init__(
        self, *, base_url: str = "", session: str | None = None, host: str = "", retry_delay: float = RETRY_DELAY,
    ) -> None:
        port = os.environ.get("DECK_PORT", "8787")
        self.base = (base_url or f"http://127.0.0.1:{port}").rstrip("/")
        self.session = os.environ.get("DECK_SESSION_NAME", "") if session is None else session
        self.host = host or os.environ.get("DECK_HOST_NAME") or platform.node()
        self.retry_delay = retry_delay
        self._off: set[str] | None = None
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _request(
        self, method: str, path: str, body: dict[str, Any] | None = None, *, timeout: float = TIMEOUT,
    ) -> tuple[int, str]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=timeout) as r:
                return int(r.status), r.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            return int(e.code), e.read().decode("utf-8", errors="replace")

    def http(
        self, method: str, path: str, body: dict[str, Any] | None = None, *, timeout: float = TIMEOUT,
    ) -> str:
        for attempt in range(2):
            status, raw = self._request(method, path, body, timeout=timeout)
            parsed = _parse_json_dict(raw)
            if status == 503 and attempt == 0 and parsed and parsed.get("retry"):
                if self.retry_delay > 0:
                    time.sleep(self.retry_delay)
                continue
            if 200 <= status < 300:
                return raw.strip() or json.dumps({"ok": True})
            msg = str(parsed["error"]) if parsed and parsed.get("error") else raw.strip()
            if parsed and parsed.get("retry"):
                msg = f"{msg} (nothing was saved; retry in a few seconds)"
            raise RuntimeError(f"Deck API {status}: {msg or 'request failed'}")
        raise RuntimeError("Deck API 503: Deck's main copy is out of reach; nothing was saved")

    def _peer_prefix(self, host: str) -> str:
        h = host.strip()
        return "" if not h or h.lower() == self.host.lower() else f"/peer/{_q(h)}"

    def segment(self, raw: str) -> str:
        return _q(raw)

    def plugins_off(self) -> set[str]:
        """Plugins the user turned off. None when Deck can't say: a call to one that is off still answers why."""
        if self._off is not None:
            return self._off
        self._off = set()
        try:
            status, raw = self._request("GET", "/api/plugins")
        except OSError:
            return self._off
        rows = (_parse_json_dict(raw) or {}).get("plugins") if status == 200 else None
        listed = [cast(dict[str, Any], r) for r in cast(list[Any], rows if isinstance(rows, list) else []) if isinstance(r, dict)]
        self._off = {str(r.get("id")) for r in listed if not r.get("enabled")}
        return self._off

    def shelf_read(self, a: dict[str, Any]) -> str:
        q = {k: v for k, v in (("id", str(a["id"]) if a.get("id") else ""), ("all", "1" if a.get("all") else "")) if v}
        return self.http("GET", "/api/shelf/agent" + (f"?{urllib.parse.urlencode(q)}" if q else ""))

    def shelf_pin(self, a: dict[str, Any]) -> str:
        payload: dict[str, Any] = {"url": _require_str(a, "url", "shelf_pin")}
        for k in ("title", "note", "folder", "project"):
            if a.get(k):
                payload[k] = str(a[k])
        if a.get("main"):
            payload["main"] = True
        if self.session:
            payload["session"] = self.session
        return self.http("POST", "/api/shelf/pin", payload)

    def shelf_link(self, a: dict[str, Any]) -> str:
        payload: dict[str, Any] = {"path": _require_str(a, "path", "shelf_link")}
        if a.get("title"):
            payload["title"] = str(a["title"])
        if self.session:
            payload["session"] = self.session
        return self.http("POST", "/api/shelf/link", payload)

    def set_project(self, a: dict[str, Any]) -> str:
        if not self.session:
            raise ValueError("DECK_SESSION_NAME is not set; cannot update session project")
        folder = _require_str(a, "folder", "set_project")
        return self.http("PUT", f"/api/sessions/{_q(self.session)}/project", {"folder": folder})

    def sessions_list(self, a: dict[str, Any]) -> str:
        return self.http("GET", "/api/agent/sessions" + ("?here=1" if a.get("here") else ""))

    def _inherit_brain(self, payload: dict[str, Any]) -> list[str]:
        """Give a launched session this one's second brain setting. A host without a second brain starts it without."""
        if not self.session:
            return []
        try:
            parent = _parse_json_dict(self.http("GET", f"/api/sessions/{_q(self.session)}/brain"))
        except (OSError, RuntimeError) as exc:
            return [f"Second brain setting not inherited: {exc}"]
        if parent and parent.get("brain") is True:
            payload["brain"] = "inherit"
        return []

    def _launch(self, path: str, payload: dict[str, Any], timeout: float) -> str:
        try:
            return self.http("POST", path, payload, timeout=timeout)
        except RuntimeError as exc:
            # Hosts on an older Deck refuse "inherit" without a second brain, before they start anything.
            if payload.get("brain") != "inherit" or "No second brain folder" not in str(exc):
                raise
            return self.http("POST", path, {k: v for k, v in payload.items() if k != "brain"}, timeout=timeout)

    def _group_child(self, child: str, title: str) -> list[str]:
        if not self.session:
            return []
        try:
            self.http("PUT", "/api/settings", {"group_session": {
                "parent": f"{self.host}/{self.session}", "child": child, "title": title,
            }})
        except (OSError, RuntimeError) as exc:
            return [f"Session started but folder update failed: {exc}"]
        return []

    def session_launch(self, a: dict[str, Any]) -> str:
        host = str(a.get("host") or "").strip() or self.host
        prefix = self._peer_prefix(host)
        if not prefix:
            host = self.host
        payload = _launch_payload(a)
        warnings = self._inherit_brain(payload)
        try:
            req_timeout = 150.0 if "workspace" in payload else TIMEOUT
            raw = self._launch(f"{prefix}/api/agent", payload, req_timeout)
        except OSError as exc:
            raise RuntimeError("Launch unconfirmed. Check sessions_list before retrying.") from exc
        result = _parse_json_dict(raw)
        if not result or not result.get("session"):
            raise RuntimeError("Missing session name. Check sessions_list before retrying.")
        name = result["session"]
        out = {"host": host, "session": name}
        if result.get("worktree"):
            out["worktree"] = result["worktree"]
        if result.get("workspace"):
            out["workspace"] = result["workspace"]
        warnings += self._group_child(f"{host}/{name}", str(payload.get("label") or "Agent sessions"))
        if warnings:
            out["warning"] = "; ".join(warnings)
        return json.dumps(out)

    def session_read(self, a: dict[str, Any]) -> str:
        prefix = self._peer_prefix(str(a.get("host") or ""))
        name = _require_str(a, "name", "session_read")
        qs = f"?chars={int(a['chars'])}" if a.get("chars") is not None else ""
        try:
            return self.http("GET", f"{prefix}/api/agent/sessions/{_q(name)}{qs}")
        except RuntimeError as exc:
            raise _with_session_hint(exc) from exc

    def session_send(self, a: dict[str, Any]) -> str:
        prefix = self._peer_prefix(str(a.get("host") or ""))
        name = _require_str(a, "name", "session_send")
        payload: dict[str, Any] = {"text": _require_str(a, "text", "session_send", strip=False)}
        if self.session:
            payload["from"] = f"{self.host}/{self.session}"
        if a.get("attach"):
            payload["attach"] = True
        try:
            return self.http("POST", f"{prefix}/api/agent/sessions/{_q(name)}/send", payload)
        except RuntimeError as exc:
            raise _with_session_hint(exc) from exc

    def _workspace_repo_targets(self, hosts_doc: dict[str, Any]) -> list[tuple[str, bool]]:
        cur_name = str(hosts_doc.get("current") or "").strip()
        rows = [cast(dict[str, Any], r) for r in cast(list[Any], hosts_doc.get("hosts") or []) if isinstance(r, dict)]
        has_current = any(
            bool(r.get("current")) or (bool(cur_name) and str(r.get("name") or "").strip().lower() == cur_name.lower())
            for r in rows
        )
        if not has_current:
            rows.append({"name": cur_name or self.host, "current": True})
        targets: list[tuple[bool, bool, str, bool]] = []
        for r in rows:
            name = str(r.get("name") or "").strip()
            is_cur = bool(r.get("current")) or (bool(cur_name) and name.lower() == cur_name.lower())
            if not name or (not is_cur and not r.get("url") and not r.get("via")):
                continue
            targets.append((bool(r.get("temp")), not is_cur, name, is_cur))
        targets.sort(key=lambda t: (t[0], t[1], t[2]))
        return [(name, is_cur) for _, _, name, is_cur in targets]

    def _workspace_repos_all(self, want_gh: bool) -> str:
        hosts_doc = _parse_json_dict(self.http("GET", "/api/hosts")) or {}
        local: list[dict[str, Any]] = []
        github: list[dict[str, Any]] = []
        checked: list[str] = []
        errors: dict[str, str] = {}
        for name, is_cur in self._workspace_repo_targets(hosts_doc):
            prefix = "" if is_cur else f"/peer/{_q(name)}"
            qs = "?github=1" if (want_gh and is_cur) else ""
            try:
                got = _parse_json_dict(self.http("GET", f"{prefix}/api/git/repos{qs}")) or {}
            except (OSError, RuntimeError) as exc:
                errors[name] = str(exc)
                continue
            checked.append(name)
            local.extend({**item, "host": name} for item in cast(list[Any], got.get("local") or []) if isinstance(item, dict))
            if not github and isinstance(got.get("github"), list):
                github = [x for x in cast(list[Any], got["github"]) if isinstance(x, dict)]
        out: dict[str, Any] = {"hosts": checked, "local": local}
        if want_gh:
            out["github"] = github
        if errors:
            out["errors"] = errors
        return json.dumps(out)

    def workspace_repos(self, a: dict[str, Any]) -> str:
        host = str(a.get("host") or "").strip()
        want_gh = bool(a.get("github"))
        if host.lower() == "all":
            return self._workspace_repos_all(want_gh)
        prefix = self._peer_prefix(host)
        qs = "?github=1" if want_gh else ""
        return self.http("GET", f"{prefix}/api/git/repos{qs}")

    def workspace_sync(self, a: dict[str, Any]) -> str:
        target = str(a.get("target_host") or "").strip() or self.host
        root = str(a.get("root") or "").strip()
        repo = str(a.get("repo") or "").strip()
        branch = str(a.get("branch") or "").strip()
        hint = str(a.get("session_hint") or "").strip()
        worktree = a.get("worktree", True) is not False
        if root:
            source = str(a.get("source_host") or "").strip() or self.host
            prefix = self._peer_prefix(source)
            payload: dict[str, Any] = {
                "root": root,
                "target_host": target,
                "branch": branch,
                "worktree": worktree,
                "include_uncommitted": a.get("include_uncommitted", True) is not False,
                "session_hint": hint,
            }
            return self.http("POST", f"{prefix}/api/git/workspace/send", payload, timeout=150.0)
        if repo:
            prefix = self._peer_prefix(target)
            payload = {"repo": repo, "branch": branch, "worktree": worktree, "session_hint": hint}
            return self.http("POST", f"{prefix}/api/git/workspace", payload, timeout=150.0)
        raise ValueError("provide root (with optional source_host) or repo")

    def _ui_folder(self, uid: str, a: dict[str, Any]) -> Path:
        if given := str(a.get("folder") or "").strip():
            return Path(given).expanduser().resolve()
        return Path(json.loads(self.http("GET", "/api/custom-ui"))["folder"]) / uid

    def _ui_open(self, uid: str, a: dict[str, Any]) -> str:
        doc = json.loads(self.http("GET", f"/api/custom-ui/{_q(uid)}"))
        folder = self._ui_folder(uid, a)
        kept = _write_ui(folder, doc["files"])
        (folder / UI_VERSION).write_text(doc["version"], encoding="utf-8")
        note = f" Files there that differed are now in {kept}/." if kept else ""
        return f"{doc['name']} is in {folder}: {', '.join(doc['files'])}.{note}"

    def _ui_save(self, uid: str, a: dict[str, Any]) -> str:
        folder = self._ui_folder(uid, a)
        files, mark = _read_ui(folder), folder / UI_VERSION
        if not files:
            raise ValueError(f"no style.css or ui.js in {folder}")
        base = mark.read_text(encoding="utf-8").strip() if mark.is_file() else ""
        old: dict[str, Any] = json.loads(self.http("GET", f"/api/custom-ui/{_q(uid)}")) if base else {}
        body: dict[str, Any] = {"files": files, "base": base, "name": a.get("name") or old.get("name") or uid,
                "description": a.get("description") or old.get("description") or ""}
        saved = json.loads(self.http("PUT", f"/api/custom-ui/{_q(uid)}", body))
        mark.write_text(saved["version"], encoding="utf-8")
        return f"Saved {saved['name']} ({uid}) from {folder}. Pages using it change now. Next: action check."

    def _ui_use(self, uid: str, _a: dict[str, Any]) -> str:
        if uid != "default":
            self.http("GET", f"/api/custom-ui/{_q(uid)}")
        self.http("PUT", "/api/settings", {"customui": "" if uid == "default" else uid})
        return f"Every device shows {uid} now. The user can switch in Settings → Appearance → Interface."

    def _ui_check(self, uid: str, _a: dict[str, Any]) -> str:
        version = json.loads(self.http("GET", f"/api/custom-ui/{_q(uid)}"))["version"]
        for _ in range(8):
            rows = json.loads(self.http("POST", f"/api/custom-ui/{_q(uid)}/report", {}))["reports"]
            if now := [r for r in rows if r["version"] == version]:
                return json.dumps(now)
            time.sleep(self.retry_delay)
        return f"No page has loaded this version yet. Open {self.base}/?ui={uid} in a browser, look at it, then check again."

    def custom_ui(self, a: dict[str, Any]) -> str:
        action, uid = str(a.get("action") or ""), str(a.get("id") or "").strip()
        if action == "guide":
            return UI_GUIDE.read_text(encoding="utf-8")
        if action == "list":
            return self.http("GET", "/api/custom-ui")
        steps = {"open": self._ui_open, "save": self._ui_save, "use": self._ui_use, "check": self._ui_check}
        if action not in steps or not uid:
            raise ValueError("action is guide, list, open, save, use or check; all but guide and list need id")
        return steps[action](uid, a)

    def call(self, name: str, a: dict[str, Any]) -> str:
        fn = _HANDLERS.get(name) or next((p.tools[name][0] for p in plugin_tools() if name in p.tools), None)
        if fn is None:
            raise ValueError(f"no tool {name}")
        return fn(self, a)


_HANDLERS: dict[str, Callable[[DeckClient, dict[str, Any]], str]] = {
    "shelf_read": DeckClient.shelf_read,
    "shelf_pin": DeckClient.shelf_pin,
    "shelf_link": DeckClient.shelf_link,
    "set_project": DeckClient.set_project,
    "sessions_list": DeckClient.sessions_list,
    "session_launch": DeckClient.session_launch,
    "session_read": DeckClient.session_read,
    "session_send": DeckClient.session_send,
    "workspace_repos": DeckClient.workspace_repos,
    "workspace_sync": DeckClient.workspace_sync,
    "custom_ui": DeckClient.custom_ui,
}


def tool(name: str, props: dict[str, Any] | None = None, required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"name": name, "inputSchema": {"type": "object", "properties": props or {}, "required": list(required)}}


_TOOL_SPECS = [
    tool("shelf_read", {"id": {"type": "string"}, "all": {"type": "boolean"}}),
    tool(
        "shelf_pin",
        {
            "url": {"type": "string"},
            "title": {"type": "string"},
            "note": {"type": "string"},
            "main": {"type": "boolean"},
            "folder": {"type": "string"},
        },
        ("url",),
    ),
    tool("shelf_link", {"path": {"type": "string"}, "title": {"type": "string"}}, ("path",)),
    tool("set_project", {"folder": {"type": "string"}}, ("folder",)),
    tool("sessions_list", {"here": {"type": "boolean"}}),
    tool("session_launch", {
        **{k: {"type": "string"} for k in ("agent", "text", "host", "cwd", "label", "model", "effort", "repo", "branch")},
        "worktree": {"type": "boolean"},
    }, ("agent", "text")),
    tool("session_read", {"name": {"type": "string"}, "host": {"type": "string"}, "chars": {"type": "integer"}}, ("name",)),
    tool(
        "session_send",
        {
            "name": {"type": "string"},
            "text": {"type": "string"},
            "host": {"type": "string"},
            "attach": {"type": "boolean"},
        },
        ("name", "text"),
    ),
    tool("workspace_repos", {"host": {"type": "string"}, "github": {"type": "boolean"}}),
    tool(
        "workspace_sync",
        {
            **{k: {"type": "string"} for k in ("source_host", "root", "repo", "target_host", "branch", "session_hint")},
            "worktree": {"type": "boolean"},
            "include_uncommitted": {"type": "boolean"},
        },
    ),
    tool("custom_ui", {
        "action": {"type": "string", "enum": ["guide", "list", "open", "save", "use", "check"]},
        **{k: {"type": "string"} for k in ("id", "folder", "name", "description")},
    }, ("action",)),
]


@dataclass(frozen=True)
class PluginTools:
    """What a plugin that comes with Deck adds for agents: its `agent.py` and INSTRUCTIONS.md."""
    id: str
    tools: dict[str, tuple[Callable[[DeckClient, dict[str, Any]], str], dict[str, Any]]]
    text: dict[str, str]


@cache
def plugin_tools() -> tuple[PluginTools, ...]:
    return tuple(
        PluginTools(b.id, agent.TOOLS, _parse_prompts((b.dir / "INSTRUCTIONS.md").read_text(encoding="utf-8")))
        for b in bundled.found() if (agent := b.load("agent")))


def tools_list(off: Collection[str] = ()) -> list[dict[str, Any]]:
    descs = _tool_descriptions("deck_mcp_tools")
    out = [{**t, "description": descs[t["name"]]} for t in _TOOL_SPECS]
    for p in plugin_tools():
        if p.id not in off:
            about = described(p.text["tools"])
            out += [{"name": name, "inputSchema": schema, "description": about[name]} for name, (_, schema) in p.tools.items()]
    return out


def instructions(off: Collection[str] = ()) -> str:
    return "\n".join([_prompt("deck_mcp_instructions"), *(p.text["instructions"] for p in plugin_tools() if p.id not in off)])


def _call_tool_rpc(client: DeckClient, params: dict[str, Any]) -> dict[str, Any]:
    try:
        args = cast(dict[str, Any], params.get("arguments") or {})
        text = client.call(str(params.get("name", "")), args)
        return {"content": [{"type": "text", "text": text}]}
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as e:
        return {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}


def _rpc_dispatch(client: DeckClient, method: Any, params: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    match method:
        case "initialize":
            return {"protocolVersion": params.get("protocolVersion", PROTOCOL), "capabilities": {"tools": {}},
                    "serverInfo": {"name": "deck", "version": "1"}, "instructions": instructions(client.plugins_off())}, None
        case "tools/list":
            return {"tools": tools_list(client.plugins_off())}, None
        case "tools/call":
            return _call_tool_rpc(client, params), None
        case "ping":
            return {}, None
        case _:
            return None, {"code": -32601, "message": f"no method {method}"}


def serve(client: DeckClient | None = None) -> None:
    cli = client or DeckClient()
    # MCP sends UTF-8 JSON even when Windows defaults to a legacy code page.
    for line in getattr(sys.stdin, "buffer", sys.stdin):
        if not line.strip():
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        r = cast(dict[str, Any], req) if isinstance(req, dict) else {}
        if (rid := r.get("id")) is None:
            continue
        res, err = _rpc_dispatch(cli, r.get("method"), cast(dict[str, Any], r.get("params") or {}))
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, **({"error": err} if err is not None else {"result": res})}
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    serve()
