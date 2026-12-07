"""Shared JSON/bytes atomic persistence and soft-delete trash helpers."""
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath

KEEP_DELETED = 30 * 86400
_ACL_KW = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}


def restrict_windows_acl(path: Path) -> None:
    """Best-effort restrict a sensitive file's Windows ACL to the current user."""
    if sys.platform != "win32":
        return
    user = os.environ.get("USERNAME", "").strip()
    if not user:
        return
    try:
        subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(F)"],
                       capture_output=True, timeout=5, stdin=subprocess.DEVNULL, **_ACL_KW)
    except (OSError, subprocess.SubprocessError):
        pass


def safe_join(root: Path, rel: str) -> Path | None:
    """root/rel when rel is a plain relative path that stays inside root (no "..", drive, backslash, NUL or leading
    slash), else None."""
    p = PurePosixPath(rel)
    if not rel or p.is_absolute() or ".." in p.parts or any(c in rel for c in ":\\\x00"):
        return None
    return root / rel


def read_json(path: Path, default=None):
    """Load UTF-8 JSON from path, returning a fresh default copy when missing or unreadable."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        if isinstance(default, dict):
            return dict(default)
        if isinstance(default, list):
            return list(default)
        return default


def write_bytes(path: Path, data: bytes, *, mode: int | None = None,
                tmp_name: str | None = None) -> None:
    """Atomically write bytes to path via a PID/thread-scoped temp file with Windows PermissionError retry."""
    path.parent.mkdir(parents=True, exist_ok=True)
    name = tmp_name or f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp = path.with_name(name)
    existed = path.exists()
    try:
        if mode is not None and sys.platform != "win32":
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.chmod(tmp, mode)
        else:
            if mode == 0o600 and sys.platform == "win32" and not existed:
                tmp.touch()
                restrict_windows_acl(tmp)
            tmp.write_bytes(data)
            if mode is not None:
                os.chmod(tmp, mode)
        for i in range(25):
            try:
                tmp.replace(path)
                return
            except PermissionError:
                if i == 24:
                    raise
                time.sleep(0.02)
    finally:
        tmp.unlink(missing_ok=True)


def write_json(path: Path, data, *, indent: int | None = 2, ensure_ascii: bool = False,
               mode: int | None = None, trailing_newline: bool = True) -> None:
    """Atomically write UTF-8 JSON to path."""
    body = json.dumps(data, indent=indent, ensure_ascii=ensure_ascii) + ("\n" if trailing_newline else "")
    write_bytes(path, body.encode("utf-8"), mode=mode)


class TrashStore:
    """List-backed JSON store with 30-day soft deletion and restoration."""

    def __init__(self, path_fn: Callable[[], Path], *, keep: int = KEEP_DELETED, indent: int | None = 1):
        self.path_fn = path_fn
        self.keep = keep
        self.indent = indent
        self.lock = threading.RLock()

    def load(self) -> list[dict]:
        with self.lock:
            items = read_json(self.path_fn(), [])
            if not isinstance(items, list):
                return []
            now = time.time()
            return [x for x in items if isinstance(x, dict) and now - x.get("deleted", now) < self.keep]

    def save(self, items: list[dict]) -> None:
        with self.lock:
            write_json(self.path_fn(), items, indent=self.indent)

    def delete(self, item_id: str, forever: bool = False, *,
               on_purge: Callable[[list[dict]], None] | None = None) -> None:
        with self.lock:
            items = self.load()
            if forever:
                kept = [x for x in items if x.get("id") != item_id]
            else:
                kept = items
                now = time.time()
                for x in kept:
                    if x.get("id") == item_id:
                        x["deleted"] = now
            if on_purge is not None:
                on_purge(kept)
            self.save(kept)

    def restore(self, item_id: str) -> None:
        with self.lock:
            items = self.load()
            for x in items:
                if x.get("id") == item_id:
                    x.pop("deleted", None)
            self.save(items)
