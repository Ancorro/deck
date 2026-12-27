"""Notices about shared files, so the code that saves a file does not need to know who syncs it or caches it."""
import contextlib
from collections.abc import Callable
from typing import Any

_on_saved: list[Callable[[str], Any]] = []
_on_synced: list[tuple[str, Callable[[], Any]]] = []


def on_saved(hook: Callable[[str], Any]) -> None:
    """Call `hook(path)` when this host saves a shared file; the path is relative to the data folder."""
    _on_saved.append(hook)


def saved(rel: str) -> None:
    for hook in _on_saved:
        hook(rel)


def on_synced(rel: str, hook: Callable[[], Any]) -> None:
    """Call `hook()` after another host's copy of `rel` replaced ours."""
    _on_synced.append((rel, hook))


def synced(rels: set[str]) -> None:
    for rel, hook in _on_synced:
        if rel in rels:
            with contextlib.suppress(OSError):
                hook()
