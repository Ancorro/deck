"""Add a plugin from a folder or a Git address, and remove one."""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..core import config
from . import plugin_runtime, plugins


def _git_slug(source: str) -> str:
    raw = urlsplit(source).path if "://" in source else source.rsplit(":", 1)[-1]
    name = raw.rstrip("/").rsplit("/", 1)[-1]
    return name.removesuffix(".git")


def _derive_plugin_id(explicit: str, manifest: dict[str, Any], fallback: str) -> str:
    mname = str(manifest.get("name") or "").strip()
    pid = explicit or (fallback if plugins.VALID_ID.fullmatch(fallback) else mname)
    if not pid or not plugins.VALID_ID.fullmatch(pid):
        raise ValueError(f"Invalid plugin ID: {pid or fallback!r}")
    return pid


def _rmtree_readonly(path: Path) -> None:
    def _onexc(func: Any, p: str, _exc: BaseException) -> None:
        os.chmod(p, stat.S_IWRITE)
        func(p)

    shutil.rmtree(path, onexc=_onexc)


def _link_plugin_dir(src: Path, dest: Path) -> None:
    if os.name == "nt":
        try:
            import _winapi  # noqa: PLC0415

            _winapi.CreateJunction(str(src), str(dest))
        except OSError:
            shutil.copytree(src, dest)
    else:
        os.symlink(src, dest, target_is_directory=True)


def _install_from_git(source: str, explicit_id: str, dest_root: Path) -> str:
    staging = Path(tempfile.mkdtemp(prefix=".install-", dir=dest_root))
    try:
        proc = subprocess.run(
            ["git", "clone", "--depth", "1", "--", source, str(staging)],
            capture_output=True, text=True, timeout=120, **config.OWN_CONSOLE,
        )
        if proc.returncode != 0:
            raise ValueError((proc.stderr or proc.stdout or "git clone failed").strip()[:400])
        mpath = plugins.find_manifest(staging)
        manifest = plugins.read_dict(mpath) if mpath else None
        if manifest is None:
            raise ValueError("No plugin.json manifest found in repository")
        mname = str(manifest.get("name") or "").strip()
        pid = explicit_id or (mname if plugins.VALID_ID.fullmatch(mname) else _git_slug(source))
        if not pid or not plugins.VALID_ID.fullmatch(pid):
            raise ValueError(f"Invalid plugin ID: {pid!r}")
        dest = dest_root / pid
        if dest.exists() or plugins.is_link(dest) or plugins.get_plugin(pid) is not None:
            raise ValueError(f"Plugin already exists: {pid}")
        staging.rename(dest)
        return pid
    except subprocess.TimeoutExpired as exc:
        raise ValueError("git clone timed out") from exc
    except Exception:
        if staging.exists():
            _rmtree_readonly(staging)
        raise


def install_plugin(source: str, plugin_id: str = "") -> dict[str, Any]:
    src_raw = source.strip()
    explicit_id = plugin_id.strip()
    if not src_raw:
        raise ValueError("Plugin folder path or Git URL is required")
    if explicit_id and not plugins.VALID_ID.fullmatch(explicit_id):
        raise ValueError(f"Invalid plugin ID: {explicit_id!r}")
    dest_root = plugins.plugin_roots()[0]
    dest_root.mkdir(parents=True, exist_ok=True)
    if re.match(r"^(https?://|ssh://|git@|file://)", src_raw):
        pid = _install_from_git(src_raw, explicit_id, dest_root)
    else:
        src = Path(os.path.expanduser(src_raw)).resolve()
        if not src.is_dir():
            raise ValueError(f"Folder not found: {src_raw}")
        mpath = plugins.find_manifest(src)
        manifest = plugins.read_dict(mpath) if mpath else None
        if manifest is None:
            raise ValueError("Folder does not contain a plugin.json manifest")
        pid = _derive_plugin_id(explicit_id, manifest, src.name)
        dest = dest_root / pid
        if dest.exists() or plugins.is_link(dest) or plugins.get_plugin(pid) is not None:
            raise ValueError(f"Plugin already exists: {pid}")
        _link_plugin_dir(src, dest)
    plugins.note_enabled(pid)
    plugins.invalidate_cache()
    info = plugins.get_plugin(pid)
    if info is None:
        raise ValueError(f"Installed plugin could not be loaded: {pid}")
    return plugins.public_info(info)


async def remove_plugin(pid: str) -> dict[str, Any]:
    if not plugins.VALID_ID.fullmatch(pid):
        raise ValueError(f"Invalid plugin ID: {pid!r}")
    p = plugins.get_plugin(pid)
    if p is None:
        raise FileNotFoundError(f"plugin not found: {pid}")
    if p.get("builtin"):
        raise ValueError("Built-in plugins cannot be removed; disable them instead")
    raw_dir = str(p.get("_dir") or "")
    if not raw_dir:
        raise ValueError(f"Plugin has no directory: {pid}")
    pdir = Path(raw_dir)
    valid_parents = {os.path.normcase(str(r.resolve())) for r in plugins.plugin_roots() if r.exists()}
    if os.path.normcase(str(pdir.parent.resolve())) not in valid_parents:
        raise ValueError(f"Plugin path is outside plugin roots: {pdir}")
    await plugin_runtime.stop_plugin(pid, clear_cache=True)
    was_link = plugins.is_link(pdir)
    if pdir.is_symlink():
        pdir.unlink()
    elif hasattr(pdir, "is_junction") and pdir.is_junction():
        os.rmdir(pdir)
    else:
        await asyncio.to_thread(_rmtree_readonly, pdir)
    plugins.LOCAL_DISABLED.pop((str(config.DATA), pid), None)
    plugins.invalidate_cache()
    return {"removed": pid, "wasLink": was_link}
