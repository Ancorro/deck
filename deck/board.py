"""The board: persistent corkboard cards shared across sessions and hosts (board.json)."""
import math
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, get_args
from urllib.parse import urlsplit

from . import config, site, store

CardKind = Literal["note", "link", "list", "status", "alert"]
KINDS: tuple[CardKind, ...] = get_args(CardKind)
MAX_TEXT = 20_000
MIN_SIZE, MAX_SIZE = 0.3, 3.0  # a card's size, pinched
PROJECT_KEY = "status-"  # a project's card: "status-<repo>"
_HTTP_URL = re.compile(r"https?://[^\s/]+\S*")


@dataclass(frozen=True, slots=True)
class LinkCard:
    kind: Literal["link"]
    title: str
    text: str
    url: str


@dataclass(frozen=True, slots=True)
class TextCard:
    kind: Literal["note", "list", "status", "alert"]
    title: str
    text: str
    url: str = ""


Card = LinkCard | TextCard


def path() -> Path:
    return config.DATA / "board.json"


_store = store.TrashStore(path)


def load() -> list[dict[str, Any]]:
    return _store.load()


def _save(cards: list[dict[str, Any]]) -> None:
    _store.save(cards)
    site.note_write("board.json")


def _parse_card(raw: dict[str, Any]) -> Card:
    title = str(raw.get("title", "")).strip()[:200]
    text = str(raw.get("text", "")).strip()
    url = str(raw.get("url") or "").strip()
    kind = str(raw.get("kind") or ("link" if url and not text else "note"))
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    if url and (len(url) > 2000 or not _HTTP_URL.fullmatch(url)):
        raise ValueError("url must be an http(s) address")
    if len(text) > MAX_TEXT:
        raise ValueError(f"text over {MAX_TEXT} characters")
    if kind == "link":
        if not url:
            raise ValueError("a link card needs a url")
        return LinkCard(kind="link", title=title or (urlsplit(url).hostname or ""), text=text, url=url)
    if not (title or text or url):
        raise ValueError("a card needs a title or text")
    return TextCard(kind=kind, title=title or (urlsplit(url).hostname or "" if url else ""), text=text, url=url)


def post(raw: dict[str, Any], meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate and store one card (or update the session's card with the same key). Raises ValueError."""
    parsed = _parse_card(raw)
    session = str(raw.get("session", ""))[:200]
    key = str(raw.get("key") or "").strip()[:100]
    with _store.lock:
        cards = load()
        shared = key.startswith(PROJECT_KEY)  # one card per project, whichever session posts
        old = next((c for c in cards if key and c.get("key") == key and (shared or c.get("session") == session)
                    and not c.get("deleted")), None)
        card: dict[str, Any] = {
            "id": old["id"] if old else uuid.uuid4().hex[:10], "title": parsed.title, "text": parsed.text,
            "kind": parsed.kind, "session": session, "at": time.time(),
            **({"key": key} if key else {}), **({"url": parsed.url} if parsed.url else {}),
            **({"meta": meta} if meta else {}),
        }
        if old:
            card["first"] = old.get("first", old["at"])
            card.update({k: old[k] for k in ("x", "y", "z", "s") if k in old})  # an update stays where it was pinned
        _save([card, *(c for c in cards if c is not old)])
        return card


def _apply_move(c: dict[str, Any], raw: dict[str, Any]) -> None:
    for k in ("x", "y", "z"):
        v = raw.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            c[k] = max(0, min(int(v), 100_000))
    tick = raw.get("tick")
    if c.get("kind") == "list" and isinstance(tick, int) and not isinstance(tick, bool):
        lines = str(c.get("text", "")).split("\n")
        if 0 <= tick < len(lines):
            ln = lines[tick]
            lines[tick] = ln[4:] if ln.startswith("[x] ") else f"[x] {ln}"
            c["text"] = "\n".join(lines)
    s = raw.get("s")
    if isinstance(s, (int, float)) and not isinstance(s, bool) and math.isfinite(s):
        c["s"] = round(max(MIN_SIZE, min(float(s), MAX_SIZE)), 3)


def move(card_id: str, raw: dict[str, Any]) -> None:
    """Update a card's pinned position/z/size or toggle a list card's line."""
    with _store.lock:
        cards = load()
        for c in cards:
            if c.get("id") == card_id:
                _apply_move(c, raw)
        _save(cards)


def delete(card_id: str, forever: bool = False) -> None:
    """To the trash can (restorable for store.KEEP_DELETED), or gone."""
    with _store.lock:
        cards, now = load(), time.time()
        _save([c for c in cards if c.get("id") != card_id] if forever
              else [{**c, "deleted": now} if c.get("id") == card_id else c for c in cards])


def restore(card_id: str) -> None:
    with _store.lock:
        cards = load()
        for c in cards:
            if c.get("id") == card_id:
                c.pop("deleted", None)
        _save(cards)
