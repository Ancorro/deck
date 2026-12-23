from __future__ import annotations

import base64
import io
import json
import os
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Protocol, TypedDict, cast

if __package__:
    from .prompts import prompt as _prompt
    from .prompts import tool_descriptions as _tool_descriptions
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from deck.prompts import prompt as _prompt
    from deck.prompts import tool_descriptions as _tool_descriptions

PROTOCOL = "2025-06-18"
MAX_SIDE = 1568
CORNER = 4
GOAL_TIMEOUT = 30 * 60


class _SubprocKw(TypedDict, total=False):
    creationflags: int


class Stopped(Exception):
    pass


class DesktopBackend(Protocol):
    def grab(self) -> Any: ...
    def size(self) -> tuple[int, int]: ...
    def mouse(self) -> tuple[int, int]: ...
    def origin(self) -> tuple[int, int]: ...
    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> Any: ...
    def move(self, x: int, y: int) -> None: ...
    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None: ...
    def type(self, text: str) -> None: ...
    def key(self, keys: list[str]) -> None: ...
    def scroll(self, x: int, y: int, lines: int) -> None: ...


class X11:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.display = str(cfg.get("display") or os.environ.get("DISPLAY", ":0"))
        self.start: list[str] | None = cfg.get("start")
        os.environ["DISPLAY"] = self.display
        self.gui: Any = None

    def ready(self) -> Any:
        sock = Path(f"/tmp/.X11-unix/X{self.display.lstrip(':').split('.')[0]}")
        if not sock.exists() and self.start:
            subprocess.run([os.path.expanduser(a) for a in self.start], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
            time.sleep(3)
        if self.gui is None:
            import pyautogui  # type: ignore[import-not-found]  # noqa: PLC0415
            pyautogui.FAILSAFE = False
            pyautogui.PAUSE = 0.05
            self.gui = pyautogui
        return self.gui

    def grab(self) -> Any:
        from PIL import ImageGrab  # type: ignore[import-not-found]  # noqa: PLC0415
        self.ready()
        return cast(Any, ImageGrab).grab(xdisplay=self.display)

    def size(self) -> tuple[int, int]:
        w, h = self.ready().size()
        return int(w), int(h)

    def origin(self) -> tuple[int, int]:
        return 0, 0

    def mouse(self) -> tuple[int, int]:
        x, y = self.ready().position()
        return int(x), int(y)

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> None:
        self.ready().click(x, y, clicks=clicks, interval=0.08, button=button)

    def move(self, x: int, y: int) -> None:
        self.ready().moveTo(x, y)

    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        g = self.ready()
        g.moveTo(x1, y1)
        g.dragTo(x2, y2, duration=0.4, button="left")

    def type(self, text: str) -> None:
        g = self.ready()
        if text.isascii():
            g.write(text, interval=0.01)
        else:
            subprocess.run(["xdotool", "type", "--delay", "10", "--", text], check=True, timeout=120)

    def key(self, keys: list[str]) -> None:
        self.ready().hotkey(*keys)

    def scroll(self, x: int, y: int, lines: int) -> None:
        g = self.ready()
        g.moveTo(x, y)
        g.scroll(lines)


class Windows:
    def __init__(self, cfg: dict[str, Any]) -> None:
        if cfg.get("monitor"):
            os.environ["CU_MONITOR"] = str(cfg["monitor"])
        from typesafe_computer_use import windows as w  # type: ignore[import-not-found]  # noqa: PLC0415
        self.w: Any = w

    def grab(self) -> Any:
        from PIL import ImageGrab  # type: ignore[import-not-found]  # noqa: PLC0415
        left, top, right, bottom = self.w.monitor_rect()
        return cast(Any, ImageGrab).grab(bbox=(left, top, right, bottom), all_screens=True)

    def size(self) -> tuple[int, int]:
        left, top, right, bottom = self.w.monitor_rect()
        return int(right - left), int(bottom - top)

    def origin(self) -> tuple[int, int]:
        left, top, _, _ = self.w.monitor_rect()
        return int(left), int(top)

    def mouse(self) -> tuple[int, int]:
        x, y = self.w.mouse_location()
        return int(x), int(y)

    def _button(self, down: int, up: int, clicks: int) -> None:
        for _ in range(clicks):
            self.w._send(self.w._mouse(down))
            self.w._send(self.w._mouse(up))

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> Any:
        if button == "left" and clicks == 1:
            return self.w.click_at((x, y))
        self.w._move((round(x), round(y)))
        flags = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}[button]
        self._button(*flags, clicks)
        return None

    def move(self, x: int, y: int) -> None:
        self.w._move((round(x), round(y)))

    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self.w._move((round(x1), round(y1)))
        self.w._send(self.w._mouse(0x0002))
        for i in range(1, 11):
            self.w._move((round(x1 + (x2 - x1) * i / 10), round(y1 + (y2 - y1) * i / 10)))
        self.w._send(self.w._mouse(0x0004))

    def type(self, text: str) -> None:
        self.w.type_text(text)

    def key(self, keys: list[str]) -> None:
        if len(keys) == 1:
            self.w.press(keys[0])
        else:
            self.w.hotkey(*keys)

    def scroll(self, x: int, y: int, lines: int) -> None:
        self.w._move((round(x), round(y)))
        self.w._send(self.w._mouse(self.w.MOUSEEVENTF_WHEEL, self.w.wheel_delta(lines)))


class Computer:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.be: DesktopBackend = Windows(cfg) if cfg.get("backend") == "windows" else X11(cfg)
        self.scale = 1.0
        self.goal_lock = threading.Lock()

    def guard(self) -> None:
        try:
            x, y = self.be.mouse()
            ox, oy = self.be.origin()
        except OSError:
            return
        if ox <= x <= ox + CORNER and oy <= y <= oy + CORNER:
            raise Stopped("stopped: the mouse is in the top-left corner (the user's stop). Ask the user before acting again.")

    def at(self, a: dict[str, Any], kx: str = "x", ky: str = "y") -> tuple[int, int]:
        x, y = float(a[kx]) * self.scale, float(a[ky]) * self.scale
        w, h = self.be.size()
        if not (0 <= x < w and 0 <= y < h):
            raise ValueError(f"({a[kx]}, {a[ky]}) is off the screen")
        return round(x), round(y)

    def shot(self, note: str = "") -> list[dict[str, str]]:
        img = self.be.grab().convert("RGB")
        w, h = img.size
        self.scale = max(1.0, max(w, h) / MAX_SIDE)
        if self.scale > 1:
            img = img.resize((round(w / self.scale), round(h / self.scale)))
        buf = io.BytesIO()
        img.save(buf, "PNG", optimize=True)
        text = f"{note}Screenshot {img.size[0]}x{img.size[1]}" + (
            f" (the screen is {w}x{h}; give coordinates in this image's pixels)" if self.scale > 1 else "")
        return [{"type": "text", "text": text},
                {"type": "image", "data": base64.b64encode(buf.getvalue()).decode(), "mimeType": "image/png"}]

    def after(self, did: str, a: dict[str, Any]) -> list[dict[str, str]]:
        if a.get("screenshot") is False:
            return [{"type": "text", "text": did}]
        time.sleep(max(0.0, min(10.0, float(a.get("settle", 0.6)))))
        return self.shot(did + ". ")

    def call(self, name: str, a: dict[str, Any]) -> list[dict[str, str]]:
        match name:
            case "run_goal":
                return self.run_goal(a)
            case "screenshot":
                return self.shot()
            case "wait":
                time.sleep(max(0.0, min(30.0, float(a.get("seconds", 1)))))
                return self.shot()
            case _:
                self.guard()
                return self._act(name, a)

    def _act(self, name: str, a: dict[str, Any]) -> list[dict[str, str]]:
        match name:
            case "click" | "double_click" | "right_click":
                x, y = self.at(a)
                button = "right" if name == "right_click" else str(a.get("button", "left"))
                self.be.click(x, y, button=button, clicks=2 if name == "double_click" else 1)
                return self.after(f"{name} at ({a['x']}, {a['y']})", a)
            case "move":
                self.be.move(*self.at(a))
                return self.after(f"moved to ({a['x']}, {a['y']})", a)
            case "drag":
                self.be.drag(*self.at(a, "x1", "y1"), *self.at(a, "x2", "y2"))
                return self.after("dragged", a)
            case "type_text":
                self.be.type(str(a["text"]))
                if a.get("enter"):
                    self.be.key(["enter"])
                return self.after(f"typed {len(a['text'])} characters", a)
            case "key":
                keys = [k.strip().lower() for k in str(a["keys"]).replace(" ", "").split("+") if k.strip()]
                for _ in range(max(1, min(50, int(a.get("repeat", 1))))):
                    self.be.key(keys)
                return self.after(f"pressed {a['keys']}", a)
            case "scroll":
                w, h = self.be.size()
                x, y = self.at(a) if "x" in a else (w // 2, h // 2)
                lines = int(a.get("amount", 5)) * (1 if a.get("direction", "down") == "up" else -1)
                self.be.scroll(x, y, lines)
                return self.after(f"scrolled {a.get('direction', 'down')}", a)
            case _:
                raise ValueError(f"no tool {name}")

    def run_goal(self, a: dict[str, Any]) -> list[dict[str, str]]:
        goal = self.cfg.get("goal")
        if not goal:
            raise ValueError('this host has no computer-use loop set up (computer.json "goal")')
        if not self.goal_lock.acquire(blocking=False):
            raise ValueError("a run_goal is already running")
        try:
            self.guard()
            raw_argv = shlex.split(goal) if isinstance(goal, str) else cast(list[str], goal)
            argv = [os.path.expanduser(x) for x in raw_argv]
            argv += [str(a["goal"]), *cast(list[str], self.cfg.get("goal_after", [])),
                     *([f"--steps={int(a['steps'])}"] if a.get("steps") else [])]
            t0 = time.time()
            kw: _SubprocKw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
            r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=GOAL_TIMEOUT, stdin=subprocess.DEVNULL, cwd=self.cfg.get("goal_cwd") or None, **kw)
            out = (r.stdout + ("\n" + r.stderr if r.stderr.strip() else "")).strip()
            tail = "\n".join(out.splitlines()[-40:])
            head = f"The loop ended (exit {r.returncode}) after {time.time() - t0:.0f} s. Its last lines:\n{tail}\n\n"
        finally:
            self.goal_lock.release()
        return self.shot(head + "The screen now: ")


POINT = {"x": {"type": "number", "description": "pixels from the screenshot's left edge"},
         "y": {"type": "number", "description": "pixels from the screenshot's top edge"}}
QUIET = {"screenshot": {"type": "boolean", "description": "return a screenshot afterwards (default true)"}}


def tool(name: str, props: dict[str, Any] | None = None, required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"name": name, "inputSchema": {"type": "object", "properties": props or {}, "required": list(required)}}


_TOOL_SPECS = [
    tool("screenshot"),
    tool("click", {**POINT, **QUIET}, ("x", "y")),
    tool("double_click", {**POINT, **QUIET}, ("x", "y")),
    tool("right_click", {**POINT, **QUIET}, ("x", "y")),
    tool("move", {**POINT, **QUIET}, ("x", "y")),
    tool("drag",
         {"x1": {"type": "number"}, "y1": {"type": "number"}, "x2": {"type": "number"}, "y2": {"type": "number"}, **QUIET},
         ("x1", "y1", "x2", "y2")),
    tool("type_text", {"text": {"type": "string"}, "enter": {"type": "boolean"}, **QUIET}, ("text",)),
    tool("key", {"keys": {"type": "string"}, "repeat": {"type": "integer"}, **QUIET}, ("keys",)),
    tool("scroll",
         {**POINT, "direction": {"type": "string", "enum": ["up", "down"]}, "amount": {"type": "integer"}, **QUIET},
         ("direction",)),
    tool("wait", {"seconds": {"type": "number"}}),
    tool("run_goal", {"goal": {"type": "string"}, "steps": {"type": "integer"}}, ("goal",)),
]


def tools_list(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    descs = _tool_descriptions("computer_mcp_tools")
    specs = _TOOL_SPECS if cfg.get("goal") else [t for t in _TOOL_SPECS if t["name"] != "run_goal"]
    return [{**t, "description": descs[t["name"]]} for t in specs]


def instructions(cfg: dict[str, Any]) -> str:
    where = cfg.get("about") or "this host's desktop"
    goal_note = " " if cfg.get("goal") else f" {_prompt('computer_run_goal_missing')} "
    return _prompt("computer_instructions").format(where=where, run_goal_note=goal_note)


def hold(path: str) -> Any:
    import fcntl  # noqa: PLC0415
    p = Path(os.path.expanduser(path))
    p.parent.mkdir(parents=True, exist_ok=True)
    f = open(p, "a+", encoding="utf-8")
    cast(Any, fcntl).flock(f, cast(Any, fcntl).LOCK_SH)
    return f


def serve(cfg: dict[str, Any]) -> None:
    held = hold(str(cfg["hold"])) if cfg.get("hold") and os.name != "nt" else None
    try:
        _serve(cfg)
    finally:
        if held is not None:
            try:
                held.close()
            except OSError:
                pass
        if cfg.get("on_exit"):
            subprocess.run([os.path.expanduser(a) for a in cast(list[str], cfg["on_exit"])], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, check=False)


def _call_tool_rpc(pc: Computer, params: dict[str, Any]) -> dict[str, Any]:
    try:
        args = cast(dict[str, Any], params.get("arguments") or {})
        return {"content": pc.call(str(params.get("name", "")), args)}
    except Stopped as e:
        return {"content": [{"type": "text", "text": str(e)}], "isError": True}
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError, RuntimeError) as e:
        return {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}


def _rpc_dispatch(pc: Computer, cfg: dict[str, Any], tools: list[dict[str, Any]],
                  method: Any, params: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    match method:
        case "initialize":
            return {"protocolVersion": params.get("protocolVersion", PROTOCOL), "capabilities": {"tools": {}},
                    "serverInfo": {"name": "deck-computer", "version": "1"}, "instructions": instructions(cfg)}, None
        case "tools/list":
            return {"tools": tools}, None
        case "tools/call":
            return _call_tool_rpc(pc, params), None
        case "ping":
            return {}, None
        case _:
            return None, {"code": -32601, "message": f"no method {method}"}


def _serve(cfg: dict[str, Any]) -> None:
    pc = Computer(cfg)
    tools = tools_list(cfg)
    out_lock = threading.Lock()

    def handle(req: dict[str, Any]) -> None:
        rid = req.get("id")
        if rid is None:
            return
        res, err = _rpc_dispatch(pc, cfg, tools, req.get("method"), cast(dict[str, Any], req.get("params") or {}))
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, **({"error": err} if err is not None else {"result": res})}
        with out_lock:
            sys.stdout.write(json.dumps(msg) + "\n")
            sys.stdout.flush()

    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        if isinstance(req, dict):
            r = cast(dict[str, Any], req)
            if r.get("method") == "tools/call" and cast(dict[str, Any], r.get("params") or {}).get("name") == "run_goal":
                threading.Thread(target=handle, args=(r,), daemon=True).start()
            else:
                handle(r)


if __name__ == "__main__":
    serve(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
