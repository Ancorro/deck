"""The Code view's files and /api/file local file resolution."""
import hashlib
import mimetypes
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import config, store

MAX_BYTES = 2_000_000
MAX_ENTRIES = 2000
HEAVY = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache", ".ruff_cache",
         "target", "dist", "build", ".next", ".cache", ".gradle", ".idea", ".tox"}
_SAFE_FILE_INLINE = frozenset({
    "application/pdf", "text/plain", "text/markdown", "text/csv",
    "image/png", "image/jpeg", "image/gif", "image/webp", "image/avif", "image/bmp",
})


def native(path: str) -> Path:
    return Path(config.win_path(os.path.expanduser(path.strip())))


def under(root: Path, rel: str) -> Path:
    p = store.under_root(root, rel, strip_leading=True)
    if p is None:
        raise ValueError("that path is outside the folder")
    return p


def check_root(path: str) -> Path:
    if not path.strip():
        raise ValueError("no folder")
    root = native(path)
    if not root.is_absolute():
        raise ValueError(f"not a full path: {path}")
    if not root.is_dir():
        raise FileNotFoundError(f"folder not found: {root}")
    return root


def _is_dir(e: os.DirEntry[str]) -> bool:
    try:
        return e.is_dir()
    except OSError:
        return False


def listing(root: str, rel: str = "") -> dict[str, Any]:
    r = check_root(root)
    d = under(r, rel)
    if not d.is_dir():
        raise FileNotFoundError(f"not a folder: {rel}")
    entries: list[dict[str, Any]] = []
    more = 0
    with os.scandir(d) as it:
        items = sorted(it, key=lambda e: (not _is_dir(e), e.name.lower()))
    for e in items:
        if len(entries) >= MAX_ENTRIES:
            more += 1
            continue
        is_dir = _is_dir(e)
        row: dict[str, Any] = {"name": e.name, "dir": is_dir}
        if is_dir and e.name in HEAVY:
            row["heavy"] = True
        if not is_dir:
            try:
                row["size"] = e.stat().st_size
            except OSError:
                pass
        if e.is_symlink():
            row["link"] = True
        entries.append(row)
    return {"root": r.resolve().as_posix(), "path": d.relative_to(r.resolve()).as_posix() if d != r.resolve() else "",
            "entries": entries, "more": more}


def version(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:20]


def read(root: str, rel: str) -> dict[str, Any]:
    p = under(check_root(root), rel)
    st = p.stat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"not a file: {rel}")
    out: dict[str, Any] = {"path": rel.replace("\\", "/").lstrip("/"), "mtime": st.st_mtime, "size": st.st_size}
    if st.st_size > MAX_BYTES:
        return {**out, "big": True}
    data = p.read_bytes()
    out["version"] = version(data)
    if b"\0" in data[:8192]:
        return {**out, "binary": True}
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return {**out, "binary": True}
    bom, crlf = text.startswith("\ufeff"), "\r\n" in text[:65536]
    return {**out, "text": text.removeprefix("\ufeff").replace("\r\n", "\n"), "eol": "crlf" if crlf else "lf",
            **({"bom": True} if bom else {})}


def stat_of(root: str, rel: str) -> dict[str, float | int]:
    st = under(check_root(root), rel).stat()
    return {"mtime": st.st_mtime, "size": st.st_size}


class Conflict(Exception):
    """The file changed since the editor read it; carries what is there now."""

    def __init__(self, now: dict[str, Any]) -> None:
        super().__init__("the file changed since you opened it")
        self.now = now


def _check_write_target(root: str, rel: str, base: str | None, create: bool) -> Path:
    r = check_root(root)
    p = under(r, rel)
    if not rel.strip() or p == r.resolve():
        raise ValueError("no file name")
    if create:
        if p.exists():
            raise FileExistsError(f"{rel} already exists")
        if not p.parent.is_dir():
            raise FileNotFoundError(f"folder not found: {p.parent.relative_to(r.resolve()).as_posix()}")
    else:
        if not p.is_file():
            raise FileNotFoundError(f"file not found: {rel}")
        if base is not None and version(p.read_bytes()) != base:
            raise Conflict(read(root, rel))
    return p


def write(root: str, rel: str, text: str, base: str | None, eol: str = "", bom: bool = False,
          create: bool = False) -> dict[str, Any]:
    if len(text) > MAX_BYTES:
        raise ValueError("too long to save here")
    p = _check_write_target(root, rel, base, create)
    body = text.replace("\r\n", "\n")
    if eol == "crlf":
        body = body.replace("\n", "\r\n")
    data = (("\ufeff" if bom else "") + body).encode("utf-8")
    mode: int | None = None
    if p.exists():
        try:
            mode = stat.S_IMODE(p.stat().st_mode)
        except OSError:
            mode = None
    store.write_bytes(p, data, mode=mode)
    st = p.stat()
    return {"path": rel.replace("\\", "/").lstrip("/"), "version": version(data), "mtime": st.st_mtime, "size": st.st_size}


def is_safe_inline(ctype: str) -> bool:
    return (ctype or "").split(";")[0].strip().lower() in _SAFE_FILE_INLINE


def _is_utf8_text(resolved: Path, size: int, ctype: str) -> bool:
    binary_mime = ctype != "image/svg+xml" and (
        ctype == "application/pdf"
        or ctype.startswith(("image/", "audio/", "video/", "application/vnd.", "application/zip"))
    )
    if binary_mime or size > MAX_BYTES:
        return False
    try:
        with resolved.open("rb") as fh:
            sample = fh.read(8192)
    except OSError:
        return False
    if b"\x00" in sample:
        return False
    trims = (0, 1, 2, 3) if len(sample) == 8192 else (0,)
    for trim in trims:
        try:
            (sample[:-trim] if trim else sample).decode("utf-8")
            return True
        except UnicodeDecodeError:
            continue
    return False


def reveal_label() -> str:
    """Platform-appropriate label for revealing a file in the host file manager."""
    if config.WINDOWS:
        return "Reveal in Explorer"
    return "Reveal in Finder" if sys.platform == "darwin" else "Reveal in folder"


def resolve_file(path: str) -> tuple[Path, dict[str, Any]]:
    raw = str(path or "").strip()
    if not raw:
        raise ValueError("no file path")
    if "\x00" in raw:
        raise ValueError("invalid file path")
    if config.WINDOWS and re.match(r"^/[A-Za-z]:[\\/]", raw):
        raw = raw[1:]
    p = native(raw)
    if not p.is_absolute():
        raise ValueError(f"not a full path: {path}")
    resolved = p.resolve()
    try:
        st = resolved.stat()
    except FileNotFoundError:
        raise FileNotFoundError(f"file not found: {resolved.name}") from None
    if stat.S_ISDIR(st.st_mode):
        raise IsADirectoryError(f"that path is a folder: {resolved.name}")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"not a regular file: {resolved.name}")
    ctype = (mimetypes.guess_type(resolved.name)[0] or "application/octet-stream").split(";")[0].strip().lower()
    return resolved, {
        "path": resolved.as_posix(), "dir": resolved.parent.as_posix(), "name": resolved.name,
        "size": st.st_size, "type": ctype, "inline": is_safe_inline(ctype),
        "text": _is_utf8_text(resolved, st.st_size, ctype),
        "can_reveal": _reveal_argv(resolved) is not None, "reveal_label": reveal_label(),
    }


def _reveal_argv(f: Path) -> list[str] | None:
    """The command that opens the file manager at f, or None on a host without a desktop."""
    if config.WINDOWS:
        return ["explorer.exe", f"/select,{f}"]
    if sys.platform == "darwin":
        return ["open", "-R", str(f)]
    if (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and shutil.which("xdg-open"):
        return ["xdg-open", str(f.parent)]
    return None


def reveal_file(path: str) -> dict[str, Any]:
    """Open the host's file manager with the file selected."""
    resolved, info = resolve_file(path)
    argv = _reveal_argv(resolved)
    if argv is None:
        raise ValueError("no desktop file manager available on this host")
    subprocess.Popen(argv)
    return {"ok": True, "path": info["path"]}
