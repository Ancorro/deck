"""Plugins that come with Deck, in its own plugins/ folder (see plugins/README.md).

Only these run inside Deck. This module stays free of Deck imports: hosts/site.py and the agents' tool server load it early.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any, cast

ROOT = Path(__file__).resolve().parent.parent.parent / "plugins"


@dataclass(frozen=True)
class Bundled:
    id: str
    dir: Path
    name: str
    version: str
    description: str
    api: str
    sync: tuple[str, ...]

    @property
    def page(self) -> Path | None:
        """The folder of its page files, when it has a page."""
        folder = self.dir / "page"
        return folder if (folder / "page.js").is_file() else None

    def load(self, part: str) -> ModuleType | None:
        """Its `server.py` or `agent.py`, loaded once."""
        path = self.dir / f"{part}.py"
        name = f"deck_plugin_{self.id}_{part}"
        if name in sys.modules:
            return sys.modules[name]
        spec = importlib.util.spec_from_file_location(name, path) if path.is_file() else None
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            del sys.modules[name]
            raise
        return module


def _read(folder: Path) -> Bundled:
    raw = cast(dict[str, Any], json.loads((folder / "plugin.json").read_text(encoding="utf-8")))
    deck = cast(dict[str, Any], raw.get("deck") or {})
    return Bundled(
        id=folder.name, dir=folder, name=str(raw.get("displayName") or folder.name), version=str(raw.get("version") or ""),
        description=str(raw.get("description") or ""), api=str(deck.get("api") or ""),
        sync=tuple(str(x) for x in cast(list[Any], deck.get("sync") or [])),
    )


@cache
def found() -> tuple[Bundled, ...]:
    return tuple(_read(p.parent) for p in sorted(ROOT.glob("*/plugin.json")))


def get(pid: str) -> Bundled | None:
    return next((b for b in found() if b.id == pid), None)
