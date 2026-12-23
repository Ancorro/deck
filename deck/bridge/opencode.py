import json
import os
import re
import time
from pathlib import Path
from typing import Any

from . import util
from .acp import Acp, fuzzy_models
from .bridge import Bridge
from .protocol import Json, Say

_MODEL_STATE = Path(".local") / "state" / "opencode" / "model.json"


def _normalize_model(raw: Any) -> str:
    if isinstance(raw, dict):
        d = util.obj(raw)
        prov, mid = str(d.get("providerID") or "").strip(), str(d.get("modelID") or "").strip()
        return f"{prov}/{mid}" if prov and mid else mid
    return str(raw or "").strip()


class OpenCode(Acp):
    YOLO = "--auto"
    DEFAULT_LABEL = "OpenCode"
    MODES = (
        ("Ask before tools", "ask"),
        ("Accept edits", "accept-edits"),
        ("Plan", "plan"),
        ("Skip permissions (YOLO)", "yolo"),
    )
    MODE_SPECS: dict[str, tuple[str, Json | None]] = {
        "ask": ("build", {"bash": "ask", "edit": "ask"}),
        "accept-edits": ("build", {"bash": "ask", "edit": "allow"}),
        "plan": ("plan", {"bash": "ask"}),
        "yolo": ("build", None),
    }
    MODE_ALIASES = {
        "default": "ask", "build": "ask", "edits": "accept-edits",
        "acceptedits": "accept-edits", "bypass": "yolo", "bypasspermissions": "yolo",
    }
    SAMPLING_ERROR = re.compile(r"temperature|top[_ -]?[pk]\b|sampling", re.I)

    def __init__(self, b: Bridge, args: list[str], resume: bool, cwd: str) -> None:
        super().__init__(b, args, resume, cwd)
        if isinstance(self.b.prefs.get("model"), dict):
            self.model = _normalize_model(self.b.prefs.get("model"))
        self.mode = self.mode_of(str(self.b.prefs.get("mode") or "")) or ("yolo" if self.yolo else "ask")
        self.yolo = self.mode == "yolo"
        self.resent = 0.0
        self._bin_name = b.custom_bin or "opencode"
        self.spawn()

    def _spec(self) -> tuple[str, Json | None]:
        return self.MODE_SPECS.get(self.mode, ("build", None))

    def _serve_env(self) -> dict[str, str] | None:
        perms = self._spec()[1]
        if perms is None or (self.b.clean and "mode" not in self.b.prefs):
            return None
        env = dict(os.environ)
        raw = env.get("OPENCODE_CONFIG_CONTENT") or ""
        try:
            cfg = util.obj(json.loads(raw)) if raw.strip() else {}
        except ValueError:
            cfg = {}
        cfg["permission"] = {**util.obj(cfg.get("permission")), **perms}
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps(cfg)
        return env

    def spawn(self) -> None:
        self.start([*util.resolve(self._bin_name), "acp", "--cwd", self.cwd, *self.args], env=self._serve_env())

    def _wrap_prompt(self, text: str) -> str:
        return text

    def _display_mode(self) -> str:
        if self.yolo:
            return "yolo"
        if self.current_mode == "plan" or (self.mode == "plan" and self.current_mode):
            return self.current_mode
        return self.mode or self.current_mode or "ask"

    def _desired_mode(self) -> str:
        return self._spec()[0]

    def set_mode(self, mode: str) -> None:
        old_perms = self._spec()[1]
        new_agent, new_perms = self.MODE_SPECS[mode]
        if old_perms != new_perms:
            self._adopt_mode(mode, mode == "yolo")
            with self.qlock:
                self.ready = False
            if not self.restarting:
                self.restart()
        elif self.ready and self.session_id:
            self._request_mode(new_agent, mode, mode == "yolo")
        else:
            self._adopt_mode(mode, mode == "yolo")

    def slash_plan(self, arg: str) -> None:
        if self.mode != "plan":
            self.slash_mode("plan")
        if arg:
            self.command(Say(arg))

    def slash_model(self, arg: str) -> None:
        if not (models := list(self.available_models)):
            self.b.note("OpenCode has not listed selectable models yet")
            return
        hits = fuzzy_models(arg, models) if arg else models
        if arg and len(hits) == 1:
            self.set_model(hits[0][1])
            return
        if len(hits) <= 20:
            self.pick("Which model?", hits, self.set_model)
            return
        if arg:
            self.b.note(f"{len(hits)} models match: narrow it down")
            return
        st = util.obj(util.read_json(Path.home() / _MODEL_STATE))
        keep = {_normalize_model(m) for m in (*util.arr(st.get("recent")), *util.arr(st.get("favorite")))}
        if self.model:
            keep.add(self.model)
        short = [m for m in models if m[1] in keep] or models[:20]
        self.pick(f"Which model? ({len(models)} in all: /model <name> to search them)", short, self.set_model)

    def _on_turn_error(self, text: str, err: Json) -> bool:
        msg = str(err.get("message") or util.obj(err.get("data")).get("message") or "")
        skip_file = os.environ.get("DECK_SAMPLING_SKIP")
        if not (skip_file and self.SAMPLING_ERROR.search(msg)):
            return False
        if time.time() - self.resent < 5:
            return True
        sampling_path = os.environ.get("DECK_SAMPLING")
        if not (sampling_path and util.obj(util.read_json(Path(sampling_path))).get("sampling")):
            return False
        model = self.model or self.current_model
        skip = util.arr(util.read_json(Path(skip_file)))
        if not model or model in skip or not text:
            return False
        util.write_atomic(Path(skip_file), json.dumps([*skip, model]))
        self.resent = time.time()
        self.b.note(f"{model} doesn't take the sampling settings (Session → Sampling): sent again without them")
        self._send_prompt(text, show_user=False)
        return True
