"""Embedded Chrome Web pane for the Deck Chrome app window on Windows.

Instead of a cross-site <iframe> (which breaks Google sign-in, SameSite cookies, and sites with X-Frame-Options/CSP),
this opens a second Chrome --app window in the exact same profile (%LOCALAPPDATA%\\deck\\chrome), reparents it as a
Win32 WS_CHILD of the Deck Chrome app window, clips Chrome's app titlebar/borders with SetWindowRgn, and navigates it
over Chrome DevTools Protocol (CDP). Because it is a real top-level Chrome page in the same profile, Google sign-in,
cookies, extensions, passwords, and DevTools/Playwright all work natively.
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

import aiohttp

from . import chrome_window, config

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.windll.user32
    _gdi32 = ctypes.windll.gdi32

    _GWL_STYLE = -16
    _GWL_EXSTYLE = -20
    _WS_CHILD = 0x40000000
    _WS_CLIPSIBLINGS = 0x04000000
    _WS_CLIPCHILDREN = 0x02000000
    _WS_POPUP = 0x80000000
    _WS_CAPTION = 0x00C00000
    _WS_THICKFRAME = 0x00040000
    _WS_MINIMIZEBOX = 0x00020000
    _WS_MAXIMIZEBOX = 0x00010000
    _WS_SYSMENU = 0x00080000
    _WS_BORDER = 0x00800000
    _WS_EX_APPWINDOW = 0x00040000
    _WS_EX_WINDOWEDGE = 0x00000100
    _WS_EX_CLIENTEDGE = 0x00000200
    _SW_HIDE = 0
    _SWP_NOACTIVATE = 0x0010
    _SWP_FRAMECHANGED = 0x0020
    _SWP_SHOWWINDOW = 0x0040

    class _RECT(ctypes.Structure):
        _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                    ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

    _ENUM_CB = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


@dataclass
class _PaneState:
    main_hwnd: int = 0
    chrome_pid: int = 0
    pane_hwnd: int = 0
    target_id: str = ""
    url: str = ""
    insets: tuple[int, int, int, int] | None = None  # left, top, right, bottom in physical px
    insets_dpr: float = 0.0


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


def _find_child_chrome(main_hwnd: int) -> int:
    found = 0

    @_ENUM_CB
    def cb(hwnd, _lparam):
        nonlocal found
        if _win_class(hwnd) == "Chrome_WidgetWin_1":
            found = int(hwnd)
            return False
        return True

    _user32.EnumChildWindows(main_hwnd, cb, 0)
    return found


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
            return hwnd, pid
    return 0, 0


def _attach_pane_hwnd(pane_hwnd: int, main_hwnd: int) -> None:
    style = _user32.GetWindowLongW(pane_hwnd, _GWL_STYLE)
    style = (style & ~(
        _WS_POPUP | _WS_CAPTION | _WS_THICKFRAME | _WS_MINIMIZEBOX | _WS_MAXIMIZEBOX | _WS_SYSMENU | _WS_BORDER
    )) | _WS_CHILD | _WS_CLIPSIBLINGS | _WS_CLIPCHILDREN
    _user32.SetWindowLongW(pane_hwnd, _GWL_STYLE, style)

    exstyle = _user32.GetWindowLongW(pane_hwnd, _GWL_EXSTYLE)
    exstyle &= ~(_WS_EX_APPWINDOW | _WS_EX_WINDOWEDGE | _WS_EX_CLIENTEDGE)
    _user32.SetWindowLongW(pane_hwnd, _GWL_EXSTYLE, exstyle)

    _user32.SetParent(pane_hwnd, main_hwnd)


def _position_pane(main_hwnd: int, pane_hwnd: int, x: float, y: float, w: float, h: float,
                   iw: float, ih: float, dpr: float, insets: tuple[int, int, int, int]) -> None:
    cr = _RECT()
    _user32.GetClientRect(main_hwnd, ctypes.byref(cr))
    cw, ch = int(cr.right - cr.left), int(cr.bottom - cr.top)
    dpr = dpr if dpr > 0 else 1.0
    main_left = max(0, round((cw - iw * dpr) / 2)) if iw > 0 else 0
    main_top = max(0, ch - round(ih * dpr) - main_left) if ih > 0 else 0

    px = main_left + round(x * dpr)
    py = main_top + round(y * dpr)
    pw = max(1, round(w * dpr))
    ph = max(1, round(h * dpr))

    li, ti, ri, bi = insets
    _user32.SetWindowPos(
        pane_hwnd, 0, px - li, py - ti, pw + li + ri, ph + ti + bi,
        _SWP_FRAMECHANGED | _SWP_SHOWWINDOW | _SWP_NOACTIVATE,
    )
    rgn = _gdi32.CreateRectRgn(li, ti, li + pw, ti + ph)
    _user32.SetWindowRgn(pane_hwnd, rgn, True)


def _default_insets(dpr: float) -> tuple[int, int, int, int]:
    d = dpr if dpr > 0 else 1.0
    border = round(5.5 * d)
    top = round(33 * d)
    return (border, top, border, border)


def _ensure_pane_sync(port: int, url: str) -> tuple[int, int, str, bool]:
    """Ensure main_hwnd and embedded pane_hwnd exist. Returns (main_hwnd, pane_hwnd, target_id, created)."""
    with _win_lock:
        main_hwnd, chrome_pid = _find_main_window(port)
        if not main_hwnd:
            return 0, 0, "", False

        # Reuse cached pane if still alive and parented to main_hwnd
        if _state.pane_hwnd and _user32.IsWindow(_state.pane_hwnd):
            if _user32.GetParent(_state.pane_hwnd) == main_hwnd:
                targets = _cdp_targets(port)
                if not any(t.get("id") == _state.target_id for t in targets):
                    non_deck = [t for t in targets if t.get("type") == "page" and not _is_deck_page(t)]
                    _state.target_id = non_deck[0]["id"] if non_deck else ""
                return main_hwnd, _state.pane_hwnd, _state.target_id, False

        # Adopt an already-embedded child Chrome window (e.g., after a Deck server restart)
        existing_child = _find_child_chrome(main_hwnd)
        if existing_child:
            _state.pane_hwnd = existing_child
            targets = _cdp_targets(port)
            non_deck = [t for t in targets if t.get("type") == "page" and not _is_deck_page(t)]
            _state.target_id = non_deck[0]["id"] if non_deck else ""
            return main_hwnd, _state.pane_hwnd, _state.target_id, False

        # Spawn a new Chrome --app window in the same profile and reparent it
        exe = chrome_window.chrome()
        if not exe:
            return main_hwnd, 0, "", False
        before_hwnds = {h for h, _, _ in _list_chrome_hwnds(chrome_pid)}
        before_targets = {t.get("id") for t in _cdp_targets(port) if t.get("type") == "page"}

        subprocess.Popen(
            [exe, f"--app={url}", f"--user-data-dir={chrome_window.profile()}"],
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
            return main_hwnd, 0, "", False

        _attach_pane_hwnd(new_hwnd, main_hwnd)
        _state.pane_hwnd = new_hwnd
        _state.url = url
        _state.insets = None

        target_id = ""
        for _ in range(40):
            targets = _cdp_targets(port)
            for t in targets:
                if t.get("type") == "page" and t.get("id") not in before_targets and not _is_deck_page(t):
                    target_id = t["id"]
                    break
            if target_id:
                break
            time.sleep(0.05)
        _state.target_id = target_id
        return main_hwnd, new_hwnd, target_id, True


def _hide_sync() -> bool:
    with _win_lock:
        if _state.pane_hwnd and _user32.IsWindow(_state.pane_hwnd):
            _user32.ShowWindow(_state.pane_hwnd, _SW_HIDE)
            return True
        return False


async def _cdp_call(port: int, target_id: str, method: str, params: dict | None = None) -> dict | None:
    targets = await asyncio.to_thread(_cdp_targets, port)
    ws_url = ""
    for t in targets:
        if t.get("id") == target_id and t.get("webSocketDebuggerUrl"):
            ws_url = t["webSocketDebuggerUrl"]
            break
    if not ws_url:
        return None
    try:
        timeout = aiohttp.ClientTimeout(total=5)
        async with aiohttp.ClientSession(timeout=timeout) as sess:
            async with sess.ws_connect(ws_url) as ws:
                await ws.send_json({"id": 1, "method": method, "params": params or {}})
                async for msg in ws:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        data = json.loads(msg.data)
                        if data.get("id") == 1:
                            return data.get("result")
    except Exception:
        return None
    return None


async def _measure_insets(port: int, target_id: str, dpr: float) -> tuple[int, int, int, int]:
    res = await _cdp_call(port, target_id, "Runtime.evaluate", {
        "expression": "JSON.stringify({ow: outerWidth, oh: outerHeight, iw: innerWidth, ih: innerHeight, dpr: devicePixelRatio})",
        "returnByValue": True,
    })
    try:
        v = json.loads(res["result"]["value"])
        d = float(v.get("dpr") or dpr or 1.0)
        dx = max(0.0, float(v["ow"]) - float(v["iw"]))
        dy = max(0.0, float(v["oh"]) - float(v["ih"]))
        if dy > 10:
            side = round((dx * d) / 2)
            # Bottom border matches side border; the rest of dy is the top app titlebar
            bottom = side
            top = max(0, round(dy * d) - bottom)
            return (side, top, side, bottom)
    except Exception:
        pass
    return _default_insets(dpr)


async def handle(msg: dict) -> dict:
    """Handle a Web pane host command from the Deck Chrome app window."""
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

        x = float(msg.get("x") or 0)
        y = float(msg.get("y") or 0)
        w = float(msg.get("w") or 0)
        h = float(msg.get("h") or 0)
        iw = float(msg.get("iw") or 0)
        ih = float(msg.get("ih") or 0)
        dpr = float(msg.get("dpr") or 1.0)
        reload_flag = bool(msg.get("reload"))

        init_url = url or _state.url or "https://www.google.com/"
        main_hwnd, pane_hwnd, target_id, created = await asyncio.to_thread(_ensure_pane_sync, port, init_url)
        if not main_hwnd or not pane_hwnd:
            return {"ok": False, "supported": False}

        insets = _state.insets if (_state.insets and abs(_state.insets_dpr - dpr) < 0.01) else _default_insets(dpr)
        await asyncio.to_thread(_position_pane, main_hwnd, pane_hwnd, x, y, w, h, iw, ih, dpr, insets)

        if target_id and (created or not _state.insets or abs(_state.insets_dpr - dpr) >= 0.01):
            measured = await _measure_insets(port, target_id, dpr)
            _state.insets = measured
            _state.insets_dpr = dpr
            if measured != insets:
                await asyncio.to_thread(_position_pane, main_hwnd, pane_hwnd, x, y, w, h, iw, ih, dpr, measured)

        if not created and target_id and t == "web" and url and (reload_flag or url != _state.url):
            await _cdp_call(port, target_id, "Page.navigate", {"url": url})
            _state.url = url

        return {"ok": True}
