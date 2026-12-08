"""agy's adapter (Google's Antigravity CLI): Agent Client Protocol (ACP, JSON-RPC over stdio)."""
import contextlib
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

from . import util
from .adapter import JsonRpcAdapter, btw_prompt
from .util import WINDOWS

EFFORT_RE = re.compile(r"-(low|medium|high|xhigh|max)$")
INFO_COMMANDS = {
    "/help", "/usage", "/quota", "/skills", "/agents", "/credits", "/config", "/settings",
    "/permissions", "/hooks", "/plugin", "/plugins", "/changelog",
}
RESET_WORDS = {"reset", "default", "clear", "none"}
_GENERIC_MODEL_TOKENS = {"gemini", "claude", "gpt", "pro", "orchestrator", "low", "medium", "high", "xhigh", "max", "minimal"}
USAGE_TTL = 60.0


def _model_tokens(mid: str) -> list[str]:
    return [t for t in (mid or "").lower().split("-")
            if t and t not in _GENERIC_MODEL_TOKENS and not re.fullmatch(r"\d+(?:\.\d+)*", t)]


def _match_usage_groups(model: str, groups: list[dict]) -> list[dict]:
    """Match an agy model id (including orchestrator-* and 3P models) to its /usage quota group."""
    if not groups:
        return []
    m = (model or "").lower()
    spec = set(_model_tokens(model or ""))
    prefix = m.split("-", 1)[0] if m else ""

    def tokens_of(g: dict) -> set[str]:
        hay = f"{g.get('name') or ''} {g.get('description') or ''}".lower()
        return set(re.findall(r"[a-z0-9]+", hay))

    if spec:
        spec_hits = [g for g in groups if spec & tokens_of(g)]
        if spec_hits:
            return spec_hits
    if prefix:
        pref_hits = [g for g in groups if prefix in tokens_of(g)]
        if pref_hits:
            return pref_hits
    return list(groups)


def _format_usage_chips(model: str, groups: list[dict]) -> list[str]:
    selected = _match_usage_groups(model, groups)
    chips = []
    multi = len(selected) > 1
    for g in selected:
        gname = str(g.get("name") or "").strip()
        tag = f"{gname.split()[0].lower()} " if multi and gname else ""
        for k in sorted(g.get("buckets") or [], key=lambda k: k.get("window") != "5h"):
            rem = k.get("remaining_fraction")
            if rem is None:
                continue
            try:
                frac = max(0.0, min(1.0, float(rem)))
            except (TypeError, ValueError):
                continue
            win = {"5h": "5h", "weekly": "wk"}.get(k.get("window"), k.get("window") or "")
            pct = round(100 * (1.0 - frac))
            chips.append(f"{tag}{win} {pct}% used")
    return chips


def _load_computer_mcp(path: str) -> list[dict]:
    """Read Deck's computer-mcp.json into an ACP mcpServers list."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for name, cfg in (raw.get("mcpServers") or {}).items():
        if not isinstance(cfg, dict) or not cfg.get("command"):
            continue
        env_raw = cfg.get("env") or {}
        env = [{"name": str(k), "value": str(v)} for k, v in env_raw.items()] if isinstance(env_raw, dict) else []
        out.append({
            "name": str(name),
            "command": str(cfg["command"]),
            "args": [str(a) for a in cfg.get("args") or []],
            "env": env,
        })
    return out


def _unwrap_mcp_tool(name: str, args: dict) -> tuple[str, dict]:
    """Unwrap agy's lazy MCP wrapper (`call_mcp_tool`) to the inner server.tool name and arguments."""
    if name != "call_mcp_tool" or not isinstance(args, dict):
        return name, args
    server = str(args.get("ServerName") or args.get("serverName") or args.get("server_name") or "").strip()
    tool = str(args.get("ToolName") or args.get("toolName") or args.get("tool_name") or "").strip()
    if not tool:
        return name, args
    inner = args.get("Arguments")
    if inner is None:
        inner = args.get("arguments")
    if inner is None:
        inner = {}
    elif isinstance(inner, str):
        try:
            parsed = json.loads(inner)
            inner = parsed if isinstance(parsed, dict) else {"value": inner}
        except ValueError:
            inner = {"value": inner}
    elif not isinstance(inner, dict):
        inner = {"value": inner}
    return (f"{server}.{tool}" if server else tool), inner


def _clean_tool_out(out: str) -> str:
    """Drop agy's per-step timestamp header and exit-0 boilerplate so tool output reads cleanly."""
    out = re.sub(r"^(?:Created At:[^\n]*\n)?(?:Completed At:[^\n]*\n)?", "", out)
    return re.sub(r"^Command exited with code 0\.(?:\n+(?:Command output:\n)?)?", "", out).strip("\n")


def _tool_output(u: dict) -> str:
    """Extract readable output from an ACP tool_call / tool_call_update payload."""
    parts = []
    for item in u.get("content") or []:
        if not isinstance(item, dict):
            continue
        t = item.get("type")
        if t == "content" and isinstance(item.get("content"), dict) and item["content"].get("type") == "text":
            parts.append(str(item["content"].get("text") or ""))
        elif t == "text" and item.get("text"):
            parts.append(str(item["text"]))
    raw = u.get("rawOutput")
    if not parts and raw is not None and raw != {} and raw != "":
        if isinstance(raw, str):
            parts.append(raw)
        elif isinstance(raw, dict):
            text = raw.get("output") or raw.get("stdout") or raw.get("content") or raw.get("error") or raw.get("message")
            parts.append(text if isinstance(text, str) else json.dumps(raw, ensure_ascii=False))
        else:
            parts.append(json.dumps(raw, ensure_ascii=False))
    text = "\n".join(p for p in parts if p).replace("\r\n", "\n")
    return _clean_tool_out(text).strip("\n")


def _parse_elicitation(schema: dict) -> list[dict]:
    """Turn an ACP elicitation/create JSON Schema into Deck question specs plus key/value maps."""
    props = (schema or {}).get("properties") or {}
    out = []
    for key, prop in props.items():
        if key.endswith("_other") or not isinstance(prop, dict):
            continue
        title = str(prop.get("title") or prop.get("description") or key)
        other_key = f"{key}_other" if f"{key}_other" in props else ""
        if prop.get("type") == "array" and isinstance(prop.get("items"), dict):
            choices = prop["items"].get("anyOf") or prop["items"].get("oneOf") or []
            opts = [str(c.get("title") or c.get("const")) for c in choices if isinstance(c, dict)]
            cmap = {str(c.get("title") or c.get("const")): c.get("const", c.get("title")) for c in choices if isinstance(c, dict)}
            out.append({"key": key, "other_key": other_key, "question": title, "options": opts,
                        "multi": True, "other": bool(other_key), "map": cmap})
        else:
            choices = prop.get("oneOf") or prop.get("anyOf") or []
            opts = [str(c.get("title") or c.get("const")) for c in choices if isinstance(c, dict)]
            cmap = {str(c.get("title") or c.get("const")): c.get("const", c.get("title")) for c in choices if isinstance(c, dict)}
            out.append({"key": key, "other_key": other_key, "question": title, "options": opts,
                        "multi": False, "other": bool(other_key) or not opts, "map": cmap})
    return out


class Agy(JsonRpcAdapter):
    """agy (Google Antigravity CLI) over ACP (`agy acp --stdio`, JSON-RPC over stdio): streaming text and thinking,
    native tool calls, native permission prompts, native ask_question elicitations, live model/effort/mode switching,
    native /compact and Stop (`session/cancel`), context window usage, and full session history replay (`session/load`)."""
    YOLO = "--dangerously-skip-permissions"
    MODEL_IN_PROTOCOL = True
    NATIVE_QUEUE = True

    @property
    def APP_DATA(self) -> Path:
        return Path.home() / ".gemini" / "antigravity-cli"

    @property
    def SUMMARIES(self) -> Path:  # not at import: on Windows home is known only after util.windows_env()
        return self.APP_DATA / "conversation_summaries.db"

    def __init__(self, *a):
        super().__init__(*a)
        self.conv = self.b.prev_resume if self.resume else ""
        self.model = self.b.prefs.get("model") or self.default_model or ""
        self.effort = self.b.prefs.get("effort") or ""
        self.mode = self.b.prefs.get("mode") or ""
        orch = self.b.prefs.get("orchestrator") if isinstance(self.b.prefs.get("orchestrator"), dict) else None
        if orch is None:
            orch = self._read_base_orchestrator()
        self.orch_planner = str((orch or {}).get("planner") or "")
        self.orch_executor = str((orch or {}).get("executor") or "")
        if "yolo" in self.b.prefs:
            self.yolo = bool(self.b.prefs["yolo"])
        self.allow_all = False
        self.default_effort = ""
        if "--effort" in self.args:
            index = self.args.index("--effort")
            if index + 1 < len(self.args):
                self.default_effort = self.args[index + 1]
                del self.args[index:index + 2]
        if not self.effort and self.default_effort:
            self.effort = self.default_effort
        self.instructions = ""
        if "--deck-context" in self.args:
            i = self.args.index("--deck-context")
            if i + 1 < len(self.args):
                try:
                    self.instructions = Path(self.args[i + 1]).read_text(encoding="utf-8")
                except OSError:
                    self.instructions = ""
                del self.args[i:i + 2]
        self.computer_mcp: list[dict] = []
        if "--computer-mcp" in self.args:
            i = self.args.index("--computer-mcp")
            if i + 1 < len(self.args):
                self.computer_mcp = _load_computer_mcp(self.args[i + 1])
                del self.args[i:i + 2]
        self.ready = False
        self.replaying = False
        self.queue: list[str] = []
        self._btw_sessions: dict[str, dict] = {}
        self._btw_conv_ids: set[str] = set()
        self.asks: dict[str, tuple] = {}
        self.qlock = threading.RLock()
        self.active_turns = 0
        self.seq = 0
        self.tool_seq = 0
        self.steps_turn = 0
        self.cur_kind, self.cur_key, self.cur_buf = "", "", ""
        self.user_buf = ""
        self.tools: dict[str, dict] = {}
        self.config_options: dict[str, dict] = {}
        self.available_models: list[tuple[str, str]] = []
        self.model_variants: list[tuple[str, str]] = []
        self.current_mode = ""
        self.ctx_used: int | None = None
        self.ctx_size: int | None = None
        self.limits: list[str] = []
        self.limits_at = 0.0
        self._usage_groups: list[dict] = []
        self._usage_ts = 0.0
        self._usage_mtime = 0.0
        self._usage_fetching = False
        self._usage_cache_path = self.b.out_path.parent / ".agy-usage.json"
        self.restarting = False
        self.spawn()

    def _read_base_settings(self) -> dict:
        try:
            data = json.loads((self.APP_DATA / "settings.json").read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _read_base_orchestrator(self) -> dict:
        orch = self._read_base_settings().get("orchestrator")
        return orch if isinstance(orch, dict) else {}

    def _cli_dir_args(self) -> list[str]:
        """When this session overrides Orchestrator planner/executor, write a per-session CLI settings overlay."""
        if not self.orch_planner and not self.orch_executor:
            return []
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", self.b.session).strip("-") or "session"
        cli_dir = f"deck-{safe}"
        target = self.APP_DATA / cli_dir / "settings.json"
        merged = self._read_base_settings()
        orch = {}
        if self.orch_planner:
            orch["planner"] = self.orch_planner
        if self.orch_executor:
            orch["executor"] = self.orch_executor
        merged["orchestrator"] = orch
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".tmp")
            tmp.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            tmp.replace(target)
        except OSError:
            return []
        return ["--cli_dir_name", cli_dir]

    def spawn(self) -> None:
        self.start([*util.resolve("agy"), "acp", "--stdio",
                    *([self.YOLO] if self.yolo else []), *self._cli_dir_args(), *self.args])

    def request(self, method: str, params: dict, then=None) -> int:
        return self.rpc({"jsonrpc": "2.0", "method": method, "params": params}, then)

    def _meta(self) -> dict:
        ag: dict = {}
        if self.instructions:
            ag["systemPrompt"] = {"append": self.instructions}
        eager = [s["name"] for s in self.computer_mcp if isinstance(s, dict) and s.get("name")]
        if eager:
            ag["eagerMcpServers"] = eager
        return {"_meta": {"antigravity": ag}} if ag else {}

    def _apply_config_options(self, opts: list[dict] | None) -> None:
        if opts is None:
            return
        seen: set[str] = set()
        for opt in opts:
            if not isinstance(opt, dict) or not opt.get("id"):
                continue
            oid = str(opt["id"])
            seen.add(oid)
            self.config_options[oid] = opt
            val = opt.get("currentValue")
            if oid == "model" and val:
                self.model = str(val)
                if opt.get("options"):
                    self.available_models = [
                        (str(o.get("name") or o.get("value")), str(o.get("value")))
                        for o in opt["options"] if isinstance(o, dict) and o.get("value")
                    ]
            elif oid == "thought_level" and val:
                self.effort = str(val)
            elif oid == "mode" and val:
                self.current_mode = str(val)
        if seen:
            for old_id in list(self.config_options):
                if old_id not in seen:
                    self.config_options.pop(old_id, None)
                    if old_id == "thought_level":
                        self.effort = ""

    def _flush_user(self) -> None:
        if self.user_buf:
            text, self.user_buf = self.user_buf, ""
            if text.strip():
                self.steps_turn += 1
                self.b.user(text)

    def _flush_cur(self) -> None:
        if self.cur_kind and self.cur_buf:
            kind, key, text = self.cur_kind, self.cur_key, self.cur_buf
            self.cur_kind, self.cur_key, self.cur_buf = "", "", ""
            if text.strip():
                self.b.msg(key, [{"kind": kind, "text": text.strip()}])
        else:
            self.cur_kind, self.cur_key, self.cur_buf = "", "", ""

    def _sync_session_prefs(self, done=None) -> None:
        """Apply saved or default model, effort, and mode right after session/new or session/load; call done() once settled."""
        calls: list[tuple[str, dict, object]] = []
        if self.conv:
            cur_model = (self.config_options.get("model") or {}).get("currentValue") or ""
            if self.model and self.model != cur_model:
                def on_model(res, err):
                    if not err and isinstance(res, dict):
                        self._apply_config_options(res.get("configOptions"))
                        self.bar()
                calls.append(("session/set_config_option",
                              {"sessionId": self.conv, "configId": "model", "value": self.model}, on_model))
            cur_effort = (self.config_options.get("thought_level") or {}).get("currentValue") or ""
            want_effort = self.effort
            if not want_effort and (m := EFFORT_RE.search(self.model)):
                want_effort = m[1]
            if want_effort and want_effort != cur_effort:
                avail = {str(o.get("value")) for o in (self.config_options.get("thought_level") or {}).get("options") or []
                         if isinstance(o, dict)}
                if not avail or want_effort in avail:
                    def on_effort(res, err):
                        if not err and isinstance(res, dict):
                            self._apply_config_options(res.get("configOptions"))
                            self.bar()
                    calls.append(("session/set_config_option",
                                  {"sessionId": self.conv, "configId": "thought_level", "value": want_effort}, on_effort))
            want_mode = "default" if self.yolo else (self.mode if self.mode in ("accept-edits", "auto", "plan") else "default")
            if want_mode and want_mode != self.current_mode:
                def on_mode(_res, err):
                    if not err:
                        self.current_mode = want_mode
                        self.bar()
                calls.append(("session/set_mode", {"sessionId": self.conv, "modeId": want_mode}, on_mode))
        if not calls:
            if done:
                done()
            return
        left = [len(calls)]
        lock = threading.Lock()
        for method, params, fn in calls:
            def wrapped(res, err, fn=fn):
                try:
                    fn(res, err)
                finally:
                    with lock:
                        left[0] -= 1
                        fin = left[0] == 0
                    if fin and done:
                        done()
            self.request(method, params, wrapped)

    def session_ready(self, res: dict | None, err: dict | None) -> None:
        self.replaying = False
        self._flush_user()
        self._flush_cur()
        if err or not isinstance(res, dict):
            if self.resume and self.conv:
                # Stale or missing conversation ID: fall back to a fresh session.
                self.conv = ""
                self.resume = False
                self.request("session/new",
                             {"cwd": self.cwd, "mcpServers": self.computer_mcp, **self._meta()}, self.session_ready)
                return
            msg = (err or {}).get("message") if isinstance(err, dict) else "Failed to start agy ACP session"
            self.b.note(str(msg), err=True)
            self.b.state("your_turn")
            return
        sid = res.get("sessionId") or self.conv
        if sid:
            self.conv = str(sid)
            self.b.save(resume=self.conv)
        models = (res.get("models") or {}).get("availableModels") or []
        if models:
            parsed = [
                (str(m.get("name") or m.get("modelId")), str(m.get("modelId")))
                for m in models if isinstance(m, dict) and m.get("modelId")
            ]
            self.available_models = parsed
            self.model_variants = [(name, mid) for name, mid in parsed if "orchestrator" not in mid.lower()]
        modes = res.get("modes") or {}
        if modes.get("currentModeId"):
            self.current_mode = str(modes["currentModeId"])
        # Preserve caller-requested model/effort before reading server defaults, then sync if needed.
        want_model, want_effort = self.model, self.effort
        self._apply_config_options(res.get("configOptions"))
        if want_model:
            self.model = want_model
        if want_effort:
            self.effort = want_effort

        def finish_ready():
            self.bar()
            self.usage()
            first_msg = ""
            extra_msgs: list[str] = []
            with self.qlock:
                self.ready = True
                if self.queue:
                    first_msg = self.queue[0]
                    extra_msgs = self.queue[1:]
                    self.queue = []
            if first_msg:
                self.command({"t": "say", "text": first_msg})
            for extra in extra_msgs:
                self.command({"t": "say", "text": extra})
            with self.qlock:
                idle = self.active_turns == 0 and not self.asks
            if idle and not self.quiz:
                self.b.state("your_turn")

        self._sync_session_prefs(finish_ready)

    def started(self, res: dict | None, err: dict | None) -> None:
        if err:
            self.b.note(str(err.get("message") or "agy ACP initialize failed"), err=True)
            self.b.state("your_turn")
            return
        if self.resume and not self.conv:
            convs = self.conversations()
            self.conv = convs[0][1] if convs else ""
        if self.resume and self.conv:
            self.replaying = True
            self.request("session/load",
                         {"sessionId": self.conv, "cwd": self.cwd, "mcpServers": self.computer_mcp, **self._meta()},
                         self.session_ready)
        else:
            self.request("session/new",
                         {"cwd": self.cwd, "mcpServers": self.computer_mcp, **self._meta()}, self.session_ready)

    def handle(self, c: dict) -> None:
        text = str(c.get("text") or "").strip()
        command = text.split(maxsplit=1)[0] if text else ""
        if c.get("t") == "say" and command in INFO_COMMANDS:
            self.b.user(text)
            try:
                out = subprocess.run([*util.resolve("agy"), "-p", text, "--output-format", "json",
                                      *(["--model", self.model] if self.model else [])], capture_output=True,
                                     text=True, encoding="utf-8", errors="replace", timeout=30,
                                     cwd=self.cwd, **util.SUBPROCESS_KW)
                result = json.loads(out.stdout)
                if result.get("status") == "ERROR":
                    raise ValueError(result.get("error") or "agy command failed")
                response = result.get("response") or json.dumps((result.get("command") or {}).get("data") or {},
                                                               ensure_ascii=False, indent=2)
                self.b.msg(f"command-{time.monotonic_ns()}", [{"kind": "text", "text": response.strip()}])
            except (OSError, subprocess.SubprocessError, ValueError) as e:
                self.b.note(f"agy {command}: {e}", err=True)
            return
        super().handle(c)

    def _send_prompt(self, text: str, *, show_user: bool = True) -> None:
        if show_user:
            self.steps_turn += 1
            self.b.steps([])
            self.b.user(text)
        with self.qlock:
            self.active_turns += 1
        self.working(True)

        def on_turn(res, err):
            self._flush_cur()
            with self.qlock:
                self.active_turns = max(0, self.active_turns - 1)
                active = self.active_turns
                has_asks = bool(self.asks)
            if err:
                msg = err.get("message") if isinstance(err, dict) else str(err)
                self.b.note(str(msg or "agy turn failed"), err=True)
                self._drop_hold_queue()
                with self.b.lock:
                    waiting, self.b.waiting = list(self.b.waiting), []
                for qid, _ in waiting:
                    self.b.emit({"t": "unqueued", "id": qid})
            elif isinstance(res, dict):
                stop = res.get("stopReason")
                if stop == "cancelled":
                    self.b.note("Stopped")
                elif stop and stop not in ("end_turn", "max_tokens", "refusal"):
                    self.b.note(f"agy stopped: {stop}")
            if active == 0 and not self.quiz and not has_asks:
                self.working(False)
            self.usage()

        self.request("session/prompt", {"sessionId": self.conv, "prompt": [{"type": "text", "text": text}]}, on_turn)

    def command(self, c: dict) -> None:
        t = c.get("t")
        if t == "say" and str(c.get("text", "")).strip():
            text = str(c["text"])
            with self.qlock:
                if not self.ready or not self.conv:
                    self.queue.append(text)
                    return
            self._send_prompt(text)
        elif t == "abort" and self.busy and self.conv:
            if self.quiz:
                then = self.quiz.get("then")
                key = self.quiz["key"]
                self.quiz_drop(key, "Cancelled")
                if callable(then):
                    try:
                        then(None)
                    except Exception:
                        pass
            with self.qlock:
                cancelled_asks = list(self.asks.items())
                self.asks.clear()
            for aid, (req_id, _) in cancelled_asks:
                self.send({"jsonrpc": "2.0", "id": req_id, "result": {"outcome": {"outcome": "cancelled"}}})
                self.b.answered(aid, "Cancelled")
            self.send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": self.conv}})
        elif t == "answer":
            aid = c.get("id")
            with self.qlock:
                entry = self.asks.pop(aid, None) if aid is not None else None
            if entry is not None:
                req_id, opt_map = entry
                val = c.get("value")
                if val == "Allow all for session":
                    self.allow_all = True
                    opt_id = opt_map.get("Allow all for session")
                else:
                    opt_id = opt_map.get(val)
                outcome = {"outcome": "selected", "optionId": opt_id} if opt_id is not None else {"outcome": "cancelled"}
                self.send({"jsonrpc": "2.0", "id": req_id, "result": {"outcome": outcome}})
                self.b.answered(aid, value=val)
            with self.qlock:
                active = self.active_turns
                has_asks = bool(self.asks)
            if not has_asks and not self.quiz:
                self.b.state("working" if active > 0 else "your_turn")

    def conversations(self) -> list[tuple[str, str]]:
        """This folder's conversations from agy's own summary index, newest first."""
        import sqlite3
        try:
            with contextlib.closing(sqlite3.connect(f"file:{self.SUMMARIES.as_posix()}?mode=ro", uri=True)) as db:
                rows = db.execute("select conversation_id, title, preview, last_modified_time, workspace_uris from "
                                  "conversation_summaries where parent_conversation_id = '' order by last_modified_time desc "
                                  "limit 200").fetchall()
        except Exception:
            return []
        here = os.path.normcase(os.path.normpath(self.cwd))
        out = []
        for cid, title, preview, when, uris in rows:
            try:
                paths = [urllib.parse.unquote(urllib.parse.urlparse(u).path).lstrip("/" if WINDOWS else "")
                         for u in json.loads(uris or "[]")]
            except ValueError:
                paths = []
            if (cid != self.conv and cid not in self._btw_conv_ids
                    and any(os.path.normcase(os.path.normpath(p)) == here for p in paths)):
                try:
                    when = re.sub(r"(\.\d{6})\d+", lambda m: m[1], str(when))
                    when = datetime.fromisoformat(when).astimezone().strftime("%b %d %H:%M")
                except (ValueError, OSError, OverflowError):
                    when = str(when)[:16]
                out.append((f"{when}  {title or preview or cid}", cid))
        return out

    def slash_resume(self, arg: str) -> None:
        if not self.ready:
            super().slash_resume(arg)
            return

        def then(res, err):
            convs = []
            if not err and isinstance(res, dict):
                here = os.path.normcase(os.path.normpath(self.cwd))
                for s in res.get("sessions") or []:
                    cid = s.get("sessionId")
                    if not cid or cid == self.conv or cid in self._btw_conv_ids:
                        continue
                    scwd = s.get("cwd") or ""
                    if scwd and os.path.normcase(os.path.normpath(scwd)) != here:
                        continue
                    title = s.get("title") or cid
                    convs.append((str(title), str(cid)))
            if not convs:
                convs = self.conversations()
            if arg:
                convs = [c for c in convs if arg.lower() in c[0].lower() or arg == c[1]]
            self.pick("Resume which conversation?", convs[:12], self.switch)

        self.request("session/list", {"cwd": self.cwd}, then)

    MODE_ALIASES = {"default": "ask", "bypass": "yolo", "bypasspermissions": "yolo"}

    def slash_mode(self, arg: str) -> None:
        modes = [("Ask before tools", "ask"), ("Accept edits", "accept-edits"),
                 ("Auto (safe commands)", "auto"), ("Plan", "plan"), ("Skip permissions (YOLO)", "yolo")]
        norm = self.MODE_ALIASES.get(arg.strip().lower(), arg.strip().lower()) if arg else ""
        if norm not in {value for _, value in modes}:
            return self.pick("Agent mode", modes, self.slash_mode)
        arg = norm
        was_yolo = self.yolo
        self.mode = "" if arg == "ask" else arg
        self.yolo = arg == "yolo"
        self.allow_all = False
        self.b.pref(mode=self.mode, yolo=self.yolo)
        # Switching out of --dangerously-skip-permissions requires restarting agy acp without the flag.
        if was_yolo and not self.yolo:
            self.bar()
            self.b.note(f"Mode: {arg}")
            self.restart()
            return
        mode_id = "default" if arg in ("ask", "yolo") else arg
        self.current_mode = mode_id
        if self.ready and self.conv:
            def on_mode(_res, err):
                if err:
                    self.b.note(f"Couldn't switch mode: {err.get('message') or err}", err=True)
                self.bar()
            self.request("session/set_mode", {"sessionId": self.conv, "modeId": mode_id}, on_mode)
        self.bar()
        self.b.note(f"Mode: {arg}")

    def slash_compact(self, arg: str) -> None:
        if self.busy:
            self.b.note("Stop the current turn before compacting")
            return
        if not self.ready or not self.conv:
            self.b.note("Nothing to compact yet")
            return
        self.b.note("Compacting the conversation…")
        self._send_prompt(f"/compact {arg}".strip(), show_user=False)

    def is_orchestrator(self) -> bool:
        return "orchestrator" in (self.model or "").lower()

    def _orchestrator_preset_for(self, planner: str) -> str:
        orchs = [m for _, m in self.available_models if "orchestrator" in m.lower()]
        toks = _model_tokens(planner)
        if toks:
            hit = next((m for m in orchs if any(t in m.lower() for t in toks)), "")
            if hit:
                return hit
        if self.is_orchestrator():
            return self.model
        return orchs[0] if orchs else self.model

    def _concrete_models(self) -> list[tuple[str, str]]:
        if self.model_variants:
            return list(self.model_variants)
        non_orch = [(n, m) for n, m in self.available_models if "orchestrator" not in m.lower()]
        if non_orch and any(EFFORT_RE.search(m) for _, m in non_orch):
            return non_orch
        try:
            out = subprocess.run([*util.resolve("agy"), "models"], capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=60, **util.SUBPROCESS_KW).stdout
            parsed = [(name.strip() or mid.strip(), mid.strip()) for mid, _, name in
                      (line.partition("\t") for line in out.splitlines())
                      if mid.strip() and "orchestrator" not in mid.lower()]
            if parsed:
                self.model_variants = parsed
                return list(parsed)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return non_orch

    def _role_label(self, mid: str) -> str:
        name = next((n for n, m in self.model_variants if m == mid), mid)
        return re.sub(r"^(?:Gemini\s+4|Claude)\s+", "", name).strip() or mid

    def _pick_role(self, role: str, arg: str) -> None:
        cur = self.orch_planner if role == "planner" else self.orch_executor
        arg_low = arg.strip().lower()
        if arg_low in RESET_WORDS:
            self.set_orchestrator_role(role, "")
            return
        models = self._concrete_models()
        # Bare effort level (e.g. "/planner xhigh" or "/executor low") applies to the current role family.
        if arg_low in ("low", "medium", "high", "xhigh", "max"):
            fam = EFFORT_RE.sub("", cur) if cur else ""
            if not fam:
                fams = list(dict.fromkeys(EFFORT_RE.sub("", m) for _, m in models if EFFORT_RE.search(m)))
                if role == "planner":
                    mtoks = set(_model_tokens(self.model))
                    fam = next((f for f in fams if mtoks & set(_model_tokens(f))), fams[0] if fams else "")
                else:
                    ptoks = set(_model_tokens(self.orch_planner or self.model))
                    with_lvl = [f for f in fams if any(m == f"{f}-{arg_low}" for _, m in models)]
                    fam = next((f for f in with_lvl if not (ptoks & set(_model_tokens(f)))),
                               with_lvl[0] if with_lvl else (fams[0] if fams else ""))
            if fam:
                candidate = f"{fam}-{arg_low}"
                if any(m == candidate for _, m in models) or not models:
                    self.set_orchestrator_role(role, candidate)
                    return
        ranked = sorted(models, key=lambda x: x[1] != cur)
        hits = [m for m in ranked if arg_low in f"{m[0]} {m[1]}".lower()] if arg_low else ranked
        exact = [m for m in hits if arg_low in (m[0].lower(), m[1].lower())] if arg_low else []
        if arg_low and len(exact or hits) == 1:
            self.set_orchestrator_role(role, (exact or hits)[0][1])
            return
        if arg_low and not hits:
            self.set_orchestrator_role(role, arg.strip())
            return
        opts: list[tuple[str, object]] = []
        if cur and not arg_low:
            opts.append(("Reset to preset default", ""))
        for name, mid in (hits or ranked):
            opts.append((f"✓ {name}" if mid == cur else name, mid))
        cur_name = next((n for n, m in models if m == cur), cur) if cur else "preset default"
        self.pick(f"Orchestrator {role} ({cur_name})", opts, lambda val: self.set_orchestrator_role(role, str(val)))

    def slash_planner(self, arg: str) -> None:
        self._pick_role("planner", arg)

    def slash_executor(self, arg: str) -> None:
        self._pick_role("executor", arg)

    def slash_orchestrator(self, arg: str) -> None:
        text = arg.strip()
        if text.lower() in RESET_WORDS:
            self.set_orchestrator_split("", "")
            return
        kv = dict(re.findall(r"\b(planner|executor)\s*=\s*(\S+)", text, re.I))
        if kv:
            p = "" if kv.get("planner", "").lower() in RESET_WORDS else kv.get("planner", self.orch_planner)
            e = "" if kv.get("executor", "").lower() in RESET_WORDS else kv.get("executor", self.orch_executor)
            self.set_orchestrator_split(p, e)
            return
        p_label = self._role_label(self.orch_planner) if self.orch_planner else "preset default"
        e_label = self._role_label(self.orch_executor) if self.orch_executor else "preset default"
        opts: list[tuple[str, object]] = [
            (f"Planner: {p_label}", "planner"),
            (f"Executor: {e_label}", "executor"),
        ]
        if self.orch_planner or self.orch_executor:
            opts.append(("Reset both to preset defaults", "reset"))
        def choose(which):
            if which == "reset":
                self.set_orchestrator_split("", "")
            elif which == "planner":
                self.slash_planner("")
            elif which == "executor":
                self.slash_executor("")
        self.pick("Orchestrator split", opts, choose)

    slash_orch = slash_orchestrator

    def set_orchestrator_role(self, role: str, value: str) -> None:
        planner = value if role == "planner" else self.orch_planner
        executor = value if role == "executor" else self.orch_executor
        self.set_orchestrator_split(planner, executor)

    def set_orchestrator_split(self, planner: str, executor: str) -> None:
        self.orch_planner = planner.strip()
        self.orch_executor = executor.strip()
        saved = {k: v for k, v in (("planner", self.orch_planner), ("executor", self.orch_executor)) if v}
        prefs_upd: dict = {"orchestrator": saved}
        if self.orch_planner or self.orch_executor:
            target_model = self._orchestrator_preset_for(self.orch_planner)
            if not self.is_orchestrator() or (self.orch_planner and target_model != self.model):
                self.model = target_model
                prefs_upd["model"] = self.model
        self.b.pref(**prefs_upd)
        self.bar()
        if not saved:
            self.b.note("Orchestrator split reset to preset defaults")
        else:
            p_txt = self._role_label(self.orch_planner) if self.orch_planner else "preset default"
            e_txt = self._role_label(self.orch_executor) if self.orch_executor else "preset default"
            self.b.note(f"Orchestrator split: planner {p_txt}, executor {e_txt}")
        if self.ready:
            self.restart()

    def slash_effort(self, arg: str) -> None:
        opt = self.config_options.get("thought_level") or {}
        levels = [str(o.get("value")) for o in opt.get("options") or [] if isinstance(o, dict) and o.get("value")]
        if not levels:
            msg = ("Orchestrator sets effort per role — use Planner or Executor"
                   if self.is_orchestrator() else "This model has fixed reasoning effort")
            if self.menu is not None:
                self.b.emit({"t": "menu", "rid": self.menu, "options": [], "message": msg})
                self.menu = None
            else:
                self.b.note(msg)
            return
        if arg in levels:
            self.set_effort(arg)
        else:
            if arg:
                self.b.note(f"Effort must be one of: {', '.join(levels)}", err=True)
            labels = [(str(o.get("name") or o.get("value")), str(o.get("value")))
                      for o in opt.get("options") or [] if isinstance(o, dict) and o.get("value")]
            self.pick("Reasoning effort", labels, self.set_effort)

    def set_effort(self, effort: str) -> None:
        self.effort = effort
        self.b.pref(effort=effort)
        if self.ready and self.conv:
            def on_effort(res, err):
                if err:
                    self.b.note(f"Couldn't set effort: {err.get('message') or err}", err=True)
                elif isinstance(res, dict):
                    self._apply_config_options(res.get("configOptions"))
                self.bar()
            self.request("session/set_config_option",
                         {"sessionId": self.conv, "configId": "thought_level", "value": effort}, on_effort)
        self.bar()
        self.b.note(f"Effort: {effort}")

    @staticmethod
    def _split_model_effort(raw: str) -> tuple[str, str]:
        m = re.match(r"^(.*)-(low|medium|high|xhigh|max|ultra)$", raw.strip(), re.I)
        return (m.group(1), m.group(2).lower()) if m else (raw.strip(), "")

    def slash_model(self, arg: str) -> None:
        models = list(self.available_models)
        if not models:
            try:
                out = subprocess.run([*util.resolve("agy"), "models"], capture_output=True, text=True, encoding="utf-8",
                                     errors="replace", timeout=60, **util.SUBPROCESS_KW).stdout
                models = [(name.strip() or mid.strip(), mid.strip()) for mid, _, name in
                          (line.partition("\t") for line in out.splitlines()) if mid.strip()]
            except (OSError, subprocess.TimeoutExpired) as e:
                self.b.note(f"Couldn't list agy's models: {e}", err=True)
                return
        if arg:
            al = arg.strip().lower()
            exact = [m for m in models if al in (m[1].lower(), m[0].lower())]
            if len(exact) == 1:
                self.set_model(exact[0][1])
                return
            base, eff = self._split_model_effort(arg)
            if eff:
                bl = base.lower()
                base_exact = [m for m in models if bl in (m[1].lower(), m[0].lower())]
                base_hits = base_exact or [m for m in models if bl in f"{m[0]} {m[1]}".lower()]
                if len(base_hits) == 1:
                    self.set_model(base_hits[0][1])
                    self.set_effort(eff)
                    return
            hits = [m for m in models if al in f"{m[0]} {m[1]}".lower()]
            if len(hits) == 1:
                self.set_model(hits[0][1])
                return
            self.pick("Which model?", hits or models, self.set_model)
            return
        self.pick("Which model?", models, self.set_model)

    def set_model(self, model: str) -> None:
        live_ids = {mid for _, mid in self.available_models}
        eff = ""
        if live_ids and model not in live_ids:
            base, maybe_eff = self._split_model_effort(model)
            if maybe_eff and base in live_ids:
                model, eff = base, maybe_eff
        self.model, self.limits_at = model, 0.0
        if self._usage_groups:
            self.limits = _format_usage_chips(self.model, self._usage_groups)
        self.b.pref(model=model)
        if self.ready and self.conv:
            def on_model(res, err):
                if err:
                    self.b.note(f"Couldn't set model: {err.get('message') or err}", err=True)
                elif isinstance(res, dict):
                    self._apply_config_options(res.get("configOptions"))
                self.bar()
            self.request("session/set_config_option",
                         {"sessionId": self.conv, "configId": "model", "value": model}, on_model)
        self.bar()
        self.usage()
        self.b.note(f"Model: {model}")
        if eff:
            self.set_effort(eff)

    def restart(self) -> None:
        self.restarting = True
        self.kill()

    def bar(self) -> None:
        self._sync_cached_usage()
        parts = [self.model or "agy default"]
        if self.is_orchestrator():
            if self.orch_planner:
                parts.append(f"plan: {self._role_label(self.orch_planner)}")
            if self.orch_executor:
                parts.append(f"exec: {self._role_label(self.orch_executor)}")
        else:
            effort = self.effort
            if not effort and (m := EFFORT_RE.search(self.model)):
                effort = m[1]
            if effort:
                parts.append(effort)
        if self.ctx_size and self.ctx_used is not None:
            parts.append(f"Context {round(100 * self.ctx_used / self.ctx_size)}% used")
        parts.extend(self.limits)
        mode = "yolo" if self.yolo else self.mode or self.current_mode or "ask"
        if mode == "default":
            mode = "ask"
        self.b.bar(*parts, mode=mode, orchestrator=self.is_orchestrator())

    def _read_usage_cache(self) -> tuple[float, list[dict]]:
        try:
            st = self._usage_cache_path.stat()
            if st.st_mtime == self._usage_mtime and self._usage_groups:
                return self._usage_ts, self._usage_groups
            data = json.loads(self._usage_cache_path.read_text(encoding="utf-8"))
            ts = float(data.get("ts") or 0.0)
            groups = data.get("groups")
            if isinstance(groups, list) and groups:
                self._usage_mtime = st.st_mtime
                return ts, groups
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return 0.0, []

    def _write_usage_cache(self, ts: float, groups: list[dict]) -> None:
        tmp = self._usage_cache_path.with_name(f".agy-usage.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps({"ts": ts, "groups": groups}), encoding="utf-8")
            os.replace(tmp, self._usage_cache_path)
            self._usage_mtime = self._usage_cache_path.stat().st_mtime
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def _sync_cached_usage(self) -> bool:
        ts, groups = self._read_usage_cache()
        if not groups or ts <= self._usage_ts:
            return False
        self._usage_ts = ts
        self._usage_groups = groups
        self.limits_at = max(self.limits_at, ts)
        self.limits = _format_usage_chips(self.model, groups)
        return True

    def usage(self, *, force: bool = False) -> None:
        """Plan limits from agy's /usage (5h and weekly), shared across sessions and refreshed at most once a minute."""
        now = time.time()
        ts, cached = self._read_usage_cache()
        if cached and not force and now - ts < USAGE_TTL:
            self._usage_ts = ts
            self._usage_groups = cached
            self.limits_at = ts
            chips = _format_usage_chips(self.model, cached)
            if chips != self.limits:
                self.limits = chips
                self.bar()
            return
        if not force and now - self.limits_at < USAGE_TTL:
            return
        if self._usage_fetching:
            return
        self._usage_fetching = True
        self.limits_at = now

        def go():
            try:
                out = subprocess.run([*util.resolve("agy"), "-p", "/usage", "--output-format", "json"],
                                     capture_output=True, text=True, encoding="utf-8", errors="replace",
                                     timeout=60, cwd=self.cwd, **util.SUBPROCESS_KW).stdout
                groups = (json.loads(out).get("command") or {}).get("data", {}).get("groups") or []
            except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
                return
            finally:
                self._usage_fetching = False
            if not isinstance(groups, list) or not groups:
                return
            fetched_at = time.time()
            self._usage_ts = fetched_at
            self._usage_groups = groups
            self.limits_at = fetched_at
            self._write_usage_cache(fetched_at, groups)
            self.limits = _format_usage_chips(self.model, groups)
            self.bar()
        threading.Thread(target=go, daemon=True).start()

    def _on_update(self, u: dict) -> None:
        kind = u.get("sessionUpdate")
        if kind == "user_message_chunk":
            self._flush_cur()
            c = u.get("content") or {}
            if c.get("type") == "text":
                self.user_buf += str(c.get("text") or "")
            return
        self._flush_user()
        if kind in ("agent_message_chunk", "agent_thought_chunk"):
            c = u.get("content") or {}
            if c.get("type") != "text":
                return
            d = str(c.get("text") or "")
            if not d:
                return
            bkind = "think" if kind == "agent_thought_chunk" else "text"
            if self.cur_kind != bkind:
                self._flush_cur()
                self.seq += 1
                self.cur_kind, self.cur_key, self.cur_buf = bkind, f"agy-{self.seq}", ""
            self.cur_buf += d
            if not self.replaying:
                self.b.delta(self.cur_key, 0, bkind, d)
        elif kind in ("tool_call", "tool_call_update"):
            self._flush_cur()
            if not u.get("toolCallId") and (kind == "tool_call" or not self.tool_seq):
                self.tool_seq += 1
            tid = str(u.get("toolCallId") or f"tool-{self.tool_seq}")
            prev = self.tools.get(tid) or {}
            raw_name = str(u.get("name") or prev.get("name") or u.get("title") or "tool")
            raw_args = u.get("rawInput") or u.get("args")
            args = (
                (prev.get("args") or {}) if raw_args is None
                else (raw_args if isinstance(raw_args, dict) else {"value": raw_args})
            )
            name, args = _unwrap_mcp_tool(raw_name, args)
            if name == "call_mcp_tool" and prev.get("name") and prev["name"] != "call_mcp_tool":
                name = prev["name"]
            if name == "update_steps" or "steps" in args and name.lower() in ("update_steps", "updatesteps", "update steps"):
                raw_steps = args.get("steps")
                if isinstance(raw_steps, list) and raw_steps:
                    if not self.steps_turn:
                        self.steps_turn = 1
                    self.b.steps(raw_steps, msg_key=f"steps-{self.steps_turn}")
                return
            self.tools[tid] = {"name": name, "args": args}
            status = str(u.get("status") or "in_progress")
            done = status in ("completed", "failed", "cancelled")
            self.b.msg(f"tool-{tid}", [{"kind": "tool", "id": tid, "name": name, "args": args}], final=done)
            if done:
                out = _tool_output(u)
                self.b.tool_end(tid, out, err=(status != "completed"))
                self.tools.pop(tid, None)
        elif kind == "usage_update":
            if u.get("used") is not None:
                self.ctx_used = int(u["used"])
            if u.get("size") is not None:
                self.ctx_size = int(u["size"])
            self.bar()
            if time.time() - self.limits_at >= USAGE_TTL:
                self.usage()
        elif kind == "session_info_update":
            if u.get("title"):
                self.b.name(str(u["title"]))
        elif kind == "current_mode_update":
            if u.get("currentModeId"):
                self.current_mode = str(u["currentModeId"])
                self.bar()
        elif kind == "config_option_update":
            self._apply_config_options(u.get("configOptions"))
            self.bar()
        elif kind == "available_commands_update":
            pass
        else:
            self.b.hidden(f"agy acp {kind}", u)

    def _on_server_request(self, req_id, method: str, params: dict) -> None:
        if method == "session/request_permission":
            tc = params.get("toolCall") or {}
            opts = [o for o in params.get("options") or [] if isinstance(o, dict) and o.get("optionId")]
            allow_opt = next((o["optionId"] for o in opts if "allow" in str(o.get("kind") or o.get("optionId")).lower()),
                             opts[0]["optionId"] if opts else None)
            if (self.yolo or self.allow_all) and allow_opt is not None:
                self.send({"jsonrpc": "2.0", "id": req_id,
                           "result": {"outcome": {"outcome": "selected", "optionId": allow_opt}}})
                return
            name = str(tc.get("name") or tc.get("kind") or "tool")
            args = tc.get("rawInput") or tc.get("args") or {}
            if not isinstance(args, dict):
                args = {}
            name, args = _unwrap_mcp_tool(name, args)
            title = tc.get("title") or name
            detail = args.get("CommandLine") or args.get("Path") or args.get("Url") or ""
            edits = args.get("Edits") if isinstance(args.get("Edits"), list) else (
                args.get("edits") if isinstance(args.get("edits"), list) else None
            )
            if edits and len(edits) > 1:
                detail = f"{detail or title} ({len(edits)} edits)"
            prompt = f"Allow {name}? {detail or title}".strip()
            labels, opt_map = [], {}
            for o in opts:
                label = str(o.get("name") or o["optionId"])
                labels.append(label)
                opt_map[label] = o["optionId"]
            if allow_opt is not None and "Allow all for session" not in opt_map:
                labels.append("Allow all for session")
                opt_map["Allow all for session"] = allow_opt
            aid = f"acp-perm-{req_id}"
            with self.qlock:
                self.asks[aid] = (req_id, opt_map)
            self.b.ask(aid, prompt, labels)
        elif method == "elicitation/create":
            specs = _parse_elicitation(params.get("requestedSchema") or {})
            if not specs:
                self.send({"jsonrpc": "2.0", "id": req_id, "result": {"action": "decline"}})
                return

            def on_answers(answers):
                if answers is None:
                    self.send({"jsonrpc": "2.0", "id": req_id, "result": {"action": "decline"}})
                    return
                content = {}
                for spec, ans in zip(specs, answers):
                    cmap = spec["map"]
                    if spec["multi"]:
                        picked = [cmap[x] for x in ans if x in cmap]
                        extra = [x for x in ans if x not in cmap]
                        if picked:
                            content[spec["key"]] = picked
                        if extra and spec["other_key"]:
                            content[spec["other_key"]] = ", ".join(extra)
                    else:
                        val = ans[0] if ans else ""
                        if val in cmap:
                            content[spec["key"]] = cmap[val]
                        elif val and spec["other_key"]:
                            content[spec["other_key"]] = val
                        elif val:
                            content[spec["key"]] = val
                self.send({"jsonrpc": "2.0", "id": req_id, "result": {"action": "accept", "content": content}})

            qs = [{"question": s["question"], "options": s["options"], "multi": s["multi"], "other": s["other"]}
                  for s in specs]
            self.questions(f"acp-elicit-{req_id}", qs, on_answers)
        else:
            self.send({"jsonrpc": "2.0", "id": req_id,
                       "error": {"code": -32601, "message": f"Unsupported client method: {method}"}})

    def run_btw(self, btw_id: str, question: str) -> None:
        """Answer /btw by forking the active ACP session, prompting without tools, and closing the fork."""
        with self.qlock:
            ready, conv = self.ready, self.conv
        if not ready or not conv:
            self.b.btw_done(btw_id, "Wait for the session to start before using /btw.", err=True)
            return

        def on_fork(res, err):
            if err or not isinstance(res, dict) or not res.get("sessionId"):
                msg = (err.get("message") if isinstance(err, dict) else str(err)) if err else "Could not fork session."
                self.b.btw_done(btw_id, str(msg or "agy /btw fork failed"), err=True)
                return
            fork_sid = str(res["sessionId"])
            st = {"id": btw_id, "text": "", "aborted": False, "prompting": True}
            with self._btw_lock:
                self._btw_conv_ids.add(fork_sid)
                self._btw_sessions[fork_sid] = st

            def on_prompt(pres, perr):
                with self._btw_lock:
                    cur = self._btw_sessions.pop(fork_sid, st)
                self.request("session/close", {"sessionId": fork_sid})
                text = cur["text"].strip()
                stop = pres.get("stopReason") if isinstance(pres, dict) else ""
                if cur["aborted"] or stop == "cancelled":
                    self.b.btw_done(btw_id, f"{text}\n\n*(Stopped)*".strip() if text else "Stopped")
                elif perr:
                    emsg = perr.get("message") if isinstance(perr, dict) else str(perr)
                    self.b.btw_done(btw_id, str(emsg or "agy /btw failed"), err=True)
                else:
                    self.b.btw_done(btw_id, text or "(no response)")

            self.request("session/prompt", {
                "sessionId": fork_sid,
                "prompt": [{"type": "text", "text": btw_prompt(question)}],
            }, on_prompt)

        self.request("session/fork", {"sessionId": conv, "cwd": self.cwd, "mcpServers": []}, on_fork)

    def btw_abort(self, btw_id: str) -> None:
        super().btw_abort(btw_id)
        to_cancel: list[str] = []
        with self._btw_lock:
            for fsid, st in self._btw_sessions.items():
                if not btw_id or st["id"] == btw_id:
                    st["aborted"] = True
                    to_cancel.append(fsid)
        for fsid in to_cancel:
            self.send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": fsid}})

    def event(self, msg: dict) -> None:
        params = msg.get("params") or {}
        sid = params.get("sessionId")
        btw_sessions = getattr(self, "_btw_sessions", None)
        if "method" in msg and "id" in msg:
            is_btw = False
            if sid and btw_sessions:
                with self._btw_lock:
                    is_btw = sid in btw_sessions
            if is_btw:
                if msg["method"] == "session/request_permission":
                    self.send({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": {"outcome": "cancelled"}}})
                elif msg["method"] == "elicitation/create":
                    self.send({"jsonrpc": "2.0", "id": msg["id"], "result": {"action": "decline"}})
                else:
                    self.send({"jsonrpc": "2.0", "id": msg["id"],
                               "error": {"code": -32601, "message": "Disabled during /btw"}})
                return
            self._on_server_request(msg["id"], str(msg["method"]), params)
        elif "id" in msg:
            then = self.pop_pending(msg["id"])
            if then:
                then(msg.get("result"), msg.get("error"))
        elif msg.get("method") == "session/update":
            upd = params.get("update")
            if sid:
                btw = None
                if btw_sessions:
                    with self._btw_lock:
                        btw = btw_sessions.get(sid)
                if btw is not None:
                    if btw.get("prompting") and isinstance(upd, dict) and upd.get("sessionUpdate") == "agent_message_chunk":
                        c = upd.get("content") or {}
                        if c.get("type") == "text" and c.get("text"):
                            delta = str(c["text"])
                            btw["text"] += delta
                            self.b.btw_delta(btw["id"], delta)
                    return
                if self.conv and sid != self.conv:
                    return
            if isinstance(upd, dict):
                self._on_update(upd)
        else:
            self.b.hidden("agy acp event", msg)

    def _init_acp(self) -> None:
        with self.qlock:
            self.ready = False
            self.active_turns = 0
            self.asks = {}
        self.request("initialize", {
            "protocolVersion": 1,
            "clientCapabilities": {"elicitation": {"form": {}}},
            "clientInfo": {"name": "deck", "version": "1.0"},
        }, self.started)

    def run(self, first: str) -> int:
        if first:
            with self.qlock:
                self.queue.append(first)
        self.bar()
        self._init_acp()
        while True:
            code = self.pump(self.event)
            if not self.restarting:
                return code
            self.restarting = False
            self._flush_cur()
            self.working(False)
            with self.b.lock:
                self.b.out.flush()
                self.b.out.close()
                self.b.out = open(self.b.out_path, "w", encoding="utf-8")
            self.b.emit({"t": "clear", "log": time.time_ns()})
            self.resume = bool(self.conv)
            self.spawn()
            self._init_acp()
