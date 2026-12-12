"""Embedded full Chrome browser window for the Deck Chrome app's Web pane on Windows.

Opens a normal Chrome window (`--new-window`) in the same Deck Chrome profile (%LOCALAPPDATA%\\deck\\chrome) and
attaches it as a borderless top-level window OWNED by the Deck Chrome app window (GWLP_HWNDPARENT, NOT SetParent/
WS_CHILD). Keeping it a true top-level window lets Chromium's own FocusManager route keyboard input, omnibox, tabs,
bookmarks, extensions, and dropdowns with 100% native stability, while Win32 ownership guarantees z-order (always above
Deck, behind other apps with Deck, no second taskbar icon) and a WinEvent hook tracks Deck moves, resizes, minimizes,
and close in real time.
"""
import asyncio
import json
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, cast

from . import chrome_window, config

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32")
    _SetWindowLongPtrW = getattr(_user32, "SetWindowLongPtrW", _user32.SetWindowLongW)
    _SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    _SetWindowLongPtrW.restype = ctypes.c_ssize_t

    _ENUM_CB = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _WINEVENT_CB = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG, wintypes.LONG,
                                      wintypes.DWORD, wintypes.DWORD)

_GWL_STYLE, _GWL_EXSTYLE, _GWLP_HWNDPARENT, _GW_OWNER = -16, -20, -8, 4
# Styles a pane drops (child, caption, frame, min/max boxes, system menu, border) and the ones it gets (popup, visible,
# clip siblings and children); its extended style drops app window and edges and gets tool window (no taskbar button).
_STYLE_OFF, _STYLE_ON = 0x40000000 | 0x00C00000 | 0x00040000 | 0x00020000 | 0x00010000 | 0x00080000 | 0x00800000, \
    0x80000000 | 0x10000000 | 0x04000000 | 0x02000000
_EXSTYLE_OFF, _EXSTYLE_ON = 0x00040000 | 0x00000100 | 0x00000200, 0x00000080
_SW_HIDE = 0
_SWP_NOZORDER, _SWP_NOACTIVATE, _SWP_FRAMECHANGED, _SWP_SHOWWINDOW = 0x0004, 0x0010, 0x0020, 0x0040
_WM_CLOSE = 0x0010
_EVENT_MINIMIZESTART, _EVENT_MINIMIZEEND, _EVENT_DESTROY, _EVENT_LOCATIONCHANGE = 0x0016, 0x0017, 0x8001, 0x800B
_CHROME_CLASS = "Chrome_WidgetWin_1"
HOME_URL = "https://www.google.com/"

type Bounds = tuple[float, float, float, float, float, float, float]  # the page's #webbody: x, y, w, h, iw, ih, dpr
type Placed = tuple[int, int, int, int, int]  # the pane on screen: x, y, width, height, border


@dataclass(frozen=True, slots=True)
class Hide:
    t: Literal["hide"]


@dataclass(frozen=True, slots=True)
class Show:
    """Show the pane over the page's Web pane; open=True also opens url as a new tab in it."""
    t: Literal["show"]
    bounds: Bounds
    url: str
    open: bool


PaneCommand = Hide | Show


@dataclass
class _PaneState:
    main_hwnd: int = 0
    chrome_pid: int = 0
    pane_hwnd: int = 0
    visible: bool = False
    bounds: Bounds | None = None
    placed: Placed | None = None  # where the pane was last put while shown; None when hidden or never placed
    hook_pid: int = 0


_state = _PaneState()
_win_lock = threading.Lock()
_async_lock: asyncio.Lock | None = None


def valid_url(url: str) -> bool:
    try:
        u = urllib.parse.urlparse(url)
        return u.scheme in ("http", "https") and bool(u.netloc)
    except ValueError:
        return False


def parse(msg: dict[str, Any]) -> PaneCommand:
    """A pane command from the page's JSON. ValueError: a URL that isn't http(s)."""
    if msg.get("t") == "hide":
        return Hide(t="hide")
    url = str(msg.get("url") or "").strip()
    if url and not valid_url(url):
        raise ValueError("only http(s) URLs are allowed")

    def num(k: str, default: float = 0.0) -> float:
        return float(msg.get(k) or default)
    bounds = (num("x"), num("y"), num("w"), num("h"), num("iw"), num("ih"), num("dpr", 1.0))
    return Show(t="show", bounds=bounds, url=url, open=msg.get("t") == "open" and bool(url))


def _cdp(port: int, path: str, method: str = "GET") -> bytes | None:
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
        with urllib.request.urlopen(req, timeout=3) as r:
            return cast(bytes, r.read()) if r.status == 200 else None
    except OSError:
        return None


def _deck_titles(port: int) -> list[str]:
    """Titles of the Deck pages in the Chrome window's DevTools target list."""
    try:
        targets = json.loads(_cdp(port, "/json") or b"[]")
    except ValueError:
        return []
    if not isinstance(targets, list):
        return []
    deck = (f"127.0.0.1:{config.PORT}", f"localhost:{config.PORT}")
    return [str(td["title"]) for t in cast(list[Any], targets) if isinstance(t, dict)
            and (td := cast(dict[str, Any], t)).get("type") == "page" and td.get("title")
            and any(d in str(td.get("url") or "") for d in deck)]


def _new_tab(port: int, url: str) -> None:
    """Open url as a new tab inside the embedded full Chrome window."""
    _cdp(port, "/json/new?" + urllib.parse.quote(url, safe=":/?&=%#@!$'()*+,;~-"), "PUT")


def _win_text(fn: Callable[[int, Any, int], int], hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    fn(hwnd, buf, 256)
    return buf.value


def _win_pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _chrome_windows(pid: int | None = None, *, visible_only: bool = True) -> list[tuple[int, int, str]]:
    """(hwnd, pid, title) of Chrome's top-level windows, optionally of one browser process."""
    found: list[tuple[int, int, str]] = []

    def each(hwnd: int, _lparam: int) -> bool:
        if (not visible_only or _user32.IsWindowVisible(hwnd)) and _win_text(_user32.GetClassNameW, hwnd) == _CHROME_CLASS \
                and (pid is None or _win_pid(hwnd) == pid):
            found.append((int(hwnd), _win_pid(hwnd), _win_text(_user32.GetWindowTextW, hwnd)))
        return True

    _user32.EnumWindows(_ENUM_CB(each), 0)
    return found


def _close_legacy_children(main_hwnd: int) -> None:
    """Close any leftover WS_CHILD Chrome windows from an earlier version."""
    children: list[int] = []

    def each(hwnd: int, _lparam: int) -> bool:
        if _win_text(_user32.GetClassNameW, hwnd) == _CHROME_CLASS:
            children.append(int(hwnd))
        return True

    _user32.EnumChildWindows(main_hwnd, _ENUM_CB(each), 0)
    for h in children:
        _user32.PostMessageW(h, _WM_CLOSE, 0, 0)


def _owner(hwnd: int) -> int:
    return int(_user32.GetWindow(hwnd, _GW_OWNER) or 0)


def _find_main_window(port: int) -> tuple[int, int]:
    """The Deck Chrome app window's HWND and its browser PID, or (0, 0)."""
    if _state.main_hwnd and _user32.IsWindow(_state.main_hwnd):
        return _state.main_hwnd, _state.chrome_pid
    titles = _deck_titles(port)
    hwnd, pid = next(((h, p) for h, p, title in _chrome_windows() if titles and title in titles), (0, 0))
    if hwnd:
        _state.main_hwnd, _state.chrome_pid = hwnd, pid
        _close_legacy_children(hwnd)
        _start_tracker(pid)
    return hwnd, pid


def _attach_owned_hwnd(pane_hwnd: int, main_hwnd: int) -> None:
    """Turn pane_hwnd into a borderless top-level window OWNED by main_hwnd (no taskbar button, native focus)."""
    for which, off, on in ((_GWL_STYLE, _STYLE_OFF, _STYLE_ON), (_GWL_EXSTYLE, _EXSTYLE_OFF, _EXSTYLE_ON)):
        _user32.SetWindowLongW(pane_hwnd, which, (_user32.GetWindowLongW(pane_hwnd, which) & ~off) | on)
    _SetWindowLongPtrW(pane_hwnd, _GWLP_HWNDPARENT, main_hwnd)


def _hide_locked() -> None:
    if _state.pane_hwnd and _user32.IsWindow(_state.pane_hwnd) and _user32.IsWindowVisible(_state.pane_hwnd):
        _user32.ShowWindow(_state.pane_hwnd, _SW_HIDE)
    _state.placed = None


def _place(main_hwnd: int, b: Bounds) -> Placed:
    """Screen rectangle of the page's #webbody inside the main window's client area."""
    x, y, w, h, iw, ih, dpr = b
    cr = wintypes.RECT()
    _user32.GetClientRect(main_hwnd, ctypes.byref(cr))
    cw, ch = int(cr.right - cr.left), int(cr.bottom - cr.top)
    dpr = dpr if dpr > 0 else 1.0
    left = max(0, round((cw - iw * dpr) / 2)) if iw > 0 else 0
    top = max(0, ch - round(ih * dpr) - left) if ih > 0 else 0
    pt = wintypes.POINT(left + round(x * dpr), top + round(y * dpr))
    _user32.ClientToScreen(main_hwnd, ctypes.byref(pt))
    return int(pt.x), int(pt.y), max(1, round(w * dpr)), max(1, round(h * dpr)), round(5.5 * dpr)


def _apply_position_locked(force_frame: bool = False) -> None:
    """Put pane_hwnd over Deck's #webbody, or hide it while Deck is minimized. Caller holds _win_lock."""
    main, pane, b = _state.main_hwnd, _state.pane_hwnd, _state.bounds
    if not (main and pane and b and _state.visible and _user32.IsWindow(main) and _user32.IsWindow(pane)):
        return
    if _user32.IsIconic(main):
        _hide_locked()
        return
    target = _place(main, b)
    prev = _state.placed
    if not force_frame and prev == target and _user32.IsWindowVisible(pane):
        return
    sx, sy, pw, ph, border = target
    flags = _SWP_NOACTIVATE | _SWP_SHOWWINDOW | _SWP_NOZORDER | (_SWP_FRAMECHANGED if force_frame else 0)
    # Chrome's resize border stays outside the visible region: no top inset, `border` on the other sides
    _user32.SetWindowPos(pane, 0, sx - border, sy, pw + 2 * border, ph + border, flags)
    if force_frame or not prev or prev[2:] != target[2:]:
        _user32.SetWindowRgn(pane, _gdi32.CreateRectRgn(border, 0, border + pw, ph), True)
    _state.placed = target


def _on_event(_hook: int, event: int, hwnd: int, id_object: int, id_child: int, _thread: int, _time: int) -> None:
    """Deck's window moved, resized, minimized, restored or closed: the pane follows."""
    if id_object != 0 or id_child != 0:  # OBJID_WINDOW, CHILDID_SELF
        return
    with _win_lock:
        if int(hwnd or 0) != _state.main_hwnd:
            return
        if event == _EVENT_DESTROY:
            if _state.pane_hwnd and _user32.IsWindow(_state.pane_hwnd):
                _user32.PostMessageW(_state.pane_hwnd, _WM_CLOSE, 0, 0)
            _state.main_hwnd = _state.pane_hwnd = 0
            _state.placed = None
        elif event == _EVENT_MINIMIZESTART:
            _hide_locked()
        elif event in (_EVENT_LOCATIONCHANGE, _EVENT_MINIMIZEEND):
            _apply_position_locked()


def _track(chrome_pid: int) -> None:
    """The tracker thread: WinEvent hooks on Chrome's process and the message loop they need."""
    cb = _WINEVENT_CB(_on_event)
    hooks = [_user32.SetWinEventHook(lo, hi, 0, cb, chrome_pid, 0, 0)  # WINEVENT_OUTOFCONTEXT
             for lo, hi in ((_EVENT_MINIMIZESTART, _EVENT_MINIMIZEEND), (_EVENT_DESTROY, _EVENT_LOCATIONCHANGE))]
    msg = wintypes.MSG()
    while _user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
        _user32.TranslateMessage(ctypes.byref(msg))
        _user32.DispatchMessageW(ctypes.byref(msg))
    for h in hooks:
        if h:
            _user32.UnhookWinEvent(h)


def _start_tracker(chrome_pid: int) -> None:
    if _state.hook_pid != chrome_pid:
        _state.hook_pid = chrome_pid
        threading.Thread(target=_track, args=(chrome_pid,), name="chrome-pane-tracker", daemon=True).start()


def _open_pane(main_hwnd: int, chrome_pid: int, url: str) -> int:
    """Open a new Chrome window on url and make it the pane; its HWND, or 0 when none appeared."""
    exe = chrome_window.chrome()
    if not exe:
        return 0
    before = {h for h, _, _ in _chrome_windows(chrome_pid)}
    subprocess.Popen([exe, "--new-window", url, f"--user-data-dir={chrome_window.profile()}"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(120):
        time.sleep(0.03)
        if new := next((h for h, _, _ in _chrome_windows(chrome_pid) if h not in before and h != main_hwnd), 0):
            _attach_owned_hwnd(new, main_hwnd)
            return new
    return 0


def _ensure_pane_sync(port: int, url: str) -> bool | None:
    """Find or open the pane: True when it was just opened, False when it already existed, None when there is none."""
    with _win_lock:
        main_hwnd, chrome_pid = _find_main_window(port)
        if not main_hwnd:
            return None
        pane = _state.pane_hwnd
        if pane and _user32.IsWindow(pane) and _owner(pane) == main_hwnd:
            return False
        pane = next((h for h, _, _ in _chrome_windows(chrome_pid, visible_only=False)
                     if h != main_hwnd and _owner(h) == main_hwnd), 0)
        created = not pane
        pane = pane or _open_pane(main_hwnd, chrome_pid, url)
        _state.pane_hwnd = pane
        if created:
            _state.placed = None
        return created if pane else None


def _show_sync(b: Bounds, force_frame: bool) -> None:
    with _win_lock:
        _state.bounds, _state.visible = b, True
        _apply_position_locked(force_frame)


def _hide_sync() -> None:
    with _win_lock:
        _state.visible = False
        _hide_locked()


async def handle(msg: dict[str, Any]) -> dict[str, bool]:
    """Handle a Web pane command from the Deck Chrome app window."""
    global _async_lock
    port = chrome_window.cdp_port()
    if sys.platform != "win32" or not port:
        return {"ok": False, "supported": False}
    cmd = parse(msg)
    _async_lock = _async_lock or asyncio.Lock()
    async with _async_lock:
        match cmd:
            case Hide():
                await asyncio.to_thread(_hide_sync)
            case Show(bounds=bounds, url=url, open=open_tab):
                created = await asyncio.to_thread(_ensure_pane_sync, port, url or HOME_URL)
                if created is None:
                    return {"ok": False, "supported": False}
                await asyncio.to_thread(_show_sync, bounds, created)
                if open_tab and not created:
                    await asyncio.to_thread(_new_tab, port, url)
        return {"ok": True}
