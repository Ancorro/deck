"""Shared JSON/bytes atomic persistence, stat-signature file cache, path guards, process kill, and soft-delete trash."""
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any, TypedDict, cast

KEEP_DELETED = 30 * 86400


class _AclKw(TypedDict, total=False):
    creationflags: int


_ACL_KW: _AclKw = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}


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
        return


def stat_sig(path: Path) -> tuple[str, int, int]:
    """(path, mtime_ns, size) signature for detecting on-disk changes without reading the file."""
    try:
        st = path.stat()
        return (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(path), -1, -1)


class FileCache[T]:
    """Thread-safe stat-signature cache for a single file on disk."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sig: tuple[str, int, int] | None = None
        self._val: T | None = None

    def peek(self, path: Path, *, valid: Callable[[T], bool] | None = None,
             clone: Callable[[T], T] | None = None) -> T | None:
        sig = stat_sig(path)
        with self._lock:
            if self._sig == sig and self._val is not None and (valid is None or valid(self._val)):
                return clone(self._val) if clone else self._val
        return None

    def get(self, path: Path, load: Callable[[Path], T], *,
            valid: Callable[[T], bool] | None = None,
            clone: Callable[[T], T] | None = None) -> T:
        if (hit := self.peek(path, valid=valid, clone=clone)) is not None:
            return hit
        val = load(path)
        self.set(path, val, clone=clone)
        return val

    def set(self, path: Path, val: T, *, clone: Callable[[T], T] | None = None) -> None:
        with self._lock:
            self._sig = stat_sig(path)
            self._val = clone(val) if clone else val

    def clear(self) -> None:
        with self._lock:
            self._sig = None
            self._val = None


def safe_join(root: Path, rel: str) -> Path | None:
    """root/rel when rel is a plain relative path that stays inside root (no "..", drive, backslash, NUL or leading
    slash), else None."""
    p = PurePosixPath(rel)
    if not rel or p.is_absolute() or ".." in p.parts or any(c in rel for c in ":\\\x00"):
        return None
    return root / rel


def under_root(root: Path, rel: str, *, strip_leading: bool = False) -> Path | None:
    """Resolve root/rel (following symlinks) and return it only if it stays inside root, else None."""
    try:
        base = root.resolve()
        if not rel:
            return base
        part = rel.replace("\\", "/").lstrip("/") if strip_leading else rel
        cand = (base / part).resolve()
    except OSError:
        return None
    return cand if cand == base or cand.is_relative_to(base) else None


def kill_tree(pid: int, *, still_alive: Callable[[], bool] | None = None) -> None:
    """Terminate a process group / tree by PID (taskkill /T /F on Windows, SIGTERM then SIGKILL on POSIX)."""
    if pid <= 0:
        return
    check = still_alive or (lambda: True)
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, **_ACL_KW)
        end = time.time() + 3.0
        while time.time() < end and check():
            time.sleep(0.1)
        return
    sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
    for sig, span in ((signal.SIGTERM, 3.0), (sigkill, 1.0)):
        try:
            os.killpg(pid, sig)
        except OSError:
            break
        end = time.time() + span
        while time.time() < end and check():
            time.sleep(0.1)
        if not check():
            break


def read_json(path: Path, default: Any = None) -> Any:
    """Load UTF-8 JSON from path, returning a fresh default copy when missing or unreadable."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        if isinstance(default, dict):
            return cast(dict[str, Any], default).copy()
        if isinstance(default, list):
            return cast(list[Any], default).copy()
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


def write_json(path: Path, data: Any, *, indent: int | None = 2, ensure_ascii: bool = False,
               mode: int | None = None, trailing_newline: bool = True) -> None:
    """Atomically write UTF-8 JSON to path."""
    body = json.dumps(data, indent=indent, ensure_ascii=ensure_ascii) + ("\n" if trailing_newline else "")
    write_bytes(path, body.encode("utf-8"), mode=mode)


class TrashStore:
    """List-backed JSON store with 30-day soft deletion and restoration."""

    def __init__(self, path_fn: Callable[[], Path], *, keep: int = KEEP_DELETED,
                 indent: int | None = 1, require_deleted: bool = False) -> None:
        self.path_fn = path_fn
        self.keep = keep
        self.indent = indent
        self.require_deleted = require_deleted
        self.lock = threading.RLock()

    def load(self) -> list[dict[str, Any]]:
        with self.lock:
            items = read_json(self.path_fn(), [])
            if not isinstance(items, list):
                return []
            now = time.time()
            fallback = 0.0 if self.require_deleted else now
            raw_items = cast(list[Any], items)
            return [cast(dict[str, Any], x) for x in raw_items
                    if isinstance(x, dict) and now - float(cast(dict[str, Any], x).get("deleted", fallback)) < self.keep]

    def save(self, items: list[dict[str, Any]]) -> None:
        with self.lock:
            write_json(self.path_fn(), items, indent=self.indent)

    def delete(self, item_id: str, forever: bool = False, *,
               on_purge: Callable[[list[dict[str, Any]]], None] | None = None) -> None:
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
