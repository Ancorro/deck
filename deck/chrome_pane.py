"""Embedded full Chrome browser window for the Deck Chrome app's Web pane on Windows.

Opens a normal Chrome window (`--new-window`) in the same Deck Chrome profile (%LOCALAPPDATA%\\deck\\chrome) and
attaches it as a borderless top-level window OWNED by the Deck Chrome app window (GWLP_HWNDPARENT, NOT SetParent/
WS_CHILD). Keeping it a true top-level window lets Chromium's own FocusManager route keyboard input, omnibox, tabs,
bookmarks, extensions, and dropdowns with 100% native stability, while Win32 ownership guarantees z-order (always above
Deck, behind other apps with Deck, no second taskbar icon) and a WinEvent hook tracks Deck moves, resizes, minimizes,
and close in real time.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass

from . import chrome_window, config

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.windll.gdi32
    _SetWindowLongPtrW = getattr(_user32, "SetWindowLongPtrW", _user32.SetWindowLongW)
    _SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    _SetWindowLongPtrW.restype = ctypes.c_ssize_t

    _GWL_STYLE = -16
    _GWL_EXSTYLE = -20
    _GWLP_HWNDPARENT = -8
    _GW_OWNER = 4

    _WS_CHILD = 0x40000000
    _WS_POPUP = 0x80000000
    _WS_VISIBLE = 0x10000000
    _WS_CLIPSIBLINGS = 0x04000000
    _WS_CLIPCHILDREN = 0x02000000
    _WS_CAPTION = 0x00C00000
    _WS_THICKFRAME = 0x00040000
    _WS_MINIMIZEBOX = 0x00020000
    _WS_MAXIMIZEBOX = 0x00010000
    _WS_SYSMENU = 0x00080000
    _WS_BORDER = 0x00800000

    _WS_EX_TOOLWINDOW = 0x00000080
    _WS_EX_APPWINDOW = 0x00040000
    _WS_EX_WINDOWEDGE = 0x00000100
    _WS_EX_CLIENTEDGE = 0x00000200

    _SW_HIDE = 0
    _SW_SHOWNA = 8
    _SWP_NOZORDER = 0x0004
    _SWP_NOACTIVATE = 0x0010
    _SWP_FRAMECHANGED = 0x0020
    _SWP_SHOWWINDOW = 0x0040
    _WM_CLOSE = 0x0010

    _EVENT_SYSTEM_MINIMIZESTART = 0x0016
    _EVENT_SYSTEM_MINIMIZEEND = 0x0017
    _EVENT_OBJECT_DESTROY = 0x8001
    _EVENT_OBJECT_LOCATIONCHANGE = 0x800B
    _OBJID_WINDOW = 0
    _WINEVENT_OUTOFCONTEXT = 0x0000

    class _RECT(ctypes.Structure):
        _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                    ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

    _ENUM_CB = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _WINEVENT_CB = ctypes.WINFUNCTYPE(
        None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND,
        wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD,
    )


@dataclass
class _PaneState:
    main_hwnd: int = 0
    chrome_pid: int = 0
    pane_hwnd: int = 0
    visible: bool = False
    # Last CSS/viewport bounds from the Deck page: (x, y, w, h, iw, ih, dpr)
    logical: tuple[float, float, float, float, float, float, float] | None = None
    # Last applied screen rect + visibility: (sx, sy, pw, ph, border, visible)
    applied: tuple[int, int, int, int, int, bool] | None = None
    hook_pid: int = 0


_state = _PaneState()
_win_lock = threading.Lock()
_async_lock: asyncio.Lock | None = None


def _get_async_lock() -> asyncio.Lock:
    global _async_lock
    if _async_lock is None:
        _async_lock = asyncio.Lock()
    return _async_lock


def valid_url(url: str) -> bool:
    try:
        u = urllib.parse.urlparse(url)
        return u.scheme in ("http", "https") and bool(u.netloc)
    except ValueError:
        return False


def _cdp_targets(port: int) -> list[dict]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2) as r:
            data = json.loads(r.read().decode("utf-8"))
            return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _cdp_new_tab(port: int, url: str) -> bool:
    """Open url as a new tab inside the embedded full Chrome window."""
    try:
        quoted = urllib.parse.quote(url, safe=":/?&=%#@!$'()*+,;~-")
        req = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?{quoted}", method="PUT")
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status == 200
    except OSError:
        return False


def _is_deck_page(target: dict) -> bool:
    if target.get("type") != "page":
        return False
    u = target.get("url") or ""
    return f"127.0.0.1:{config.PORT}" in u or f"localhost:{config.PORT}" in u


def _win_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _win_title(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    _user32.GetWindowTextW(hwnd, buf, 256)
    return buf.value


def _win_pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _list_chrome_hwnds(target_pid: int | None = None, visible_only: bool = True) -> list[tuple[int, int, str]]:
    found: list[tuple[int, int, str]] = []

    @_ENUM_CB
    def cb(hwnd, _lparam):
        if visible_only and not _user32.IsWindowVisible(hwnd):
            return True
        if _win_class(hwnd) != "Chrome_WidgetWin_1":
            return True
        pid = _win_pid(hwnd)
        if target_pid is not None and pid != target_pid:
            return True
        found.append((int(hwnd), pid, _win_title(hwnd)))
        return True

    _user32.EnumWindows(cb, 0)
    return found


def _close_legacy_children(main_hwnd: int) -> None:
    """Close any leftover WS_CHILD Chrome windows from an earlier version."""
    children: list[int] = []

    @_ENUM_CB
    def cb(hwnd, _lparam):
        if _win_class(hwnd) == "Chrome_WidgetWin_1":
            children.append(int(hwnd))
        return True

    _user32.EnumChildWindows(main_hwnd, cb, 0)
    for h in children:
        _user32.PostMessageW(h, _WM_CLOSE, 0, 0)


def _find_owned_chrome(main_hwnd: int, chrome_pid: int) -> int:
    for hwnd, _, _ in _list_chrome_hwnds(chrome_pid, visible_only=False):
        if hwnd != main_hwnd and int(_user32.GetWindow(hwnd, _GW_OWNER)) == main_hwnd:
            return hwnd
    return 0


def _find_main_window(port: int) -> tuple[int, int]:
    """Locate the Deck Chrome app window HWND and its browser PID."""
    if _state.main_hwnd and _user32.IsWindow(_state.main_hwnd):
        return _state.main_hwnd, _state.chrome_pid
    targets = _cdp_targets(port)
    deck_titles = [t.get("title", "") for t in targets if _is_deck_page(t) and t.get("title")]
    if not deck_titles:
        return 0, 0
    for hwnd, pid, title in _list_chrome_hwnds():
        if title in deck_titles:
            _state.main_hwnd = hwnd
            _state.chrome_pid = pid
            _close_legacy_children(hwnd)
            _start_tracker(pid)
            return hwnd, pid
    return 0, 0


def _attach_owned_hwnd(pane_hwnd: int, main_hwnd: int) -> None:
    """Turn pane_hwnd into a borderless top-level window OWNED by main_hwnd (no taskbar button, native focus)."""
    style = _user32.GetWindowLongW(pane_hwnd, _GWL_STYLE)
    style = (style & ~(
        _WS_CHILD | _WS_CAPTION | _WS_THICKFRAME | _WS_MINIMIZEBOX | _WS_MAXIMIZEBOX | _WS_SYSMENU | _WS_BORDER
    )) | _WS_POPUP | _WS_VISIBLE | _WS_CLIPSIBLINGS | _WS_CLIPCHILDREN
    _user32.SetWindowLongW(pane_hwnd, _GWL_STYLE, style)

    exstyle = _user32.GetWindowLongW(pane_hwnd, _GWL_EXSTYLE)
    exstyle = (exstyle & ~(_WS_EX_APPWINDOW | _WS_EX_WINDOWEDGE | _WS_EX_CLIENTEDGE)) | _WS_EX_TOOLWINDOW
    _user32.SetWindowLongW(pane_hwnd, _GWL_EXSTYLE, exstyle)

    _SetWindowLongPtrW(pane_hwnd, _GWLP_HWNDPARENT, main_hwnd)


def _apply_position_locked(force_frame: bool = False) -> None:
    """Position pane_hwnd in screen coords matching Deck's #webbody. Caller must hold _win_lock."""
    main_hwnd = _state.main_hwnd
    pane_hwnd = _state.pane_hwnd
    logical = _state.logical
    if not main_hwnd or not pane_hwnd or not logical or not _state.visible:
        return
    if not _user32.IsWindow(main_hwnd) or not _user32.IsWindow(pane_hwnd):
        return
    if _user32.IsIconic(main_hwnd):
        if _state.applied and _state.applied[5]:
            _user32.ShowWindow(pane_hwnd, _SW_HIDE)
            _state.applied = (*_state.applied[:5], False)
        return

    x, y, w, h, iw, ih, dpr = logical
    cr = _RECT()
    _user32.GetClientRect(main_hwnd, ctypes.byref(cr))
    cw, ch = int(cr.right - cr.left), int(cr.bottom - cr.top)
    dpr = dpr if dpr > 0 else 1.0
    main_left = max(0, round((cw - iw * dpr) / 2)) if iw > 0 else 0
    main_top = max(0, ch - round(ih * dpr) - main_left) if ih > 0 else 0

    pt = wintypes.POINT(main_left + round(x * dpr), main_top + round(y * dpr))
    _user32.ClientToScreen(main_hwnd, ctypes.byref(pt))
    sx, sy = int(pt.x), int(pt.y)
    pw = max(1, round(w * dpr))
    ph = max(1, round(h * dpr))
    border = round(5.5 * dpr)

    target = (sx, sy, pw, ph, border, True)
    if not force_frame and _state.applied == target and _user32.IsWindowVisible(pane_hwnd):
        return

    li = ri = bi = border
    ti = 0
    flags = _SWP_NOACTIVATE | _SWP_SHOWWINDOW | _SWP_NOZORDER
    if force_frame:
        flags |= _SWP_FRAMECHANGED
    _user32.SetWindowPos(pane_hwnd, 0, sx - li, sy - ti, pw + li + ri, ph + ti + bi, flags)
    prev = _state.applied
    if force_frame or not prev or prev[2] != pw or prev[3] != ph or prev[4] != border:
        rgn = _gdi32.CreateRectRgn(li, ti, li + pw, ti + ph)
        _user32.SetWindowRgn(pane_hwnd, rgn, True)
    _state.applied = target


def _start_tracker(chrome_pid: int) -> None:
    """Background WinEvent hook thread so pane_hwnd follows Deck moves, resizes, minimizes, and close."""
    if _state.hook_pid == chrome_pid:
        return
    _state.hook_pid = chrome_pid

    def run():
        @_WINEVENT_CB
        def on_event(_hook, event, hwnd, id_object, id_child, _thread, _time):
            if id_object != _OBJID_WINDOW or id_child != 0:
                return
            with _win_lock:
                if int(hwnd) != _state.main_hwnd:
                    return
                if event == _EVENT_OBJECT_DESTROY:
                    if _state.pane_hwnd and _user32.IsWindow(_state.pane_hwnd):
                        _user32.PostMessageW(_state.pane_hwnd, _WM_CLOSE, 0, 0)
                    _state.main_hwnd = 0
                    _state.pane_hwnd = 0
                    _state.applied = None
                elif event == _EVENT_SYSTEM_MINIMIZESTART:
                    if _state.pane_hwnd and _user32.IsWindow(_state.pane_hwnd):
                        _user32.ShowWindow(_state.pane_hwnd, _SW_HIDE)
                        if _state.applied:
                            _state.applied = (*_state.applied[:5], False)
                elif event in (_EVENT_OBJECT_LOCATIONCHANGE, _EVENT_SYSTEM_MINIMIZEEND):
                    _apply_position_locked(force_frame=False)

        h1 = _user32.SetWinEventHook(
            _EVENT_SYSTEM_MINIMIZESTART, _EVENT_SYSTEM_MINIMIZEEND,
            0, on_event, chrome_pid, 0, _WINEVENT_OUTOFCONTEXT,
        )
        h2 = _user32.SetWinEventHook(
            _EVENT_OBJECT_DESTROY, _EVENT_OBJECT_LOCATIONCHANGE,
            0, on_event, chrome_pid, 0, _WINEVENT_OUTOFCONTEXT,
        )
        msg = wintypes.MSG()
        while _user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
            _user32.TranslateMessage(ctypes.byref(msg))
            _user32.DispatchMessageW(ctypes.byref(msg))
        if h1:
            _user32.UnhookWinEvent(h1)
        if h2:
            _user32.UnhookWinEvent(h2)

    threading.Thread(target=run, name="chrome-pane-tracker", daemon=True).start()


def _ensure_pane_sync(port: int, url: str) -> tuple[int, int, bool]:
    """Ensure main_hwnd and owned full Chrome pane_hwnd exist. Returns (main_hwnd, pane_hwnd, created)."""
    with _win_lock:
        main_hwnd, chrome_pid = _find_main_window(port)
        if not main_hwnd:
            return 0, 0, False

        if _state.pane_hwnd and _user32.IsWindow(_state.pane_hwnd):
            if int(_user32.GetWindow(_state.pane_hwnd, _GW_OWNER)) == main_hwnd:
                return main_hwnd, _state.pane_hwnd, False

        existing = _find_owned_chrome(main_hwnd, chrome_pid)
        if existing:
            _state.pane_hwnd = existing
            return main_hwnd, existing, False

        exe = chrome_window.chrome()
        if not exe:
            return main_hwnd, 0, False
        before_hwnds = {h for h, _, _ in _list_chrome_hwnds(chrome_pid)}

        subprocess.Popen(
            [exe, "--new-window", url, f"--user-data-dir={chrome_window.profile()}"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        new_hwnd = 0
        for _ in range(120):
            time.sleep(0.03)
            for h, _, _ in _list_chrome_hwnds(chrome_pid):
                if h not in before_hwnds and h != main_hwnd:
                    new_hwnd = h
                    break
            if new_hwnd:
                break
        if not new_hwnd:
            return main_hwnd, 0, False

        _attach_owned_hwnd(new_hwnd, main_hwnd)
        _state.pane_hwnd = new_hwnd
        _state.applied = None
        return main_hwnd, new_hwnd, True


def _show_and_position_sync(logical: tuple[float, float, float, float, float, float, float],
                            force_frame: bool) -> None:
    with _win_lock:
        _state.logical = logical
        _state.visible = True
        _apply_position_locked(force_frame=force_frame)


def _hide_sync() -> bool:
    with _win_lock:
        _state.visible = False
        if _state.pane_hwnd and _user32.IsWindow(_state.pane_hwnd):
            if _user32.IsWindowVisible(_state.pane_hwnd):
                _user32.ShowWindow(_state.pane_hwnd, _SW_HIDE)
            if _state.applied:
                _state.applied = (*_state.applied[:5], False)
            return True
        return False


async def handle(msg: dict) -> dict:
    """Handle a Web pane command from the Deck Chrome app window."""
    if sys.platform != "win32":
        return {"ok": False, "supported": False}
    port = chrome_window.cdp_port()
    if not port:
        return {"ok": False, "supported": False}

    t = str(msg.get("t") or "")
    async with _get_async_lock():
        if t == "hide":
            await asyncio.to_thread(_hide_sync)
            return {"ok": True}

        url = str(msg.get("url") or "").strip()
        if url and not valid_url(url):
            raise ValueError("only http(s) URLs are allowed")

        logical = (
            float(msg.get("x") or 0),
            float(msg.get("y") or 0),
            float(msg.get("w") or 0),
            float(msg.get("h") or 0),
            float(msg.get("iw") or 0),
            float(msg.get("ih") or 0),
            float(msg.get("dpr") or 1.0),
        )

        init_url = url or "https://www.google.com/"
        main_hwnd, pane_hwnd, created = await asyncio.to_thread(_ensure_pane_sync, port, init_url)
        if not main_hwnd or not pane_hwnd:
            return {"ok": False, "supported": False}

        await asyncio.to_thread(_show_and_position_sync, logical, created)

        if not created and t == "open" and url:
            await asyncio.to_thread(_cdp_new_tab, port, url)

        return {"ok": True}
