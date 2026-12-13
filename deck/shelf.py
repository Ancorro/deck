"""The shelf: saved chat turns/messages, documents (PDF, Word, raster images, text/JSON, notes), pinned links, and folders."""
import codecs
import io
import os
import re
import shutil
import subprocess
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any, Literal, cast, get_args
from urllib.parse import urlsplit

from . import config, site, store
from .projects import project_of

AddKind = Literal["turn", "nl", "doc"]
ShelfKind = Literal["turn", "nl", "doc", "link", "folder"]
KINDS: tuple[AddKind, ...] = get_args(AddKind)
MAX_TEXT = 200_000
MAX_DOC_TEXT = 2_000_000  # a document's text (a long PDF)
MAX_FILE = 30 * 1024 * 1024
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp", "image/avif")
IMAGE_EXTS: dict[str, str] = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp", ".avif": "image/avif",
}
DOC_TYPES = ("application/pdf", "text/", "application/json", DOCX, *IMAGE_TYPES)
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def path() -> Path:
    return config.DATA / "shelf.json"


_store = store.TrashStore(path)


def load() -> list[dict[str, Any]]:
    """Every item, the trash's too (with "deleted": when); trash older than store.KEEP_DELETED is dropped."""
    return _store.load()


def _save(items: list[dict[str, Any]]) -> None:
    _store.save(items)
    site.note_write("shelf.json")


def _new_id() -> str:
    return uuid.uuid4().hex[:10]


def _file_info(it: dict[str, Any]) -> dict[str, Any]:
    fi = it.get("file")
    return cast(dict[str, Any], fi) if isinstance(fi, dict) else {}


def _is_editable_type(ftype: str) -> bool:
    base = ftype.split(";")[0].strip().lower()
    return base.startswith("text/") or base == "application/json"


def _is_doc_type(ctype: str) -> bool:
    base = ctype.split(";")[0].strip().lower()
    return base.startswith(DOC_TYPES)


# ---- Word (.docx) Markdown extraction (stdlib zipfile + xml.etree.ElementTree) ----

def _docx_para(p: ET.Element) -> str:
    parts = [("\t" if el.tag == f"{_W}tab" else "\n" if el.tag == f"{_W}br" else (el.text or ""))
             for el in p.iter() if el.tag in (f"{_W}t", f"{_W}tab", f"{_W}br")]
    text = "".join(parts).strip()
    if not text:
        return ""
    ppr = p.find(f"{_W}pPr")
    style = ppr.find(f"{_W}pStyle") if ppr is not None else None
    val = style.get(f"{_W}val", "") if style is not None else ""
    if val.lower() == "title":
        return f"# {text}"
    if m := re.match(r"heading\s*([1-6])", val, re.I):
        return f"{'#' * int(m[1])} {text}"
    if ppr is not None and ppr.find(f"{_W}numPr") is not None:
        return f"- {text}"
    return text


def _docx_table(tbl: ET.Element) -> str:
    rows: list[list[str]] = []
    for tr in tbl.findall(f"{_W}tr"):
        cells = [" ".join("".join(el.text or "" for el in tc.iter(f"{_W}t")).split()).replace("|", "\\|")
                 for tc in tr.findall(f"{_W}tc")]
        if any(cells):
            rows.append(cells)
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    def _row(r: list[str]) -> str:
        return "| " + " | ".join([*r, *([""] * (width - len(r)))]) + " |"
    sep = "| " + " | ".join("---" for _ in range(width)) + " |"
    return "\n".join([_row(rows[0]), sep, *(_row(r) for r in rows[1:])])


def extract_docx_markdown(data: bytes) -> str:
    """Extract headings, paragraphs, and tables from a .docx zip archive into clean Markdown."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
    except (zipfile.BadZipFile, KeyError, ET.ParseError, OSError):
        return ""
    body = root.find(f"{_W}body")
    if body is None:
        return ""
    blocks = [b for child in body if (b := (_docx_para(child) if child.tag == f"{_W}p"
                                            else _docx_table(child) if child.tag == f"{_W}tbl" else ""))]
    return "\n\n".join(blocks)[:MAX_DOC_TEXT]


# ---- CRUD ----

def add(raw: dict[str, Any], meta: dict[str, Any] | None = None, top: bool = False) -> dict[str, Any]:
    """Validate and store one item (turn, nl, or doc). Raises ValueError."""
    kind, text = raw.get("kind"), str(raw.get("text", "")).strip()
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    # A new note (+ Note on the shelf) starts as an empty document with a title (user 2026-12-11: "Let me add item to
    # the shelf, Right now it does not open a text editor")
    if not text and not (kind == "doc" and str(raw.get("title", "")).strip()):
        raise ValueError("nothing to save")
    if len(text) > (MAX_DOC_TEXT if kind == "doc" else MAX_TEXT):
        raise ValueError("too long")
    item: dict[str, Any] = {
        "id": _new_id(), "kind": kind, "text": text, "session": str(raw.get("session", ""))[:200],
        "title": str(raw.get("title", "")).strip()[:200], "at": time.time(),
    }
    full_meta = {**(meta or {}), **({"model": str(raw["model"])[:100]} if raw.get("model") else {})}
    if full_meta:
        item["meta"] = full_meta
    with _store.lock:
        _save([item, *load()] if top else [*load(), item])
    return item


def pin(raw: dict[str, Any], meta: dict[str, Any] | None = None, top: bool = False) -> dict[str, Any]:
    """An agent pins a web page: {url, title, note}; the same address updates in place. Raises ValueError."""
    url = str(raw.get("url", "")).strip()
    if len(url) > 2000 or not re.fullmatch(r"https?://[^\s/]+\S*", url):
        raise ValueError("url must be an http(s) address")
    project = str(raw.get("project") or (raw.get("folder") and project_of(str(raw["folder"])))
                  or (meta or {}).get("project") or "")[:300] if raw.get("main") else ""
    if raw.get("main") and not project:
        raise ValueError("main needs a project: pass your session ($DECK_SESSION_NAME) from a folder in a git repo")
    title = str(raw.get("title", "")).strip()[:200] or urlsplit(url).hostname or url
    note = str(raw.get("note", "")).strip()[:MAX_TEXT]
    with _store.lock:
        items = load()
        it = next((x for x in items if x.get("kind") == "link" and x.get("url") == url), None)
        if it:
            it.update(title=title, text=note or it.get("text", ""), at=time.time())
            it.pop("deleted", None)
        else:
            it = {"id": _new_id(), "kind": "link", "url": url, "text": note, "title": title,
                  "session": str(raw.get("session", ""))[:200], "at": time.time(), **({"meta": meta} if meta else {})}
            items = [it, *items] if top else [*items, it]
        if project:
            _make_main(items, it, project)
        _save(items)
        return it


def _make_main(items: list[dict[str, Any]], it: dict[str, Any], project: str) -> None:
    for x in items:
        if x is not it and x.get("project") == project:
            x.pop("main", None)
    it.update(project=project, main=time.time())


def main(item_id: str, project: str) -> None:
    """Make a link its project's main page, or clear it when project is empty."""
    with _store.lock:
        items = load()
        it = next((x for x in items if x["id"] == item_id and x.get("kind") == "link"), None)
        if it is None:
            raise ValueError("no such page on the shelf")
        if project:
            _make_main(items, it, str(project)[:300])
        else:
            it.pop("main", None)
        _save(items)


def arrange(order: list[dict[str, Any]], new_folders: list[dict[str, Any]]) -> None:
    """Reorder live items and group into folders; empty live folders are dropped."""
    with _store.lock:
        items = load()
        known = {x["id"] for x in items}
        for f in new_folders or []:
            fid = str(f.get("id", ""))
            if fid and fid not in known:
                items.append({"id": fid, "kind": "folder", "text": "", "title": str(f.get("title") or "Folder")[:200],
                              "at": time.time()})
        by_id = {x["id"]: x for x in items}
        folders = {x["id"] for x in items if x.get("kind") == "folder" and not x.get("deleted")}
        placed: list[dict[str, Any]] = []
        for o in order or []:
            if (x := by_id.pop(str(o.get("id", "")), None)) is None:
                continue
            folder = str(o.get("folder") or "")
            if folder in folders and x.get("kind") != "folder":
                x["folder"] = folder
            else:
                x.pop("folder", None)
            placed.append(x)
        rest = [x for x in items if x["id"] in by_id]
        new = [x for x in rest if not x.get("deleted") and x.get("kind") != "folder" and not x.get("folder")]
        out = [*placed, *new, *[x for x in rest if x not in new]]
        used = {x.get("folder") for x in out if not x.get("deleted")}
        _save([x for x in out if x.get("kind") != "folder" or x.get("deleted") or x["id"] in used])


def rename(item_id: str, title: str) -> None:
    with _store.lock:
        items = load()
        for x in items:
            if x["id"] == item_id:
                x["title"] = str(title).strip()[:200] or x.get("title", "")
        _save(items)


NAME_PROMPT = ("These are notes saved together in one folder. Name the folder in 2 to 5 plain words that say what they "
               "share. Reply with the name only: no quotes, no full stop.\n\n{notes}")
STOP = frozenset("the a an and or of to in on for with from at by is are was be this that these those it its as into about "  # noqa: SIM905
                 "what how why when which your you i we our not no yes can will just also then than more most".split())


def autoname(folder_id: str) -> str:
    """Name a folder from its contents (Claude Haiku, else common title words)."""
    kids = [x for x in load() if x.get("folder") == folder_id and not x.get("deleted")]
    if not kids:
        raise ValueError("the folder is empty")
    notes = "\n\n".join(f"- {x.get('title', '')}\n{str(x['text'])[:400]}" for x in kids[:20])
    name = _ask_claude(NAME_PROMPT.format(notes=notes)) or _common_words(kids)
    rename(folder_id, name)
    return name


def _ask_claude(prompt: str) -> str:
    exe = shutil.which("claude")
    if not exe:
        return ""
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
    try:
        r = subprocess.run([exe, "-p", "--model", "haiku"], input=prompt, capture_output=True, text=True,
                           encoding="utf-8", timeout=90, cwd=str(config.DATA), env=env, **config.OWN_CONSOLE)
    except (OSError, subprocess.SubprocessError):
        return ""
    line = next((l for l in r.stdout.splitlines() if l.strip()), "")
    name = re.sub(r"^[\"'*#\s]+|[\"'*.\s]+$", "", line)
    return name[:60] if r.returncode == 0 and 0 < len(name.split()) <= 8 else ""


def _common_words(kids: list[dict[str, Any]]) -> str:
    words = Counter(w for x in kids for w in set(re.findall(r"[A-Za-z][A-Za-z0-9-]{3,}", str(x.get("title", "")).lower()))
                    if w not in STOP)
    shared = [w for w, n in words.most_common() if n > 1][:3]
    return " ".join(w.capitalize() for w in shared or [w for w, _ in words.most_common(3)]) or "Folder"


def _agent_entry(x: dict[str, Any], full: bool) -> str:
    what = {"turn": "whole turn", "doc": "document", "link": "pinned page"}.get(str(x["kind"]), "agent text")
    head = f"- `{x['id']}` {x.get('title') or 'Saved item'} ({what})"
    if x.get("url"):
        head += f" <{x['url']}>"
    if fi := _file_info(x):
        head += f" [file on {fi['host']}: {fi['path']}]"
    if full:
        return f"{head}\n\n{x['text']}\n"
    first = next((l.strip() for l in str(x["text"]).splitlines() if l.strip()), "")[:120]
    return f"{head}: {first}"


def for_agent(item_id: str = "", full: bool = False) -> str:
    """The shelf as Markdown for agents (GET /api/shelf/agent)."""
    live = [x for x in load() if not x.get("deleted")]
    if item_id:
        x = next((x for x in live if x["id"] == item_id and x.get("kind") != "folder"), None)
        if not x:
            return f"No shelf item {item_id}.\n"
        return "\n\n".join(filter(None, (f"# {x.get('title') or 'Saved item'}", x.get("url"), str(x["text"])))) + "\n"
    folders = {x["id"]: x for x in live if x.get("kind") == "folder"}
    out = ["# The user's shelf", ""]
    for x in live:
        if x.get("kind") == "folder":
            out += ["", f"## Folder: {x.get('title') or 'Folder'}",
                    *[_agent_entry(k, full) for k in live if k.get("folder") == x["id"]], ""]
        elif not x.get("folder") or x["folder"] not in folders:
            out.append(_agent_entry(x, full))
    if len(out) == 2:
        out.append("(empty)")
    if not full:
        out += ["", "One in full: ?id=ID. Everything: ?all=1."]
    return "\n".join(out).rstrip() + "\n"


def files_dir() -> Path:
    return config.DATA / "shelf-files"


def put_file(item_id: str, name: str, ctype: str, data: bytes) -> dict[str, Any]:
    """Store a document's file on this host plus <id>.txt; extracts Markdown for uploaded .docx files."""
    if not _is_doc_type(ctype):
        raise ValueError("only PDFs, Word files, images and text files")
    if len(data) > MAX_FILE:
        raise ValueError("file too big (30 MB at most)")
    with _store.lock:
        items = load()
        it = next((x for x in items if x["id"] == item_id and x.get("kind") == "doc"), None)
        if it is None:
            raise ValueError("no such document")
        if ctype.split(";")[0].strip().lower() == DOCX and (md := extract_docx_markdown(data)):
            it["text"] = md
        files_dir().mkdir(parents=True, exist_ok=True)
        f = files_dir() / item_id
        store.write_bytes(f, data)
        store.write_bytes(files_dir() / f"{item_id}.txt", str(it["text"]).encode("utf-8"))
        it["file"] = {"name": re.sub(r"[^\w .,()+-]", "_", name)[:200] or "file", "type": ctype[:100], "size": len(data),
                      "host": config.HOST_NAME, "path": str(f)}
        _save(items)
        _sweep(items)
        return it


def _write_preserving_eol(f: Path, text: str) -> None:
    with f.open("rb") as fh:
        crlf = b"\r\n" in fh.read(65536)
    body = text.replace("\r\n", "\n").replace("\n", "\r\n") if crlf else text
    store.write_bytes(f, body.encode("utf-8"))


def edit_local_linked(item_id: str, text: str) -> dict[str, Any] | None:
    """When item_id is a text/JSON file linked on this host, write text locally and return updated {host, size, mtime}."""
    with _store.lock:
        items = load()
        it = next((x for x in items if x["id"] == item_id and x.get("kind") == "doc"), None)
        fi = _file_info(it) if it is not None else {}
        if it is None or not fi.get("linked"):
            return None
        if len(text) > MAX_DOC_TEXT:
            raise ValueError("too long")
        if not _is_editable_type(str(fi.get("type", ""))):
            raise ValueError("only text documents can be edited")
        f = file_path(item_id)
        if f is None:
            return None
        _write_preserving_eol(f, text)
        st = f.stat()
        return {"host": config.HOST_NAME, "size": st.st_size, "mtime": st.st_mtime}


def edit_text(item_id: str, text: str, file_patch: dict[str, Any] | None = None) -> dict[str, Any]:
    """Edit a document's text in Review and sync back to its backing text/JSON file on this host."""
    if len(text) > MAX_DOC_TEXT:
        raise ValueError("too long")
    with _store.lock:
        items = load()
        it = next((x for x in items if x["id"] == item_id and x.get("kind") == "doc"), None)
        if it is None:
            raise ValueError("no such document")
        f, fi = file_path(item_id), _file_info(it)
        if fi and not _is_editable_type(str(fi.get("type", ""))):
            raise ValueError("only text documents can be edited")
        if file_patch and fi and fi.get("host") == file_patch.get("host"):
            fi.update(size=int(file_patch.get("size", fi.get("size", 0))),
                      mtime=float(file_patch.get("mtime", fi.get("mtime", 0))))
        elif fi and f is None:
            raise ValueError(f"its file is on {fi['host']}: edit it there")
        it["text"], it["at"] = text, time.time()
        if f is not None and fi.get("linked"):
            _write_preserving_eol(f, text)
            fi.update(size=f.stat().st_size, mtime=f.stat().st_mtime)
        elif f is not None:
            store.write_bytes(f, text.encode("utf-8"))
            fi["size"] = f.stat().st_size
            store.write_bytes(files_dir() / f"{item_id}.txt", text.encode("utf-8"))
        _save(items)
        return it


def link_info(raw: dict[str, Any]) -> dict[str, Any]:
    """Read a local file to link on the shelf: {"file": {...}, "text": ...}. Raises ValueError."""
    f = Path(str(raw.get("path", ""))).expanduser()
    if not f.is_absolute() or not f.is_file():
        raise ValueError("path must be an existing file, given in full")
    f = f.resolve()
    st = f.stat()
    if st.st_size > MAX_FILE:
        raise ValueError("file too big (30 MB at most)")
    ctype = _link_type(f)
    return {"file": {"name": f.name, "type": ctype, "size": st.st_size, "host": config.HOST_NAME, "path": str(f),
                     "linked": True, "mtime": st.st_mtime},
            "text": _linked_text(f, ctype)}


def _opt_num(v: Any) -> int | float:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def peer_link_info(info: Any) -> dict[str, Any]:
    """Validate link_info forwarded from a peer host. Raises ValueError."""
    fi = cast(dict[str, Any], info).get("file") if isinstance(info, dict) else None
    if not isinstance(fi, dict):
        raise ValueError("bad linked file")
    fd = cast(dict[str, Any], fi)
    if not all(isinstance(fd.get(k), str) and fd[k] for k in ("name", "type", "host", "path")):
        raise ValueError("bad linked file")
    if not _is_doc_type(str(fd["type"])):
        raise ValueError("only PDFs, Word files, images and text files")
    return {"file": {"name": str(fd["name"])[:200], "type": str(fd["type"])[:100], "size": _opt_num(fd.get("size")),
                     "host": str(fd["host"])[:100], "path": str(fd["path"])[:4096], "linked": True,
                     "mtime": _opt_num(fd.get("mtime"))},
            "text": str(cast(dict[str, Any], info).get("text", ""))[:MAX_DOC_TEXT]}


def link_file(raw: dict[str, Any], meta: dict[str, Any] | None = None, top: bool = False,
              info: dict[str, Any] | None = None) -> dict[str, Any]:
    """Link a live file on a host onto the shelf (updating any existing link to the same host+path)."""
    info = info or link_info(raw)
    fi = info["file"]
    with _store.lock:
        items = load()
        it = next((x for x in items if x.get("kind") == "doc" and (xf := _file_info(x)).get("linked")
                   and xf.get("host") == fi["host"] and xf.get("path") == fi["path"]), None)
        if it is None:
            it = {"id": _new_id(), "kind": "doc", "text": "", "session": str(raw.get("session", ""))[:200], "at": time.time(),
                  **({"meta": meta} if meta else {})}
            items = [it, *items] if top else [*items, it]
        it.pop("deleted", None)
        it["title"] = str(raw.get("title", "")).strip()[:200] or fi["name"]
        it["file"], it["text"] = dict(fi), info["text"]
        _save(items)
        return it


_EXT_TYPES: dict[str, str] = {
    ".pdf": "application/pdf", ".docx": DOCX, ".md": "text/markdown", ".markdown": "text/markdown",
    ".html": "text/html", ".htm": "text/html", ".json": "application/json", **IMAGE_EXTS,
}


def _link_type(f: Path) -> str:
    if mapped := _EXT_TYPES.get(f.suffix.lower()):
        return mapped
    try:
        with f.open("rb") as fh:
            chunk = fh.read(65536)
        codecs.getincrementaldecoder("utf-8")().decode(chunk, final=len(chunk) < 65536)
    except UnicodeDecodeError:
        raise ValueError("only PDFs, Word files, images and text files") from None
    return "text/plain"


def _linked_text(f: Path, ctype: str) -> str:
    """Text representation of a linked file for agents, search, and Review."""
    if _is_editable_type(ctype):
        return f.read_bytes().decode("utf-8", errors="replace").replace("\r\n", "\n")[:MAX_DOC_TEXT]
    if ctype == DOCX and (md := extract_docx_markdown(f.read_bytes())):
        return md
    return f"(linked file {f}: open it in the reader, or read the file)"


def save_item(it: dict[str, Any]) -> None:
    with _store.lock:
        _save([it if x["id"] == it["id"] else x for x in load()])


def refresh_linked(it: dict[str, Any]) -> bool:
    """Refresh a linked document's text and metadata when changed on disk; returns True if updated."""
    f = Path(str(it["file"]["path"]))
    if not f.is_file():
        return False
    st = f.stat()
    if st.st_mtime == it["file"].get("mtime") and st.st_size == it["file"].get("size"):
        return False
    it["file"].update(size=st.st_size, mtime=st.st_mtime)
    it["text"], it["at"] = _linked_text(f, str(it["file"]["type"])), time.time()
    return True


def file_path(item_id: str, items: list[dict[str, Any]] | None = None) -> Path | None:
    """This host's copy of a document's file (or the file itself, for a linked one), or None."""
    if not re.fullmatch(r"[\w-]+", item_id):
        return None
    src = load() if items is None else items
    it = next((x for x in src if x.get("id") == item_id), None)
    if it and (fi := _file_info(it)).get("linked"):
        f = Path(str(fi["path"]))
        return f if fi.get("host") == config.HOST_NAME and f.is_file() else None
    f = files_dir() / item_id
    return f if f.is_file() else None


def _sweep(items: list[dict[str, Any]]) -> None:
    keep = {x["id"] for x in items}
    for f in files_dir().glob("*"):
        if not f.name.startswith(".") and not f.name.endswith((".tmp", ".sitetmp")) and f.name.split(".")[0] not in keep:
            f.unlink(missing_ok=True)


def delete(item_id: str, forever: bool = False) -> None:
    """Move an item (or folder with its children) to the trash, or delete permanently."""
    with _store.lock:
        items = load()
        gone = {item_id} | {x["id"] for x in items if x.get("folder") == item_id and not x.get("deleted")}
        if forever:
            items = [x for x in items if x["id"] not in gone]
            _sweep(items)
        else:
            now = time.time()
            for x in items:
                if x["id"] in gone:
                    x["deleted"] = now
        _save(items)


def restore(item_id: str) -> None:
    """Restore an item (and a folder's deleted children) from the trash."""
    with _store.lock:
        items = load()
        me = next((x for x in items if x["id"] == item_id), None)
        if me is None:
            return
        when = me.get("deleted")
        for x in items:
            if x is me or (me.get("kind") == "folder" and x.get("folder") == item_id and x.get("deleted") == when):
                x.pop("deleted", None)
        live = {x["id"] for x in items if x.get("kind") == "folder" and not x.get("deleted")}
        for x in items:
            if x.get("folder") and x["folder"] not in live and not x.get("deleted"):
                x.pop("folder")
        _save(items)
