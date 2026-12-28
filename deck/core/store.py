import copy
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any, TypedDict, cast
from urllib.parse import urlsplit

KEEP_DELETED = 30 * 86400
_HTTP_URL = re.compile(r"https?://[^\s/]+\S*")


class _AclKw(TypedDict, total=False):
    creationflags: int


_ACL_KW: _AclKw = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}


def new_id(length: int = 10) -> str:
    return uuid.uuid4().hex[:length]


def valid_http_url(url: str, max_len: int = 2000) -> bool:
    return bool(url) and len(url) <= max_len and bool(_HTTP_URL.fullmatch(url))


def url_host(url: str) -> str:
    return urlsplit(url).hostname or ""


_win_principal: str | None = None


def _win_user_principal() -> str:
    global _win_principal
    if _win_principal is not None:
        return _win_principal
    sys_root = os.environ.get("SystemRoot", r"C:\Windows")
    whoami = os.path.join(sys_root, "System32", "whoami.exe")
    try:
        out = subprocess.run(
            [whoami, "/user", "/fo", "csv", "/nh"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=5, stdin=subprocess.DEVNULL, **_ACL_KW,
        )
        m = re.search(r'"(S-1-[0-9-]+)"', out.stdout) if out.returncode == 0 else None
        if m:
            _win_principal = f"*{m[1]}"
            return _win_principal
    except (OSError, subprocess.SubprocessError):
        pass
    domain = os.environ.get("USERDOMAIN", "").strip()
    user = os.environ.get("USERNAME", "").strip()
    return f"{domain}\\{user}" if domain and user else user


def restrict_windows_acl(path: Path) -> None:
    if sys.platform != "win32":
        return
    principal = _win_user_principal()
    if not principal:
        raise OSError("Cannot determine current Windows user for ACL restriction")
    icacls = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "icacls.exe")
    res = subprocess.run(
        [icacls, str(path), "/inheritance:r", "/grant:r", f"{principal}:(F)"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=5, stdin=subprocess.DEVNULL, **_ACL_KW,
    )
    if res.returncode != 0:
        raise OSError(f"icacls failed for {path}: {(res.stderr or res.stdout).strip()}")


def stat_sig(path: Path) -> tuple[str, int, int]:
    try:
        st = path.stat()
        return (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(path), -1, -1)


def _file_sig(path: Path) -> tuple[str, int, int, object]:
    # Two settings writes can share a timestamp and size on Windows. Compare
    # the actual settings bytes before reusing a parsed value or caching a load.
    sig = stat_sig(path)
    if path.name == "settings.json" and sig[2] >= 0:
        try:
            return (*sig, path.read_bytes())
        except OSError:
            # A failed probe must not match another failed probe.
            return (*sig, object())
    return (*sig, None)


class FileCache[T]:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sig: tuple[str, int, int, object] | None = None
        self._val: T | None = None

    def peek(self, path: Path, *, valid: Callable[[T], bool] | None = None,
             clone: Callable[[T], T] | None = None) -> T | None:
        sig = _file_sig(path)
        with self._lock:
            if self._sig == sig and self._val is not None and (valid is None or valid(self._val)):
                return clone(self._val) if clone else self._val
        return None

    def last(self, path: Path, *, clone: Callable[[T], T] | None = None) -> T | None:
        key = str(path)
        with self._lock:
            if self._sig is not None and self._sig[0] == key and self._val is not None:
                return clone(self._val) if clone else self._val
        return None

    def get(self, path: Path, load: Callable[[Path], T], *,
            valid: Callable[[T], bool] | None = None,
            clone: Callable[[T], T] | None = None) -> T:
        with self._lock:
            before = _file_sig(path)
            if self._sig == before and self._val is not None and (valid is None or valid(self._val)):
                return clone(self._val) if clone else self._val
            val = load(path)
            if _file_sig(path) == before:
                self._sig = before
                self._val = clone(val) if clone else val
            return val

    def set(self, path: Path, val: T, *, clone: Callable[[T], T] | None = None) -> None:
        with self._lock:
            self._sig = _file_sig(path)
            self._val = clone(val) if clone else val

    def clear(self) -> None:
        with self._lock:
            self._sig = None
            self._val = None


class PathCache[T]:
    def __init__(self, max_entries: int = 512) -> None:
        self._lock = threading.Lock()
        self._max = max_entries
        self._entries: dict[str, tuple[tuple[str, int, int], T]] = {}

    def get(self, path: Path, load: Callable[[Path], T], *, clone: Callable[[T], T] | None = None) -> T:
        key = str(path)
        before = stat_sig(path)
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and entry[0] == before:
                return clone(entry[1]) if clone else entry[1]
        val = load(path)
        if stat_sig(path) == before:
            with self._lock:
                if key not in self._entries and len(self._entries) >= self._max:
                    self._entries.pop(next(iter(self._entries)))
                self._entries[key] = (before, clone(val) if clone else val)
        return val

    def set(self, path: Path, val: T, *, clone: Callable[[T], T] | None = None) -> None:
        key = str(path)
        sig = stat_sig(path)
        with self._lock:
            if key not in self._entries and len(self._entries) >= self._max:
                self._entries.pop(next(iter(self._entries)))
            self._entries[key] = (sig, clone(val) if clone else val)

    def invalidate(self, path: Path) -> None:
        with self._lock:
            self._entries.pop(str(path), None)


def safe_join(root: Path, rel: str) -> Path | None:
    p = PurePosixPath(rel)
    if not rel or p.is_absolute() or ".." in p.parts or any(c in rel for c in ":\\\x00"):
        return None
    return root / rel


def under_root(root: Path, rel: str, *, strip_leading: bool = False) -> Path | None:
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


def _clone_default(default: Any) -> Any:
    if isinstance(default, dict):
        return cast(dict[str, Any], default).copy()
    if isinstance(default, list):
        return cast(list[Any], default).copy()
    return default


def read_bytes(path: Path) -> bytes:
    for i in range(25):
        try:
            return path.read_bytes()
        except PermissionError:
            if i == 24:
                raise
            time.sleep(0.02)
    return path.read_bytes()


def read_text(path: Path) -> str:
    return read_bytes(path).decode("utf-8")


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(read_text(path))
    except (OSError, ValueError):
        return _clone_default(default)


def read_json_strict(path: Path, default: Any = None) -> Any:
    try:
        raw = read_text(path)
    except FileNotFoundError:
        return _clone_default(default)
    if not raw.strip():
        return _clone_default(default)
    return json.loads(raw)


def read_dict(path: Path) -> dict[str, Any]:
    return as_dict(read_json(path))


def as_dict(raw: Any) -> dict[str, Any]:
    """The value itself if it is a JSON object, else an empty one."""
    return cast(dict[str, Any], raw) if isinstance(raw, dict) else {}


def dict_list(raw: Any) -> list[dict[str, Any]]:
    return [cast(dict[str, Any], x) for x in cast(list[Any], raw) if isinstance(x, dict)] if isinstance(raw, list) else []


def _read_dict_list(path: Path) -> list[dict[str, Any]]:
    return dict_list(read_json(path))


def write_bytes(path: Path, data: bytes, *, mode: int | None = None,
                tmp_name: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    name = tmp_name or f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp = path.with_name(name)
    try:
        if mode is not None and sys.platform != "win32":
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.chmod(tmp, mode)
        else:
            if sys.platform == "win32" and mode == 0o600:
                tmp.write_bytes(b"")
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
    body = json.dumps(data, indent=indent, ensure_ascii=ensure_ascii) + ("\n" if trailing_newline else "")
    write_bytes(path, body.encode("utf-8"), mode=mode)


def read_tail(path: Path, limit: int) -> str | None:
    try:
        with open(path, "rb") as f:
            f.seek(max(0, f.seek(0, 2) - limit))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return None


def write_text_preserving_eol(path: Path, text: str) -> None:
    with path.open("rb") as fh:
        crlf = b"\r\n" in fh.read(65536)
    body = text.replace("\r\n", "\n")
    write_bytes(path, (body.replace("\n", "\r\n") if crlf else body).encode("utf-8"))


def is_junction(path: Path) -> bool:
    fn = getattr(path, "is_junction", None)
    return bool(fn and fn())


def safe_filename(name: str, limit: int = 150) -> str:
    return re.sub(r"[^\w .,()+-]", "_", name)[:limit].strip(" .") or "file"


class TrashStore:
    def __init__(self, path_fn: Callable[[], Path], *, all_trash: bool = False,
                 on_save: Callable[[], Any] | None = None) -> None:
        self.path_fn = path_fn
        self.all_trash = all_trash
        self.on_save = on_save
        self.lock = threading.RLock()
        self._cache: FileCache[list[dict[str, Any]]] = FileCache()

    def _filter(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        now = time.time()
        unmarked = 0.0 if self.all_trash else now
        return [d for d in items if now - float(d.get("deleted", unmarked)) < KEEP_DELETED]

    def load(self) -> list[dict[str, Any]]:
        with self.lock:
            return self._filter(self._cache.get(self.path_fn(), _read_dict_list, clone=copy.deepcopy))

    def load_readonly(self) -> list[dict[str, Any]]:
        with self.lock:
            return self._filter(self._cache.get(self.path_fn(), _read_dict_list))

    def load_for_write(self) -> list[dict[str, Any]]:
        p = self.path_fn()
        with self.lock:
            if (hit := self._cache.peek(p, clone=copy.deepcopy)) is not None:
                return self._filter(hit)
            raw = read_json_strict(p, [])
            if not isinstance(raw, list):
                raise ValueError(f"{p.name} must contain a JSON list")
            items = dict_list(raw)
            self._cache.set(p, items, clone=copy.deepcopy)
            return self._filter(items)

    def save(self, items: list[dict[str, Any]]) -> None:
        p = self.path_fn()
        with self.lock:
            write_json(p, items, indent=1)
            self._cache.set(p, items, clone=copy.deepcopy)
        if self.on_save is not None:
            self.on_save()

    def delete_item(self, item_id: str, *, forever: bool = False) -> None:
        with self.lock:
            items, now = self.load_for_write(), time.time()
            self.save([x for x in items if x.get("id") != item_id] if forever
                      else [{**x, "deleted": now} if x.get("id") == item_id else x for x in items])

    def restore_item(self, item_id: str) -> None:
        with self.lock:
            items = self.load_for_write()
            for x in items:
                if x.get("id") == item_id:
                    x.pop("deleted", None)
            self.save(items)
