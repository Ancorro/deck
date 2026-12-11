"""agy's adapter (Google's Antigravity CLI): an ACP adapter (`acp.py`) plus agy-specific usage chips,
orchestrator planner/executor split, info slash commands, and local summary index."""
import contextlib
import json
import os
import re
import sqlite3
import subprocess
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any

from . import util
from .acp import EFFORT_SUFFIX_RE, Acp
from .adapter import fuzzy
from .bridge import Bridge
from .protocol import Command, Json, Say, text_block
from .util import WINDOWS

INFO_COMMANDS = {
    "/help", "/usage", "/quota", "/skills", "/agents", "/credits", "/config", "/settings",
    "/permissions", "/hooks", "/plugin", "/plugins", "/changelog",
}
RESET_WORDS = {"reset", "default", "clear", "none"}
_GENERIC_MODEL_TOKENS = {"gemini", "claude", "gpt", "pro", "orchestrator", "low", "medium", "high", "xhigh", "max", "minimal"}
USAGE_TTL = 60.0


def _model_tokens(mid: str) -> list[str]:
    return [t for t in mid.lower().split("-")
            if t and t not in _GENERIC_MODEL_TOKENS and not re.fullmatch(r"\d+(?:\.\d+)*", t)]


def _match_usage_groups(model: str, groups: list[Json]) -> list[Json]:
    """Match an agy model id (including orchestrator-* and 3P models) to its /usage quota group."""
    if not groups:
        return []

    def toks(g: Json) -> set[str]:
        return set(re.findall(r"[a-z0-9]+", f"{g.get('name') or ''} {g.get('description') or ''}".lower()))

    spec, prefix = set(_model_tokens(model)), (model.lower().split("-", 1)[0] if model else "")
    return (([g for g in groups if spec & toks(g)] if spec else [])
            or ([g for g in groups if prefix in toks(g)] if prefix else []) or list(groups))


def _format_usage_chips(model: str, groups: list[Json]) -> list[str]:
    selected = _match_usage_groups(model, groups)
    chips: list[str] = []
    for g in selected:
        gname = str(g.get("name") or "").strip()
        tag = f"{gname.split()[0].lower()} " if len(selected) > 1 and gname else ""
        for k in sorted(map(util.obj, util.arr(g.get("buckets"))), key=lambda b: b.get("window") != "5h"):
            if (rem := k.get("remaining_fraction")) is None:
                continue
            try:
                frac = max(0.0, min(1.0, float(rem)))
            except (TypeError, ValueError):
                continue
            win = {"5h": "5h", "weekly": "wk"}.get(str(k.get("window") or ""), str(k.get("window") or ""))
            chips.append(f"{tag}{win} {round(100 * (1.0 - frac))}% used")
    return chips


class Agy(Acp):
    """Google Antigravity CLI (`agy acp --stdio`): extends Acp with usage quota chips, orchestrator planner/executor
    split controls, native `/compact`, print-mode info commands, and SQLite conversation history fallback."""

    YOLO = "--dangerously-skip-permissions"
    NATIVE_QUEUE = True
    STRIP_TOOL_HEADERS = True
    REQUIRE_FORK_CAP = False
    CLIENT_CAPS: Json = {"elicitation": {"form": {}}}
    MODES = (("Ask before tools", "ask"), ("Accept edits", "accept-edits"),
             ("Auto (safe commands)", "auto"), ("Plan", "plan"), ("Skip permissions (YOLO)", "yolo"))
    MODE_ALIASES = {"default": "ask", "bypass": "yolo", "bypasspermissions": "yolo"}
    MODE_TITLE = "Agent mode"

    @property
    def APP_DATA(self) -> Path:
        return Path.home() / ".gemini" / "antigravity-cli"

    @property
    def SUMMARIES(self) -> Path:  # not at import: on Windows home is known only after util.windows_env()
        return self.APP_DATA / "conversation_summaries.db"

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str) -> None:
        super().__init__(b, args, resume, cwd)
        orch = (util.obj(self.b.prefs["orchestrator"]) if isinstance(self.b.prefs.get("orchestrator"), dict)
                else util.obj(self._read_base_settings().get("orchestrator")))
        self.orch_planner, self.orch_executor = str(orch.get("planner") or ""), str(orch.get("executor") or "")
        self.model_variants: list[tuple[str, str]] = []
        self.limits: list[str] = []
        self.limits_at = self._usage_ts = 0.0
        self._usage_groups: list[Json] = []
        self._usage_fetching = False
        self._usage_cache = util.JsonCache(self.b.out_path.parent / ".agy-usage.json")
        self.spawn()

    def _read_base_settings(self) -> Json:
        return util.obj(util.read_json(self.APP_DATA / "settings.json"))

    def _cli_dir_args(self) -> list[str]:
        """When this session overrides Orchestrator planner/executor, write a per-session CLI settings overlay."""
        if not self.orch_planner and not self.orch_executor:
            return []
        cli_dir = f"deck-{re.sub(r'[^A-Za-z0-9_.-]+', '-', self.b.session).strip('-') or 'session'}"
        merged = self._read_base_settings()
        merged["orchestrator"] = {k: v for k, v in (("planner", self.orch_planner), ("executor", self.orch_executor)) if v}
        try:
            util.write_atomic(self.APP_DATA / cli_dir / "settings.json",
                              json.dumps(merged, indent=2, ensure_ascii=False) + "\n")
        except OSError:
            return []
        return ["--cli_dir_name", cli_dir]

    def spawn(self) -> None:
        self.start([*util.resolve("agy"), "acp", "--stdio",
                    *([self.YOLO] if self.yolo else []), *self._cli_dir_args(), *self.args])

    def _session_meta(self) -> Json:
        ag: Json = {}
        if self.instructions:
            ag["systemPrompt"] = {"append": self.instructions}
        if eager := [str(s["name"]) for s in self.computer_mcp if s.get("name")]:
            ag["eagerMcpServers"] = eager  # load the computer tools up front, not behind call_mcp_tool's lookup
        return {"_meta": {"antigravity": ag}} if ag else {}

    def _wrap_prompt(self, text: str) -> str:
        return text

    def _desired_mode(self) -> str:
        return "default" if self.yolo else (self.mode if self.mode in ("accept-edits", "auto", "plan") else "default")

    def session_ready(self, res: Any) -> None:
        raw_m = util.arr(util.obj(util.obj(res).get("models")).get("availableModels"))
        if raw_m:
            self.model_variants = [(str(m.get("name") or m["modelId"]), str(m["modelId"]))
                                   for m in map(util.obj, raw_m)
                                   if m.get("modelId") and "orchestrator" not in str(m["modelId"]).lower()]
        super().session_ready(res)

    def _finish_ready(self) -> None:
        super()._finish_ready()
        self.usage()

    def _after_turn(self) -> None:
        self.usage()

    def _on_usage_update(self, u: Json) -> None:
        super()._on_usage_update(u)
        if time.time() - self.limits_at >= USAGE_TTL:
            self.usage()

    def _no_effort_message(self) -> str:
        return ("Orchestrator sets effort per role — use Planner or Executor"
                if self.is_orchestrator() else super()._no_effort_message())

    # ---- info commands, /compact, /mode, /model ----
    def handle(self, c: Command) -> None:
        if isinstance(c, Say) and (text := c.text.strip()) and (cmd := text.split(maxsplit=1)[0]) in INFO_COMMANDS:
            self.b.user(text)
            try:
                out = util.run_text([*util.resolve("agy"), "-p", text, "--output-format", "json",
                                     *(["--model", self.model] if self.model else [])], cwd=self.cwd, timeout=30)
                result = util.obj(json.loads(out))
                if result.get("status") == "ERROR":
                    raise ValueError(result.get("error") or "agy command failed")
                response = str(result.get("response") or json.dumps(
                    util.obj(result.get("command")).get("data") or {}, ensure_ascii=False, indent=2))
                self.b.msg(f"command-{time.monotonic_ns()}", [text_block(response.strip())])
            except (OSError, subprocess.SubprocessError, ValueError) as e:
                self.b.note(f"agy {cmd}: {e}", err=True)
            return
        super().handle(c)

    def set_mode(self, mode: str) -> None:
        was_yolo = self.yolo
        self.mode, self.yolo, self.allow_all = ("" if mode == "ask" else mode), mode == "yolo", False
        self.b.pref(mode=self.mode, yolo=self.yolo)
        # Switching out of --dangerously-skip-permissions requires restarting agy acp without the flag.
        if was_yolo and not self.yolo:
            self.bar()
            self.b.note(f"Mode: {mode}")
            self.restart()
            return
        self.current_mode = "default" if mode in ("ask", "yolo") else mode
        if self.ready and self.session_id:
            self.request("session/set_mode", {"sessionId": self.session_id, "modeId": self.current_mode},
                         lambda _: self.bar(), lambda e: self.b.note(f"Couldn't switch mode: {e.get('message', e)}", err=True))
        self.bar()
        self.b.note(f"Mode: {mode}")

    def slash_compact(self, arg: str) -> None:
        if self.busy:
            self.b.note("Stop the current turn before compacting")
        elif not self.ready or not self.session_id:
            self.b.note("Nothing to compact yet")
        else:
            self.b.note("Compacting the conversation…")
            self._send_prompt(f"/compact {arg}".strip(), show_user=False)

    def set_model(self, model: str) -> None:
        self.limits_at = 0.0
        if self._usage_groups:
            self.limits = _format_usage_chips(model, self._usage_groups)
        super().set_model(model)
        self.usage()

    def _fallback_models(self) -> list[tuple[str, str]]:
        try:
            out = util.run_text([*util.resolve("agy"), "models"], timeout=60)
            return [(n.strip() or mid.strip(), mid.strip())
                    for mid, _, n in (line.partition("\t") for line in out.splitlines()) if mid.strip()]
        except (OSError, subprocess.TimeoutExpired) as e:
            self.b.note(f"Couldn't list agy's models: {e}", err=True)
            return []

    def conversations(self) -> list[tuple[str, str]]:
        """This folder's conversations from agy's own summary index, newest first."""
        try:
            with contextlib.closing(sqlite3.connect(f"file:{self.SUMMARIES.as_posix()}?mode=ro", uri=True)) as db:
                rows = db.execute("select conversation_id, title, preview, last_modified_time, workspace_uris from "
                                  "conversation_summaries where parent_conversation_id = '' order by last_modified_time desc "
                                  "limit 200").fetchall()
        except sqlite3.Error:
            return []
        here = os.path.normcase(os.path.normpath(self.cwd))
        out: list[tuple[str, str]] = []
        for cid, title, preview, when, uris in rows:
            try:
                paths = [urllib.parse.unquote(urllib.parse.urlparse(str(u)).path).lstrip("/" if WINDOWS else "")
                         for u in util.arr(json.loads(uris or "[]"))]
            except ValueError:
                paths = []
            if cid != self.session_id and cid not in self._btw_conv_ids and any(
                    os.path.normcase(os.path.normpath(p)) == here for p in paths):
                try:
                    w = datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", str(when))).astimezone().strftime("%b %d %H:%M")
                except (ValueError, OSError, OverflowError):
                    w = str(when)[:16]
                out.append((f"{w}  {title or preview or cid}", str(cid)))
        return out

    # ---- orchestrator planner/executor split ----
    def is_orchestrator(self) -> bool:
        return "orchestrator" in self.model.lower()

    def _orchestrator_preset_for(self, planner: str) -> str:
        orchs = [m for _, m in self.available_models if "orchestrator" in m.lower()]
        toks = _model_tokens(planner)
        if toks and (hit := next((m for m in orchs if any(t in m.lower() for t in toks)), "")):
            return hit
        return self.model if self.is_orchestrator() else (orchs[0] if orchs else self.model)

    def _concrete_models(self) -> list[tuple[str, str]]:
        if self.model_variants:
            return list(self.model_variants)
        non_orch = [(n, m) for n, m in self.available_models if "orchestrator" not in m.lower()]
        if non_orch and any(EFFORT_SUFFIX_RE.match(m) for _, m in non_orch):
            return non_orch
        if parsed := [(n, m) for n, m in self._fallback_models() if "orchestrator" not in m.lower()]:
            self.model_variants = parsed
            return list(parsed)
        return non_orch

    def _role_label(self, mid: str) -> str:
        return re.sub(r"^(?:Gemini\s+4|Claude)\s+", "", next((n for n, m in self.model_variants if m == mid), mid)).strip() or mid

    def _resolve_role_effort(self, role: str, cur: str, effort: str, models: list[tuple[str, str]]) -> str:
        fam = EFFORT_SUFFIX_RE.sub(r"\1", cur) if cur and EFFORT_SUFFIX_RE.match(cur) else ""
        if not fam:
            fams = list(dict.fromkeys(EFFORT_SUFFIX_RE.sub(r"\1", m) for _, m in models if EFFORT_SUFFIX_RE.match(m)))
            if role == "planner":
                toks = set(_model_tokens(self.model))
                fam = next((f for f in fams if toks & set(_model_tokens(f))), fams[0] if fams else "")
            else:
                ptoks = set(_model_tokens(self.orch_planner or self.model))
                wl = [f for f in fams if any(m == f"{f}-{effort}" for _, m in models)]
                fam = next((f for f in wl if not (ptoks & set(_model_tokens(f)))), wl[0] if wl else (fams[0] if fams else ""))
        cand = f"{fam}-{effort}" if fam else ""
        return cand if cand and (any(m == cand for _, m in models) or not models) else ""

    def _pick_role(self, role: str, arg: str) -> None:
        cur, low = (self.orch_planner if role == "planner" else self.orch_executor), arg.strip().lower()
        if low in RESET_WORDS:
            self.set_orchestrator_role(role, "")
            return
        models = self._concrete_models()
        if low in ("low", "medium", "high", "xhigh", "max") and (cand := self._resolve_role_effort(role, cur, low, models)):
            self.set_orchestrator_role(role, cand)
            return
        ranked = sorted(models, key=lambda x: x[1] != cur)
        hits = fuzzy(arg, ranked, lambda n, _: n, lambda _, mid: mid) if low else ranked
        if low and len(hits) <= 1:
            self.set_orchestrator_role(role, hits[0][1] if hits else arg.strip())
            return
        opts: list[tuple[str, str]] = [("Reset to preset default", "")] if cur and not low else []
        opts.extend((f"✓ {n}" if m == cur else n, m) for n, m in (hits or ranked))
        self.pick(f"Orchestrator {role} ({next((n for n, m in models if m == cur), cur) if cur else 'preset default'})",
                  opts, lambda val: self.set_orchestrator_role(role, val))

    def slash_planner(self, arg: str) -> None:
        self._pick_role("planner", arg)

    def slash_executor(self, arg: str) -> None:
        self._pick_role("executor", arg)

    def slash_orchestrator(self, arg: str) -> None:
        text = arg.strip()
        if text.lower() in RESET_WORDS:
            self.set_orchestrator_split("", "")
            return
        if kv := dict(re.findall(r"\b(planner|executor)\s*=\s*(\S+)", text, re.I)):
            self.set_orchestrator_split(
                "" if kv.get("planner", "").lower() in RESET_WORDS else kv.get("planner", self.orch_planner),
                "" if kv.get("executor", "").lower() in RESET_WORDS else kv.get("executor", self.orch_executor),
            )
            return
        opts = [(f"Planner: {self._role_label(self.orch_planner) if self.orch_planner else 'preset default'}", "planner"),
                (f"Executor: {self._role_label(self.orch_executor) if self.orch_executor else 'preset default'}", "executor"),
                *([("Reset both to preset defaults", "reset")] if self.orch_planner or self.orch_executor else [])]
        self.pick("Orchestrator split", opts, lambda w: (
            self.set_orchestrator_split("", "") if w == "reset" else self._pick_role(w, "")))

    slash_orch = slash_orchestrator

    def set_orchestrator_role(self, role: str, value: str) -> None:
        self.set_orchestrator_split(value if role == "planner" else self.orch_planner,
                                    value if role == "executor" else self.orch_executor)

    def set_orchestrator_split(self, planner: str, executor: str) -> None:
        self.orch_planner, self.orch_executor = planner.strip(), executor.strip()
        saved = {k: v for k, v in (("planner", self.orch_planner), ("executor", self.orch_executor)) if v}
        prefs_upd: Json = {"orchestrator": saved}
        if saved:
            target = self._orchestrator_preset_for(self.orch_planner)
            if not self.is_orchestrator() or (self.orch_planner and target != self.model):
                self.model = prefs_upd["model"] = target
        self.b.pref(**prefs_upd)
        self.bar()
        p_txt = self._role_label(self.orch_planner) if self.orch_planner else "preset default"
        e_txt = self._role_label(self.orch_executor) if self.orch_executor else "preset default"
        msg = f"Orchestrator split: planner {p_txt}, executor {e_txt}" if saved else "Orchestrator split reset to preset defaults"
        self.b.note(msg)
        if self.ready:
            self.restart()

    # ---- status bar & shared usage quota cache ----
    def bar(self) -> None:
        _, cached = self._usage_cache.load()
        groups = [util.obj(g) for g in util.arr(cached.get("groups"))]
        if (ts := float(cached.get("ts") or 0.0)) > self._usage_ts and groups:
            self._usage_ts, self._usage_groups, self.limits_at = ts, groups, max(self.limits_at, ts)
            self.limits = _format_usage_chips(self.model, groups)
        parts = [self.model or "agy default"]
        if self.is_orchestrator():
            parts.extend(p for p in (f"plan: {self._role_label(self.orch_planner)}" if self.orch_planner else "",
                                     f"exec: {self._role_label(self.orch_executor)}" if self.orch_executor else "") if p)
        elif effort := (self.effort or self.split_model_effort(self.model)[1]):
            parts.append(effort)
        if self.ctx_size and self.ctx_used is not None:
            parts.append(f"Context {round(100 * self.ctx_used / self.ctx_size)}% used")
        mode = "yolo" if self.yolo else self.mode or self.current_mode or "ask"
        self.b.bar(*parts, *self.limits, mode="ask" if mode == "default" else mode, orchestrator=self.is_orchestrator())

    def usage(self, *, force: bool = False) -> None:
        """Plan limits from agy's /usage (5h and weekly), shared across sessions and refreshed at most once a minute."""
        now = time.time()
        _, data = self._usage_cache.load()
        ts, cached = float(data.get("ts") or 0.0), [util.obj(g) for g in util.arr(data.get("groups"))]
        if cached and not force and now - ts < USAGE_TTL:
            self._usage_ts, self._usage_groups, self.limits_at = ts, cached, ts
            if (chips := _format_usage_chips(self.model, cached)) != self.limits:
                self.limits = chips
                self.bar()
            return
        if (not force and now - self.limits_at < USAGE_TTL) or self._usage_fetching:
            return
        self._usage_fetching, self.limits_at = True, now
        threading.Thread(target=self._fetch_usage, daemon=True).start()

    def _fetch_usage(self) -> None:
        try:
            out = util.run_text([*util.resolve("agy"), "-p", "/usage", "--output-format", "json"], cwd=self.cwd, timeout=60)
            data = util.obj(util.obj(util.obj(json.loads(out)).get("command")).get("data"))
            groups = [util.obj(g) for g in util.arr(data.get("groups"))]
        except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
            return
        finally:
            self._usage_fetching = False
        if not groups:
            return
        fetched_at = time.time()
        self._usage_ts, self._usage_groups, self.limits_at = fetched_at, groups, fetched_at
        self._usage_cache.save({"ts": fetched_at, "groups": groups})
        self.limits = _format_usage_chips(self.model, groups)
        self.bar()
