"""The Board's cards and web routes."""
import math
import re
import time
from pathlib import Path
from typing import Any, Literal, get_args

from aiohttp import web

from deck.api import Fields, json_route
from deck.core import changes, config, store
from deck.features import session_info

CardKind = Literal["note", "link", "list", "status", "alert"]
KINDS: tuple[CardKind, ...] = get_args(CardKind)
MAX_TEXT = 20_000
MIN_SIZE, MAX_SIZE = 0.3, 3.0
PROJECT_KEYS = ("status-", "leads-")
_LEAD_SLUG_RE = re.compile(r"\(#([a-zA-Z0-9_.-]+)\)\s*$")
_LEAD_BULLET_RE = re.compile(r"^[-*•]\s+")
_LEAD_DONE_RE = re.compile(
    r"^(?:[-*•]\s*)?(?:"
    r"\[x\]\s+"
    r"|\[(?:done|closed|resolved|completed|cancelled|canceled|superseded)\b[^\]]*\]"
    r"|(?:done|closed|resolved|cancelled|canceled|superseded)(?=[:(\[\s]|$)"
    r"|run\s+\d+\s+\S+\s+done\b"
    r")"
    r"|\[(?:done|closed|resolved|cancelled|canceled|superseded)\]\s*(?:\(#[a-zA-Z0-9_.-]+\))?$",
    re.I,
)
_LEAD_REOPEN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^\[x\]\s+", re.I), ""),
    (re.compile(r"^\[(?:done|closed|resolved|completed|cancelled|canceled|superseded)\b[^\]]*\]\s*(?:[:\-–—]\s*)?", re.I), ""),
    (re.compile(r"^(?:done|closed|resolved|cancelled|canceled|superseded)(?:\s*[:\-–—])?\s+", re.I), ""),
    (re.compile(r"^(run\s+\d+\s+\S+)\s+done\b\s*[:\-–—]?\s*", re.I), r"\1 "),
    (re.compile(r"\s*\[(?:done|closed|resolved|cancelled|canceled|superseded)\](?=\s*(?:\(#[a-zA-Z0-9_.-]+\))?$)", re.I), ""),
)


def path() -> Path:
    return config.DATA / "board.json"


_store = store.TrashStore(path, on_save=lambda: changes.saved("board.json"))


def load() -> list[dict[str, Any]]:
    return _store.load()


def load_readonly() -> list[dict[str, Any]]:
    return _store.load_readonly()


def _clean_card(raw: dict[str, Any]) -> tuple[CardKind, str, str, str]:
    title = str(raw.get("title", "")).strip()[:200]
    text = str(raw.get("text", "")).strip()
    url = str(raw.get("url") or "").strip()
    kind = str(raw.get("kind") or ("link" if url and not text else "note"))
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    if url and not store.valid_http_url(url):
        raise ValueError("url must be an http(s) address")
    if len(text) > MAX_TEXT:
        raise ValueError(f"text over {MAX_TEXT} characters")
    if kind == "link" and not url:
        raise ValueError("a link card needs a url")
    if kind != "link" and not (title or text or url):
        raise ValueError("a card needs a title or text")
    resolved_title = title or (store.url_host(url) if url else "")
    return kind, resolved_title, text, url


def _merge_leads(previous: str, incoming: str) -> str:
    """Merge under the store lock so concurrent sessions keep unrelated leads."""
    rows: dict[str, str] = {}
    for line in (previous + "\n" + incoming).splitlines():
        line = line.strip()
        if line:
            tag = re.search(r"\(#[a-zA-Z0-9_.-]+\)$", line)
            rows[tag[0] if tag else line] = line
    merged = "\n".join(rows.values())
    if len(merged) > MAX_TEXT:
        raise ValueError("Combined leads exceed Board note size")
    return merged


def post(raw: dict[str, Any], meta: dict[str, Any] | None = None) -> dict[str, Any]:
    kind, title, text, url = _clean_card(raw)
    session = str(raw.get("session", ""))[:200]
    key = str(raw.get("key") or "").strip()[:100]
    with _store.lock:
        cards = _store.load_for_write()
        shared = key.startswith(PROJECT_KEYS)
        old = next((c for c in cards if key and c.get("key") == key and (shared or c.get("session") == session)
                    and not c.get("deleted")), None)
        if key.startswith("leads-") and kind == "note":
            text = _merge_leads(old["text"] if old else "", text)
        card: dict[str, Any] = {
            "id": old["id"] if old else store.new_id(), "title": title, "text": text,
            "kind": kind, "session": session, "at": time.time(),
            **({"key": key} if key else {}), **({"url": url} if url else {}),
            **({"meta": meta} if meta else {}),
        }
        if old:
            card["first"] = old.get("first", old["at"])
            card.update({k: old[k] for k in ("x", "y", "z", "s") if k in old})
        _store.save([card, *(c for c in cards if c is not old)])
        return card


def _toggle_lead_text(line: str) -> str:
    s = line.strip()
    if _LEAD_DONE_RE.search(s):
        s = _LEAD_BULLET_RE.sub("", s)
        for pat, repl in _LEAD_REOPEN_PATTERNS:
            s = pat.sub(repl, s)
        return s.strip()
    return f"[x] {_LEAD_BULLET_RE.sub('', s)}"


def _find_lead_index(lines: list[str], slug: str, index: int | None) -> int | None:
    if slug:
        for i, line in enumerate(lines):
            m = _LEAD_SLUG_RE.search(line.strip())
            if m and m.group(1) == slug:
                return i
        return None
    if index is not None and 0 <= index < len(lines):
        return index
    return None


def _apply_tick(c: dict[str, Any], raw: dict[str, Any]) -> None:
    tick_raw = raw.get("tick")
    tick = tick_raw if isinstance(tick_raw, int) and not isinstance(tick_raw, bool) else None
    slug = str(raw.get("slug") or "").strip()
    if c.get("kind") == "list" and tick is not None:
        lines = str(c.get("text", "")).split("\n")
        if 0 <= tick < len(lines):
            ln = lines[tick]
            lines[tick] = ln[4:] if ln.startswith("[x] ") else f"[x] {ln}"
            c["text"] = "\n".join(lines)
        return
    if not str(c.get("key") or "").startswith("leads-") or (not slug and tick is None):
        return
    lines = str(c.get("text", "")).split("\n")
    idx = _find_lead_index(lines, slug, tick)
    if idx is not None and lines[idx].strip():
        lines[idx] = _toggle_lead_text(lines[idx])
        c["text"] = "\n".join(lines)


def _apply_move(c: dict[str, Any], raw: dict[str, Any]) -> None:
    for k in ("x", "y", "z"):
        v = raw.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            c[k] = max(0, min(int(v), 100_000))
    _apply_tick(c, raw)
    s = raw.get("s")
    if isinstance(s, (int, float)) and not isinstance(s, bool) and math.isfinite(s):
        c["s"] = round(max(MIN_SIZE, min(float(s), MAX_SIZE)), 3)


def move(card_id: str, raw: dict[str, Any]) -> None:
    with _store.lock:
        cards = _store.load_for_write()
        for c in cards:
            if c.get("id") == card_id:
                _apply_move(c, raw)
        _store.save(cards)


def delete(card_id: str, forever: bool = False) -> None:
    _store.delete_item(card_id, forever=forever)


def restore(card_id: str) -> None:
    _store.restore_item(card_id)


def _post(body: Fields) -> dict[str, Any]:
    name = str(body.get("session", ""))
    return post(body, session_info.session_meta(name) if name else {})


def routes() -> list[web.RouteDef]:
    return [
        json_route("GET", "/api/board", lambda _b: load_readonly()),
        json_route("POST", "/api/board", _post),
        json_route("PUT", "/api/board/{id}", lambda b: move(b["id"], b)),
        json_route("DELETE", "/api/board/{id}", lambda b: delete(b["id"], b.get("forever") == "1")),
        json_route("POST", "/api/board/{id}/restore", lambda b: restore(b["id"])),
    ]
