"""One site on every node: revisioned snapshot replication across the ranked host order."""
import asyncio
import io
import json
import os
import tarfile
import threading
import time
from pathlib import Path
from typing import Any, Literal, cast

import aiohttp
from aiohttp import web

from . import auth, config, settings, skills, store

SiteRole = Literal["writer", "follower"]
POLL = 2  # seconds between polls of nodes above this one
MISSES = 5  # polls missed by every node above before taking writer (10 s)
WHOLE = ("settings.json", "buttons.json", "shelf.json", "board.json", "devices.json", "recent.json")
DIRS = ("shelf-files",)
PER_NODE = ("led", "folder", "hosting")
MAX_RESTORE_BYTES = 128 * 1024 * 1024

_state: dict[str, Any] = {
    "role": "follower", "rev": 0, "since": 0.0, "misses": {}, "last_seen": {},
    "caught_up": False, "synced_from": "", "handover_fails": 0,
}
_lock = threading.RLock()
_seen: dict[str, tuple[int, int]] = {}  # rel -> (size, mtime_ns)
_dirty: set[str] = set()  # rels written while this node served as writer (for handover)
_deleted: set[str] = set()  # DIRS rels deleted while this node served as writer (for handover)
_sent: dict[str, int] = {}  # follower -> rev last pushed
_push_backoff: dict[str, tuple[int, float]] = {}  # follower -> (fails, next_try_ts)
_snap_cache: tuple[int, bytes] | None = None
_wake_loop: tuple[asyncio.AbstractEventLoop, asyncio.Event] | None = None


def _rev_path() -> Path:
    return config.DATA / "site-rev.json"


def _load_rev() -> int:
    data = store.read_json(_rev_path(), {})
    try:
        return max(0, int(cast(dict[str, Any], data).get("rev") or 0)) if isinstance(data, dict) else 0
    except (TypeError, ValueError):
        return 0


def _save_rev(r: int) -> None:
    store.write_json(_rev_path(), {"rev": r}, indent=None, trailing_newline=False)


def nodes() -> list[str]:
    names = [str(h["name"]) for h in settings.hosts()["hosts"]]
    if config.HOST_NAME not in names:
        names.append(config.HOST_NAME)
    return names


def order() -> list[str]:
    s = settings.load_settings()
    names = nodes()
    raw_order = cast(list[Any], s.get("order") or [])
    chosen = [str(n) for n in raw_order if n in names]
    return chosen + [n for n in names if n not in chosen]


def above(name: str = "") -> list[str]:
    o = order()
    me = name or config.HOST_NAME
    return o[:o.index(me)] if me in o else o


def role() -> SiteRole:
    return "writer" if _state["role"] == "writer" else "follower"


def rev() -> int:
    return int(_state["rev"])


def host_of(name: str) -> dict[str, Any] | None:
    return next((h for h in settings.hosts()["hosts"] if h["name"] == name), None)


def writer() -> dict[str, Any] | None:
    if role() == "writer":
        return host_of(config.HOST_NAME)
    for n in above():
        seen = _state["last_seen"].get(n)
        if seen and seen.get("role") == "writer" and time.time() - seen["at"] < POLL * MISSES:
            return host_of(n)
    return None


def status() -> dict[str, Any]:
    return {
        "role": role(), "rev": rev(), "since": _state["since"], "order": order(),
        "writer": (writer() or {}).get("name"),
        "ready": role() == "writer" or bool(_state.get("caught_up")),
        "saved": bool(settings.load_settings().get("order")),
    }


def adopt_order(got: dict[str, Any]) -> bool:
    if settings.load_settings().get("order") or not (got.get("role") == "writer" and got.get("saved") and got.get("order")):
        return False
    settings.save_settings({"order": got["order"]})
    print(f"site: took the node order from the writer: {', '.join(got['order'])}", flush=True)
    return True


def _shared(rel: str) -> bool:
    p = rel.replace("\\", "/")
    return p in WHOLE if "/" not in p else p.split("/", 1)[0] in DIRS


def bump(rel: str = "") -> int:
    """Increment and persist the monotonic site revision."""
    global _snap_cache
    with _lock:
        nxt = max(_load_rev(), rev()) + 1
        _state["rev"] = nxt
        _snap_cache = None
        if rel and _shared(rel):
            norm = rel.replace("\\", "/")
            _dirty.add(norm)
            _deleted.discard(norm)
        _save_rev(nxt)
        return nxt


def note_write(rel: str) -> int:
    """Advance revision on the active writer immediately after a local shared-store write."""
    p_rel = rel.replace("\\", "/")
    with _lock:
        if _state["role"] != "writer" or not _shared(p_rel):
            return rev()
        try:
            st = (config.DATA / p_rel).stat()
            _seen[p_rel] = (st.st_size, st.st_mtime_ns)
        except OSError:
            pass
        nxt = bump(p_rel)
        if _wake_loop is not None:
            try:
                _wake_loop[0].call_soon_threadsafe(_wake_loop[1].set)
            except RuntimeError:
                pass
        return nxt


def _merge_settings(data: bytes, p: Path) -> bytes:
    """Keep this node's local fields and order when the writer's copy lacks an order."""
    raw_mine = store.read_json(p, {})
    mine: dict[str, Any] = cast(dict[str, Any], raw_mine) if isinstance(raw_mine, dict) else {}
    try:
        parsed = json.loads(data.decode("utf-8") or "{}")
    except ValueError:
        parsed = {}
    theirs: dict[str, Any] = cast(dict[str, Any], parsed) if isinstance(parsed, dict) else {}
    merged = {**{k: v for k, v in theirs.items() if k not in PER_NODE},
              **{k: mine[k] for k in PER_NODE if k in mine}}
    if not merged.get("order") and mine.get("order"):
        merged["order"] = mine["order"]
    return (json.dumps(merged, indent=2) + "\n").encode("utf-8")


def _files() -> list[tuple[str, Path]]:
    out = [(rel, config.DATA / rel) for rel in WHOLE]
    for d in DIRS:
        base = config.DATA / d
        if base.exists():
            out.extend((p.relative_to(config.DATA).as_posix(), p) for p in sorted(base.rglob("*"))
                       if p.is_file() and not p.name.endswith((".sitetmp", ".tmp")))
    return out


def scan(first: bool = False) -> int:
    """Detect changes and deletions across shared files; bump revision when not first."""
    with _lock:
        changed = 0
        present: set[str] = set()
        for rel, p in _files():
            try:
                st = p.stat()
            except FileNotFoundError:
                continue
            if st.st_size == 0 and rel in WHOLE:  # guard against an empty file mid-write
                continue
            present.add(rel)
            cur, old = (st.st_size, st.st_mtime_ns), _seen.get(rel)
            _seen[rel] = cur
            _deleted.discard(rel)
            if not first and old != cur:
                changed += 1
                _dirty.add(rel)
        for gone in [rel for rel in list(_seen) if rel not in present]:
            _seen.pop(gone, None)
            if not first and gone.split("/", 1)[0] in DIRS:
                changed += 1
                _deleted.add(gone)
        if changed and not first:
            bump()
        return changed


def _add_bytes(tar: tarfile.TarFile, name: str, raw: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(raw)
    tar.addfile(info, io.BytesIO(raw))


def snapshot() -> bytes:
    """All shared files as a gzipped tar with rev.txt and manifest.json (excluding temp files)."""
    global _snap_cache
    with _lock:
        cur_rev = rev()
        if _snap_cache is not None and _snap_cache[0] == cur_rev:
            return _snap_cache[1]
        buf = io.BytesIO()
        files: list[str] = []
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for rel, p in _files():
                if p.is_file():
                    try:
                        tar.add(str(p), arcname=rel)
                        files.append(rel)
                    except OSError:
                        continue
            _add_bytes(tar, "rev.txt", str(cur_rev).encode("utf-8"))
            _add_bytes(tar, "manifest.json", json.dumps({"rev": cur_rev, "files": files}).encode("utf-8"))
        out = buf.getvalue()
        _snap_cache = (cur_rev, out)
        return out


def _read_tar_member(tar: tarfile.TarFile, m: tarfile.TarInfo, budget: int) -> bytes:
    f = tar.extractfile(m)
    if f is None:
        return b""
    data = f.read(budget + 1)
    if len(data) > budget:
        raise ValueError("snapshot exceeds max size")
    return data


def _sync_disabled_skills() -> None:
    try:
        skills.apply_disabled()
    except OSError:
        return


def _apply_staged(staged: list[tuple[str, bytes]]) -> tuple[set[str], bool]:
    written: set[str] = set()
    settings_updated = False
    for rel, data in staged:
        p = config.DATA / rel
        if rel == "settings.json":
            if not data.strip():
                continue
            data = _merge_settings(data, p)
            settings_updated = True
        store.write_bytes(p, data, tmp_name=f".{p.name}.{os.getpid()}.sitetmp")
        written.add(rel)
        _deleted.discard(rel)
        try:
            st = p.stat()
            _seen[rel] = (st.st_size, st.st_mtime_ns)
        except OSError:
            pass
    return written, settings_updated


def _parse_snapshot(body: bytes) -> tuple[int, set[str] | None, list[tuple[str, bytes]]]:
    n = 0
    manifest_files: set[str] | None = None
    staged: list[tuple[str, bytes]] = []
    remaining = MAX_RESTORE_BYTES
    with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as tar:
        for m in tar.getmembers():
            rel = m.name.replace("\\", "/")
            if rel in ("rev.txt", "seq.txt"):
                data = _read_tar_member(tar, m, remaining)
                remaining -= len(data)
                n = int(data.decode("utf-8").strip() or 0)
            elif rel == "manifest.json":
                data = _read_tar_member(tar, m, remaining)
                remaining -= len(data)
                try:
                    mf = json.loads(data.decode("utf-8"))
                    if isinstance(mf, dict) and isinstance(cast(dict[str, Any], mf).get("files"), list):
                        files_raw = cast(list[Any], cast(dict[str, Any], mf)["files"])
                        manifest_files = {str(x).replace("\\", "/") for x in files_raw}
                except ValueError:
                    pass
            elif m.isfile() and _shared(rel) and store.safe_join(config.DATA, rel) is not None \
                    and not rel.endswith((".tmp", ".sitetmp")):
                data = _read_tar_member(tar, m, remaining)
                remaining -= len(data)
                staged.append((rel, data))
    return n, manifest_files, staged


def restore(body: bytes) -> int:
    """Replace shared files on this node from a writer's snapshot, replicating DIRS deletions atomically."""
    global _snap_cache
    with _lock:
        n, manifest_files, staged = _parse_snapshot(body)
        seen_files, settings_updated = _apply_staged(staged)
        keep = manifest_files if manifest_files is not None else seen_files
        for d in DIRS:
            base = config.DATA / d
            for p in list(base.rglob("*")) if base.exists() else []:
                if p.is_file() and not p.name.endswith((".tmp", ".sitetmp")):
                    rel = p.relative_to(config.DATA).as_posix()
                    if rel not in keep:
                        p.unlink(missing_ok=True)
                        _seen.pop(rel, None)
        _state["rev"], _state["caught_up"], _snap_cache = n, True, None
        persisted = max(_load_rev(), n)
        if persisted > 0 or _rev_path().exists():
            _save_rev(persisted)
        if settings_updated:
            _sync_disabled_skills()
        return n


def become_writer() -> None:
    global _snap_cache
    if _state["role"] != "writer":
        with _lock:
            _state["role"], _state["since"] = "writer", time.time()
            _state["caught_up"], _state["handover_fails"] = True, 0
            _dirty.clear()
            _deleted.clear()
            _sent.clear()
            _push_backoff.clear()
            _snap_cache = None
            if rev() < _load_rev():
                _state["rev"] = _load_rev()
        print(f"site: {config.HOST_NAME} serves the site now (rev {rev()})", flush=True)


def become_follower(of: str) -> None:
    if _state["role"] != "follower" or _state.get("of") != of:
        _state["role"], _state["since"], _state["of"] = "follower", time.time(), of
        _state["caught_up"], _state["synced_from"] = False, ""
        print(f"site: {config.HOST_NAME} follows {of}", flush=True)


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {auth.host_key()}"}


async def _poll(http: Any, name: str) -> dict[str, Any] | None:
    h = await asyncio.to_thread(host_of, name)
    if not h or not h.get("url"):
        return None
    try:
        async with http.get(f"{h['url'].rstrip('/')}/api/site/role", headers=_auth(),
                            timeout=aiohttp.ClientTimeout(total=POLL * 0.9, sock_connect=1.5)) as r:
            if r.status == 200:
                return cast(dict[str, Any], await r.json())
    except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
        return None
    return None


async def _pull(http: Any, h: dict[str, Any] | None, got: dict[str, Any]) -> None:
    if not h or not h.get("url"):
        return
    remote_rev, writer_name = int(got.get("rev", 0)), str(h["name"])
    if _state.get("caught_up") and _state.get("synced_from") == writer_name and rev() == remote_rev:
        return
    async with http.get(f"{h['url'].rstrip('/')}/api/site/snapshot", headers=_auth(),
                        timeout=aiohttp.ClientTimeout(total=600, sock_connect=3)) as s:
        if s.status != 200:
            return
        body = await s.read()
    await asyncio.to_thread(restore, body)
    _state["synced_from"] = writer_name


async def _push(http: Any) -> None:
    cur, now = rev(), time.time()
    peers = [h for h in settings.hosts()["hosts"] if not h["current"] and _sent.get(h["name"], -1) != cur
             and _push_backoff.get(h["name"], (0, 0.0))[1] <= now]
    if not peers:
        return
    body = await asyncio.to_thread(snapshot)

    async def one(h: dict[str, Any]) -> None:
        name = str(h["name"])
        try:
            async with http.post(f"{h['url'].rstrip('/')}/api/site/snapshot", data=body, headers=_auth(),
                                 timeout=aiohttp.ClientTimeout(total=60, sock_connect=2)) as r:
                if r.status == 200:
                    _sent[name] = cur
                    _push_backoff.pop(name, None)
                    return
                if r.status == 409:
                    _sent.pop(name, None)
                    _push_backoff[name] = (1, time.time() + 1.0)
                    print(f"site: snapshot to {name} rejected (409)", flush=True)
                    return
        except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
            pass
        fails = _push_backoff.get(name, (0, 0.0))[0] + 1
        _push_backoff[name] = (fails, time.time() + min(30.0, 2.0 * (2 ** (fails - 1))))

    await asyncio.gather(*(one(h) for h in peers))


def pack_handover() -> bytes | None:
    """Dirty/modified files and DIRS deletions since becoming writer, as a gzipped tar (or None if nothing changed)."""
    since = float(_state["since"]) - 1.0
    with _lock:
        files: list[tuple[str, bytes]] = []
        for rel, p in _files():
            if not p.is_file():
                continue
            try:
                if rel in _dirty or p.stat().st_mtime >= since:
                    data = p.read_bytes()
                    if rel in WHOLE and not data:
                        continue
                    files.append((rel, data))
            except OSError:
                continue
        deletions = sorted(_deleted)
        if not files and not deletions:
            return None
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for rel, data in files:
                _add_bytes(tar, rel, data)
            if deletions:
                _add_bytes(tar, "deletions.json", json.dumps(deletions).encode("utf-8"))
        return buf.getvalue()


async def _handover(http: Any, h: dict[str, Any] | None) -> bool:
    if not h or not h.get("url"):
        return True
    body = await asyncio.to_thread(pack_handover)
    if body is None:
        return True
    try:
        async with http.post(f"{h['url'].rstrip('/')}/api/site/replay", data=body,
                             headers={**_auth(), "Content-Type": "application/gzip"},
                             timeout=aiohttp.ClientTimeout(total=120, sock_connect=3)) as r:
            await r.read()
            if r.status == 200:
                return True
            print(f"site: handover returned HTTP {r.status}", flush=True)
            return False
    except (TimeoutError, aiohttp.ClientError, OSError):
        print("site: handover failed; retrying before stepping down", flush=True)
        return False


def _parse_handover(body: bytes) -> tuple[list[tuple[str, bytes]], list[str]]:
    remaining = MAX_RESTORE_BYTES
    deletions: list[str] = []
    staged: list[tuple[str, bytes]] = []
    with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as tar:
        for m in tar.getmembers():
            rel = m.name.replace("\\", "/")
            if rel == "deletions.json":
                data = _read_tar_member(tar, m, remaining)
                remaining -= len(data)
                try:
                    parsed = json.loads(data.decode("utf-8"))
                    if isinstance(parsed, list):
                        deletions = [str(x).replace("\\", "/") for x in cast(list[Any], parsed)]
                except ValueError:
                    pass
            elif m.isfile() and _shared(rel) and store.safe_join(config.DATA, rel) is not None \
                    and not rel.endswith((".tmp", ".sitetmp")):
                data = _read_tar_member(tar, m, remaining)
                remaining -= len(data)
                staged.append((rel, data))
    return staged, deletions


def replay_tar(body: bytes) -> int:
    """Apply a gzipped handover tar (files + deletions.json) onto the returning writer."""
    with _lock:
        staged, deletions = _parse_handover(body)
        written, settings_updated = _apply_staged(staged)
        n = len(written)
        for rel in deletions:
            if rel.split("/", 1)[0] in DIRS and (p := store.safe_join(config.DATA, rel)) is not None:
                if p.is_file():
                    p.unlink(missing_ok=True)
                _seen.pop(rel, None)
                _deleted.add(rel)
                n += 1
        if n:
            bump()
        if settings_updated:
            _sync_disabled_skills()
        return n


async def _step_down(http: Any, ready_above: str, target: dict[str, Any] | None) -> bool:
    """Hand over local writes to a higher writer before stepping down; returns False to retry next tick."""
    if role() != "writer":
        return True
    await asyncio.to_thread(scan)
    if await _handover(http, target):
        return True
    fails = int(_state.get("handover_fails", 0))
    if fails < 5:
        _state["handover_fails"] = fails + 1
        return False
    if backup := await asyncio.to_thread(pack_handover):
        await asyncio.to_thread(store.write_bytes, config.DATA / f"handover-backup-{int(time.time())}.tar.gz", backup)
    print(f"site: handover to {ready_above} failed {fails} times; backed up changes and stepping down", flush=True)
    return True


async def tick(http: Any) -> None:
    if not (await asyncio.to_thread(settings.load_settings)).get("order"):
        for n in [n for n in await asyncio.to_thread(order) if n != config.HOST_NAME]:
            if (got := await _poll(http, n)) and await asyncio.to_thread(adopt_order, got):
                break
    above_nodes = await asyncio.to_thread(above)
    polled = await asyncio.gather(*(_poll(http, n) for n in above_nodes))
    ups: list[tuple[str, dict[str, Any]]] = []
    for n, got in zip(above_nodes, polled):
        if got:
            _state["misses"][n] = 0
            _state["last_seen"][n] = {**got, "at": time.time()}
            ups.append((n, got))
        else:
            _state["misses"][n] = _state["misses"].get(n, 0) + 1
    ready_above = next((n for n, got in ups if got.get("role") == "writer" and got.get("ready")), None)
    if ready_above:
        target = await asyncio.to_thread(host_of, ready_above)
        if not await _step_down(http, ready_above, target):
            return
        _state["handover_fails"] = 0
        become_follower(ready_above)
        await _pull(http, target, next(g for n, g in ups if n == ready_above))
    elif all(_state["misses"].get(n, 0) >= MISSES for n in above_nodes):
        become_writer()
    if role() == "writer":
        await asyncio.to_thread(scan)
        await _push(http)


async def loop(app: Any) -> None:
    global _wake_loop
    _state["rev"] = _load_rev()
    await asyncio.to_thread(scan, True)
    if not above() or not auth.host_key():
        become_writer()
    ev = asyncio.Event()
    _wake_loop = (asyncio.get_running_loop(), ev)
    try:
        await asyncio.sleep(3)
        while True:
            ev.clear()
            try:
                if auth.host_key():
                    await tick(app["peer_http"])
                else:
                    become_writer()
            except (OSError, aiohttp.ClientError, TimeoutError, ValueError, RuntimeError, tarfile.TarError) as e:
                print(f"site: {e!r}", flush=True)
            try:
                await asyncio.wait_for(ev.wait(), timeout=POLL)
            except TimeoutError:
                pass
    finally:
        if _wake_loop and _wake_loop[1] is ev:
            _wake_loop = None


# ---- HTTP routes ----

def _host_only(request: web.Request) -> None:
    if request.headers.get("X-Deck-Proxy") or not auth.is_host(request.headers.get("Authorization")):
        raise web.HTTPForbidden()


async def site_role(request: web.Request) -> web.Response:
    _host_only(request)
    return web.json_response(status())


async def site_info(_request: web.Request) -> web.Response:
    w = writer() or {}
    return web.json_response({**status(), "writer_url": w.get("web") or w.get("url", ""), "me": config.HOST_NAME})


async def site_snapshot(request: web.Request) -> web.Response:
    _host_only(request)
    if request.method == "POST":
        if role() == "writer":
            return web.json_response({"error": "this node is the writer", "rev": rev()}, status=409)
        try:
            r = await asyncio.to_thread(restore, await request.read())
        except (ValueError, tarfile.TarError) as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"rev": r})
    return web.Response(body=await asyncio.to_thread(snapshot), content_type="application/gzip")


async def site_replay(request: web.Request) -> web.Response:
    _host_only(request)
    if role() != "writer":
        return web.json_response({"error": "not the writer"}, status=409)
    try:
        replayed = await asyncio.to_thread(replay_tar, await request.read())
    except (ValueError, tarfile.TarError) as e:
        return web.json_response({"error": str(e)}, status=400)
    return web.json_response({"replayed": replayed})


def routes() -> list[web.RouteDef]:
    return [
        web.get("/api/site", site_info),
        web.get("/api/site/role", site_role),
        web.get("/api/site/snapshot", site_snapshot),
        web.post("/api/site/snapshot", site_snapshot),
        web.post("/api/site/replay", site_replay),
    ]
