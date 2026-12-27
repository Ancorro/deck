"""The Board's tools for agents. Runs in the agents' tool server, so it uses the standard library only."""
from __future__ import annotations

from typing import Any, Protocol


class Client(Protocol):
    session: str

    def http(self, method: str, path: str, body: dict[str, Any] | None = None) -> str: ...
    def segment(self, raw: str) -> str: ...


def post(client: Client, a: dict[str, Any]) -> str:
    payload = {k: str(a[k]) for k in ("kind", "title", "text", "url", "key") if a.get(k) not in (None, "")}
    if client.session:
        payload["session"] = client.session
    return client.http("POST", "/api/board", payload)


def delete(client: Client, a: dict[str, Any]) -> str:
    query = "?forever=1" if a.get("forever") else ""
    return client.http("DELETE", f"/api/board/{client.segment(str(a['id']))}{query}")


TOOLS: dict[str, tuple[Any, dict[str, Any]]] = {
    "board_post": (post, {"type": "object", "required": [], "properties": {
        "kind": {"type": "string", "enum": ["note", "link", "list", "status", "alert"]},
        **{k: {"type": "string"} for k in ("title", "text", "url", "key")},
    }}),
    "board_delete": (delete, {"type": "object", "required": ["id"], "properties": {
        "id": {"type": "string"}, "forever": {"type": "boolean"},
    }}),
}
