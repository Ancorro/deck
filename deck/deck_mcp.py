from __future__ import annotations

import json
import os
import platform
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

if __package__:
    from .prompts import prompt as _prompt
    from .prompts import tool_descriptions as _tool_descriptions
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from deck.prompts import prompt as _prompt
    from deck.prompts import tool_descriptions as _tool_descriptions

PROTOCOL = "2025-06-18"
RETRY_DELAY = 1.5
TIMEOUT = 15.0


def _q(segment: str) -> str:
    s = segment.strip()
    if not s or "/" in s or "\\" in s or s in (".", ".."):
        raise ValueError(f"invalid path segment: {segment!r}")
    return urllib.parse.quote(s, safe="")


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
    if a.get("worktree") is True:
        payload["worktree"] = True
    return payload


class DeckClient:
    def __init__(
        self, *, base_url: str = "", session: str | None = None, host: str = "", retry_delay: float = RETRY_DELAY,
    ) -> None:
        port = os.environ.get("DECK_PORT", "8787")
        self.base = (base_url or f"http://127.0.0.1:{port}").rstrip("/")
        self.session = os.environ.get("DECK_SESSION_NAME", "") if session is None else session
        self.host = host or os.environ.get("DECK_HOST_NAME") or platform.node()
        self.retry_delay = retry_delay
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, str]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=TIMEOUT) as r:
                return int(r.status), r.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            return int(e.code), e.read().decode("utf-8", errors="replace")

    def _http(self, method: str, path: str, body: dict[str, Any] | None = None) -> str:
        for attempt in range(2):
            status, raw = self._request(method, path, body)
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

    def _board_post(self, a: dict[str, Any]) -> str:
        payload = {k: str(a[k]) for k in ("kind", "title", "text", "url", "key") if a.get(k) not in (None, "")}
        if self.session:
            payload["session"] = self.session
        return self._http("POST", "/api/board", payload)

    def _board_delete(self, a: dict[str, Any]) -> str:
        qs = "?forever=1" if a.get("forever") else ""
        return self._http("DELETE", f"/api/board/{_q(str(a['id']))}{qs}")

    def _shelf_read(self, a: dict[str, Any]) -> str:
        q = {k: v for k, v in (("id", str(a["id"]) if a.get("id") else ""), ("all", "1" if a.get("all") else "")) if v}
        return self._http("GET", "/api/shelf/agent" + (f"?{urllib.parse.urlencode(q)}" if q else ""))

    def _shelf_pin(self, a: dict[str, Any]) -> str:
        payload: dict[str, Any] = {"url": str(a["url"])}
        for k in ("title", "note", "folder", "project"):
            if a.get(k):
                payload[k] = str(a[k])
        if a.get("main"):
            payload["main"] = True
        if self.session:
            payload["session"] = self.session
        return self._http("POST", "/api/shelf/pin", payload)

    def _shelf_link(self, a: dict[str, Any]) -> str:
        payload: dict[str, Any] = {"path": str(a["path"])}
        if a.get("title"):
            payload["title"] = str(a["title"])
        if self.session:
            payload["session"] = self.session
        return self._http("POST", "/api/shelf/link", payload)

    def _set_project(self, a: dict[str, Any]) -> str:
        if not self.session:
            raise ValueError("DECK_SESSION_NAME is not set; cannot update session project")
        folder = str(a["folder"]).strip()
        if not folder:
            raise ValueError("folder is required")
        return self._http("PUT", f"/api/sessions/{_q(self.session)}/project", {"folder": folder})

    def _sessions_list(self, a: dict[str, Any]) -> str:
        return self._http("GET", "/api/agent/sessions" + ("?here=1" if a.get("here") else ""))

    def _session_launch(self, a: dict[str, Any]) -> str:
        host = str(a.get("host") or "").strip() or self.host
        prefix = self._peer_prefix(host)
        if not prefix:
            host = self.host
        payload = _launch_payload(a)
        try:
            raw = self._http("POST", f"{prefix}/api/agent", payload)
        except OSError as exc:
            raise RuntimeError("Launch unconfirmed. Check sessions_list before retrying.") from exc
        result = _parse_json_dict(raw)
        if not result or not result.get("session"):
            raise RuntimeError("Missing session name. Check sessions_list before retrying.")
        name = result["session"]
        out = {"host": host, "session": name}
        if result.get("worktree"):
            out["worktree"] = result["worktree"]
        if self.session:
            try:
                self._http("PUT", "/api/settings", {"group_session": {
                    "parent": f"{self.host}/{self.session}", "child": f"{host}/{name}",
                    "title": payload.get("label") or "Agent sessions",
                }})
            except (OSError, RuntimeError) as exc:
                out["warning"] = f"Session started but folder update failed: {exc}"
        return json.dumps(out)

    def _session_read(self, a: dict[str, Any]) -> str:
        prefix = self._peer_prefix(str(a.get("host") or ""))
        qs = f"?chars={int(a['chars'])}" if a.get("chars") is not None else ""
        return self._http("GET", f"{prefix}/api/agent/sessions/{_q(str(a['name']))}{qs}")

    def _session_send(self, a: dict[str, Any]) -> str:
        prefix = self._peer_prefix(str(a.get("host") or ""))
        payload: dict[str, Any] = {"text": str(a["text"])}
        if self.session:
            payload["from"] = f"{self.host}/{self.session}"
        if a.get("attach"):
            payload["attach"] = True
        return self._http("POST", f"{prefix}/api/agent/sessions/{_q(str(a['name']))}/send", payload)

    def call(self, name: str, a: dict[str, Any]) -> str:
        fn = _HANDLERS.get(name)
        if fn is None:
            raise ValueError(f"no tool {name}")
        return fn(self, a)


_HANDLERS: dict[str, Callable[[DeckClient, dict[str, Any]], str]] = {
    "board_post": DeckClient._board_post,
    "board_delete": DeckClient._board_delete,
    "shelf_read": DeckClient._shelf_read,
    "shelf_pin": DeckClient._shelf_pin,
    "shelf_link": DeckClient._shelf_link,
    "set_project": DeckClient._set_project,
    "sessions_list": DeckClient._sessions_list,
    "session_launch": DeckClient._session_launch,
    "session_read": DeckClient._session_read,
    "session_send": DeckClient._session_send,
}


def tool(name: str, props: dict[str, Any] | None = None, required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"name": name, "inputSchema": {"type": "object", "properties": props or {}, "required": list(required)}}


_TOOL_SPECS = [
    tool(
        "board_post",
        {
            "kind": {"type": "string", "enum": ["note", "link", "list", "status", "alert"]},
            "title": {"type": "string"},
            "text": {"type": "string"},
            "url": {"type": "string"},
            "key": {"type": "string"},
        },
    ),
    tool("board_delete", {"id": {"type": "string"}, "forever": {"type": "boolean"}}, ("id",)),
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
        **{k: {"type": "string"} for k in ("agent", "text", "host", "cwd", "label", "model", "effort")},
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
]


def tools_list() -> list[dict[str, Any]]:
    descs = _tool_descriptions("deck_mcp_tools")
    return [{**t, "description": descs[t["name"]]} for t in _TOOL_SPECS]


def instructions() -> str:
    return _prompt("deck_mcp_instructions")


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
                    "serverInfo": {"name": "deck", "version": "1"}, "instructions": instructions()}, None
        case "tools/list":
            return {"tools": tools_list()}, None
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
        if not isinstance(req, dict) or (rid := req.get("id")) is None:
            continue
        r = cast(dict[str, Any], req)
        res, err = _rpc_dispatch(cli, r.get("method"), cast(dict[str, Any], r.get("params") or {}))
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, **({"error": err} if err is not None else {"result": res})}
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    serve()
