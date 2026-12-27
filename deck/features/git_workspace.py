"""Standard Git-backed remote workspaces: list repos/branches, bundle local changes, and prepare isolated worktrees."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, cast

import aiohttp

from ..agents import agent_programs
from ..core import auth, config, folders
from ..hosts import host_list, linked_hosts
from . import git

CLONE_TIMEOUT = 120
BRANCH_TIMEOUT = 15
GH_TIMEOUT = 10
MAX_BUNDLE_BYTES = 24 * 1024 * 1024
_GH_CACHE_TTL = 60.0
_DENY_DIRS = {"private", ".venv", "node_modules"}
_DENY_FILES = {"secrets.enc.yaml", ".env"}
_DENY_SUFFIXES = {".pem", ".key", ".p12"}
_GH_SHORT_RE = re.compile(r"^([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)$")
_GH_SSH_RE = re.compile(r"^(?:ssh://)?git@github\.com[:/]([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?$")
_HTTPS_URL_RE = re.compile(r"^https?://[^/\s]+/[^\s]+$")
_SSH_URL_RE = re.compile(r"^(?:ssh://[^\s/]+/|git@[A-Za-z0-9._-]+:)[^\s]+$")
_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_BAD_BRANCH_RE = re.compile(r"[\s\x00-\x1f\x7f~^:?*\[\\]|\.\.|@\{|//")
_BUNDLE_REF_RE = re.compile(r"^refs/deck/sync-tmp/[0-9a-f]{12}$")
_OID_RE = re.compile(r"^[0-9a-f]{40}$")

_gh_lock = threading.Lock()
_gh_cache: tuple[float, list[dict[str, Any]]] = (0.0, [])


def _extract_repo_name(url: str) -> str:
    tail = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    name = tail.removesuffix(".git")
    if not name or name in (".", "..") or not _REPO_NAME_RE.fullmatch(name):
        raise ValueError(f"invalid repository name in {url!r}")
    return name


def normalize_repo_url(raw: str) -> tuple[str, str]:
    """Normalize a Git repository reference to a clone URL and safe directory name."""
    s = str(raw or "").strip()
    if not s or s.startswith("-") or re.search(r"[\s\x00-\x1f\x7f]", s):
        raise ValueError(f"invalid repository reference: {raw!r}")
    low = s.lower()
    if low.startswith(("file:", "ext:")):
        raise ValueError("local file:// and ext:: repository URLs are not allowed")
    if m := _GH_SHORT_RE.fullmatch(s):
        owner, repo = m[1], m[2].removesuffix(".git")
        if owner in (".", "..") or repo in (".", ".."):
            raise ValueError(f"invalid repository reference: {raw!r}")
        return f"https://github.com/{owner}/{repo}.git", repo
    if m := _GH_SSH_RE.fullmatch(s):
        return f"https://github.com/{m[1]}/{m[2]}.git", m[2]
    if _HTTPS_URL_RE.fullmatch(s) or _SSH_URL_RE.fullmatch(s):
        return s, _extract_repo_name(s)
    raise ValueError(f"unsupported repository URL: {raw!r}")


def validate_branch(branch: str) -> str:
    """Validate a Git branch name (or return empty string if omitted)."""
    b = str(branch or "").strip()
    if not b:
        return ""
    if b.startswith(("-", "/", ".")) or b.endswith(("/", ".", ".lock")) or _BAD_BRANCH_RE.search(b):
        raise ValueError(f"invalid branch name: {branch!r}")
    return b


def _read_text(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _resolve_git_dirs(repo_path: Path) -> tuple[Path, Path] | None:
    dot_git = repo_path / ".git"
    if dot_git.is_dir():
        return dot_git, dot_git
    if not dot_git.is_file():
        return None
    line = _read_text(dot_git)
    if not line.startswith("gitdir:"):
        return None
    gd_raw = line.split(":", 1)[1].strip()
    gitdir = Path(gd_raw) if os.path.isabs(gd_raw) else (repo_path / gd_raw)
    gitdir = gitdir.resolve()
    if not gitdir.is_dir():
        return None
    common_file = gitdir / "commondir"
    if common_file.is_file():
        cd_raw = _read_text(common_file)
        commondir = Path(cd_raw) if os.path.isabs(cd_raw) else (gitdir / cd_raw)
        return gitdir, commondir.resolve()
    return gitdir, gitdir


def _parse_origin_from_config(cfg_path: Path) -> str:
    in_origin = False
    try:
        lines = cfg_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    for raw in lines:
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            in_origin = line.lower() == '[remote "origin"]'
            continue
        if in_origin and line.lower().startswith("url"):
            parts = line.split("=", 1)
            if len(parts) == 2 and parts[0].strip().lower() == "url":
                return parts[1].strip()
    return ""


def _fast_repo_meta(path: Path) -> dict[str, Any] | None:
    """Read branch and origin URL from .git files without spawning a git subprocess."""
    dirs = _resolve_git_dirs(path)
    if dirs is None:
        return None
    gitdir, commondir = dirs
    head = _read_text(gitdir / "HEAD")
    branch = head.removeprefix("ref: refs/heads/") if head.startswith("ref: refs/heads/") else ""
    raw_url = _parse_origin_from_config(commondir / "config")
    remote = raw_url
    if raw_url:
        try:
            remote, _ = normalize_repo_url(raw_url)
        except ValueError:
            remote = raw_url
    return {
        "name": path.name,
        "root": config.shorten_home(path.as_posix()),
        "remote": remote,
        "branch": branch,
        "host": config.HOST_NAME,
        "worktree": (path / ".git").is_file(),
    }


def _github_repos() -> list[dict[str, Any]]:
    global _gh_cache
    now = time.monotonic()
    with _gh_lock:
        if _gh_cache[0] and now - _gh_cache[0] < _GH_CACHE_TTL:
            return list(_gh_cache[1])
    gh = agent_programs.find_binary("gh")
    if not gh:
        return []
    try:
        res = subprocess.run(
            [gh, "repo", "list", "--limit", "40", "--json", "nameWithOwner,url,defaultBranchRef,isPrivate,pushedAt"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, timeout=GH_TIMEOUT, check=False, **config.OWN_CONSOLE,
        )
        if res.returncode != 0:
            return []
        rows = json.loads(res.stdout)
        if not isinstance(rows, list):
            return []
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    out: list[dict[str, Any]] = []
    for raw in cast(list[Any], rows):
        if not isinstance(raw, dict):
            continue
        item = cast(dict[str, Any], raw)
        nwo = str(item.get("nameWithOwner") or "").strip()
        if not nwo:
            continue
        dbr = item.get("defaultBranchRef")
        default_branch = str(cast(dict[str, Any], dbr).get("name") or "") if isinstance(dbr, dict) else ""
        url = str(item.get("url") or f"https://github.com/{nwo}")
        out.append({
            "name": nwo,
            "remote": url if url.endswith(".git") else f"{url}.git",
            "branch": default_branch,
            "private": bool(item.get("isPrivate")),
        })
    with _gh_lock:
        _gh_cache = (time.monotonic(), out)
    return list(out)


def _iter_repo_dirs(root: Path) -> list[Path]:
    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name.lower())
    except OSError:
        return []
    out: list[Path] = []
    for e in entries:
        if e.name.startswith(".") or not e.is_dir():
            continue
        if e.name.endswith("-worktrees"):
            try:
                wt_entries = sorted(os.scandir(e.path), key=lambda w: w.name.lower())
            except OSError:
                continue
            out.extend(Path(w.path) for w in wt_entries if not w.name.startswith(".") and w.is_dir())
        else:
            out.append(Path(e.path))
    return out


def list_repos(*, include_github: bool = False) -> dict[str, Any]:
    """List local Git repositories (and optionally GitHub repos via gh CLI)."""
    local: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add_dir(p: Path) -> None:
        try:
            key = os.path.normcase(str(p.resolve()))
        except OSError:
            return
        if key in seen or not p.is_dir():
            return
        if meta := _fast_repo_meta(p):
            seen.add(key)
            local.append(meta)

    for recent in folders.recent_folders():
        add_dir(Path(os.path.expanduser(recent)))
    for root in folders.project_roots():
        for p in _iter_repo_dirs(root):
            add_dir(p)
    return {"host": config.HOST_NAME, "local": local, "github": _github_repos() if include_github else []}


def _local_branches(root: str) -> dict[str, Any]:
    top = git.require_repo(root)
    cur = git.run_git(top, ["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
    default_branch = "" if cur in ("", "HEAD") else cur
    res = git.run_git(
        top, ["for-each-ref", "--sort=-committerdate", "--format=%(refname:short)", "refs/heads", "refs/remotes/origin"],
    )
    branches: list[str] = []
    seen: set[str] = set()
    for line in ([default_branch] if default_branch else []) + res.stdout.splitlines():
        name = line.strip()
        if not name or name in ("HEAD", "origin", "origin/HEAD"):
            continue
        name = name.removeprefix("origin/")
        if name and name not in seen:
            seen.add(name)
            branches.append(name)
    return {"branches": branches[:60], "default": default_branch}


def list_branches(*, repo: str = "", root: str = "") -> dict[str, Any]:
    """List branches for a local repository path or a remote Git URL."""
    if root.strip():
        return _local_branches(root.strip())
    if not repo.strip():
        return {"branches": [], "default": ""}
    url, _ = normalize_repo_url(repo)
    work = Path(config.WORK)
    work.mkdir(parents=True, exist_ok=True)
    res = git.run_git(work, ["ls-remote", "--heads", "--symref", "--", url], timeout=BRANCH_TIMEOUT, check=True)
    default_branch = ""
    branches: list[str] = []
    for line in res.stdout.splitlines():
        if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD"):
            default_branch = line.removeprefix("ref: refs/heads/").removesuffix("\tHEAD")
        elif "\trefs/heads/" in line:
            b = line.split("\trefs/heads/", 1)[1].strip()
            if b:
                branches.append(b)
    if default_branch and default_branch in branches:
        branches = [default_branch, *(b for b in branches if b != default_branch)]
    return {"branches": branches[:60], "default": default_branch}


def _is_denied_path(rel_posix: str) -> bool:
    parts = [p.lower() for p in rel_posix.replace("\\", "/").split("/") if p]
    if not parts:
        return False
    if any(p in _DENY_DIRS for p in parts[:-1]) or parts[-1] in _DENY_DIRS:
        return True
    name = parts[-1]
    return name in _DENY_FILES or name.startswith(".env.") or any(name.endswith(s) for s in _DENY_SUFFIXES)


def _deck_commit_env(base_env: dict[str, str]) -> dict[str, str]:
    return {
        **base_env,
        "GIT_AUTHOR_NAME": os.environ.get("GIT_AUTHOR_NAME", "Deck"),
        "GIT_AUTHOR_EMAIL": os.environ.get("GIT_AUTHOR_EMAIL", "deck@local"),
        "GIT_COMMITTER_NAME": os.environ.get("GIT_COMMITTER_NAME", "Deck"),
        "GIT_COMMITTER_EMAIL": os.environ.get("GIT_COMMITTER_EMAIL", "deck@local"),
    }


def _snapshot_commit(top: Path, head_oid: str) -> str:
    with git.temp_index("deck-ws-idx-") as env:
        git.run_git(top, ["add", "-A"], env=env, check=True)
        tracked = git.run_git(top, ["ls-files", "-z"], env=env, check=True).stdout.split("\0")
        denied = [p for p in tracked if p and _is_denied_path(p)]
        for i in range(0, len(denied), 100):
            git.run_git(top, ["rm", "--cached", "-q", "--ignore-unmatch", "--", *denied[i:i + 100]], env=env, check=True)
        tree_oid = git.run_git(top, ["write-tree"], env=env, check=True).stdout.strip()
        head_tree = git.run_git(top, ["rev-parse", "HEAD^{tree}"]).stdout.strip()
        if not tree_oid or tree_oid == head_tree:
            return head_oid
        return git.run_git(
            top, ["commit-tree", tree_oid, "-p", head_oid, "-m", "Deck workspace sync"],
            env=_deck_commit_env(env), check=True,
        ).stdout.strip()


def _create_temp_bundle(top: Path, ref: str, has_origin: bool) -> bytes:
    if has_origin:
        count_raw = git.run_git(top, ["rev-list", "--count", ref, "--not", "--remotes=origin"], check=True).stdout.strip()
        if count_raw == "0":
            return b""
        args = ["bundle", "create", "", ref, "--not", "--remotes=origin"]
    else:
        args = ["bundle", "create", "", ref]
    fd, tmp_name = tempfile.mkstemp(prefix="deck-ws-", suffix=".bundle")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        args[2] = str(tmp_path)
        git.run_git(top, args, timeout=CLONE_TIMEOUT, check=True)
        size = tmp_path.stat().st_size
        if size > MAX_BUNDLE_BYTES:
            raise ValueError("Local changes exceed 24 MB; push a branch to Git first.")
        return tmp_path.read_bytes()
    finally:
        tmp_path.unlink(missing_ok=True)


def create_bundle(root: str, *, include_uncommitted: bool = False) -> tuple[dict[str, Any], bytes]:
    """Bundle unpushed commits (and optionally safe uncommitted edits) from a local repository."""
    top = git.require_repo(root)
    head_res = git.run_git(top, ["rev-parse", "--verify", "HEAD"])
    if head_res.returncode != 0:
        raise ValueError("repository has no commits yet; commit first before syncing")
    head_oid = head_res.stdout.strip()
    cur_branch = git.run_git(top, ["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
    branch = "" if cur_branch in ("", "HEAD") else cur_branch
    raw_origin = git.origin_url(top)
    normalized_origin = ""
    if raw_origin:
        try:
            normalized_origin, _ = normalize_repo_url(raw_origin)
        except ValueError:
            normalized_origin = ""
    snap_oid = _snapshot_commit(top, head_oid) if include_uncommitted else head_oid
    ref = f"refs/deck/sync-tmp/{secrets.token_hex(6)}"
    git.run_git(top, ["update-ref", ref, snap_oid], check=True)
    try:
        bundle_bytes = _create_temp_bundle(top, ref, bool(normalized_origin))
    finally:
        git.run_git(top, ["update-ref", "-d", ref])
    meta: dict[str, Any] = {
        "repo_name": top.name,
        "repo": normalized_origin,
        "branch": branch,
        "head": snap_oid,
        "ref": ref,
        "has_bundle": bool(bundle_bytes),
    }
    return meta, bundle_bytes


def _origin_key(url: str) -> str:
    try:
        norm, _ = normalize_repo_url(url)
    except ValueError:
        norm = url.strip()
    norm = norm.rstrip("/")
    if norm.lower().endswith(".git"):
        norm = norm[:-4]
    return norm.lower()


def _same_origin(base: Path, want_url: str) -> bool:
    if not (base / ".git").exists():
        return False
    existing = git.origin_url(base)
    if not want_url:
        return not existing
    return bool(existing) and _origin_key(existing) == _origin_key(want_url)


def _pick_base_dir(repo_name: str, url: str) -> Path:
    work = Path(config.WORK)
    work.mkdir(parents=True, exist_ok=True)
    first = work / repo_name
    if not first.exists() or _same_origin(first, url):
        return first
    second = work / "repos" / repo_name
    if not second.exists() or _same_origin(second, url):
        return second
    suffix = hashlib.sha256((url or repo_name).encode("utf-8")).hexdigest()[:8]
    return work / "repos" / f"{repo_name}-{suffix}"


def _validate_oid(head: str) -> str:
    clean = str(head or "").strip().lower()
    if clean and not _OID_RE.fullmatch(clean):
        raise ValueError(f"invalid commit hash: {head!r}")
    return clean


def _default_origin_ref(base: Path) -> tuple[str, str]:
    sym = git.run_git(base, ["symbolic-ref", "-q", "refs/remotes/origin/HEAD"]).stdout.strip()
    if sym.startswith("refs/remotes/origin/"):
        return sym, sym.removeprefix("refs/remotes/origin/")
    for cand in ("main", "master"):
        if git.run_git(base, ["rev-parse", "--verify", f"refs/remotes/origin/{cand}"]).returncode == 0:
            return f"refs/remotes/origin/{cand}", cand
    return "HEAD", "HEAD"


def _resolve_start_ref(base: Path, url: str, branch: str, sync_ref: str, bundle_head: str) -> tuple[str, str]:
    if sync_ref:
        return sync_ref, branch or "HEAD"
    if bundle_head:
        if git.run_git(base, ["rev-parse", "--verify", f"{bundle_head}^{{commit}}"]).returncode != 0:
            raise RuntimeError(f"commit {bundle_head[:12]} was not found on origin; push the branch first")
        return bundle_head, branch or "HEAD"
    if branch:
        ref = f"refs/remotes/origin/{branch}"
        if url and git.run_git(base, ["rev-parse", "--verify", ref]).returncode != 0:
            git.run_git(base, ["fetch", "origin", f"refs/heads/{branch}:{ref}"], timeout=CLONE_TIMEOUT, check=True)
        if git.run_git(base, ["rev-parse", "--verify", ref]).returncode == 0:
            return ref, branch
        return branch, branch
    return _default_origin_ref(base)


def _fetch_bundle_ref(base: Path, bundle_bytes: bytes, bundle_ref: str, sync_ref: str) -> None:
    if not _BUNDLE_REF_RE.fullmatch(bundle_ref):
        raise ValueError("invalid workspace bundle ref")
    fd, tmp_name = tempfile.mkstemp(prefix="deck-ws-in-", suffix=".bundle")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_bytes(bundle_bytes)
        git.run_git(base, ["fetch", "--", str(tmp_path), f"+{bundle_ref}:{sync_ref}"], timeout=CLONE_TIMEOUT, check=True)
    finally:
        tmp_path.unlink(missing_ok=True)


def _ensure_base_repo(base: Path, url: str) -> None:
    if url:
        if not (base / ".git").exists():
            base.parent.mkdir(parents=True, exist_ok=True)
            git.run_git(base.parent, ["clone", "--origin", "origin", "--", url, str(base)], timeout=CLONE_TIMEOUT, check=True)
        else:
            git.run_git(base, ["fetch", "--prune", "origin"], timeout=CLONE_TIMEOUT, check=True)
    elif not (base / ".git").exists():
        base.mkdir(parents=True, exist_ok=True)
        git.run_git(base, ["init"], check=True)


def _create_ws_worktree(
    base: Path, start_ref: str, base_branch: str, url: str, session_hint: str, has_sync: bool,
) -> dict[str, Any]:
    slug = f"{git.safe_slug(session_hint or base_branch, 'work')}-{time.strftime('%m%d-%H%M%S')}"
    wt_base = base.parent / ".deck-worktrees" / base.name
    wt_base.mkdir(parents=True, exist_ok=True)
    wt_path = wt_base / slug
    if wt_path.exists():
        slug = f"{slug}-{secrets.token_hex(2)}"
        wt_path = wt_base / slug
    new_branch = f"deck/{slug}"
    git.run_git(base, ["worktree", "add", "-b", new_branch, str(wt_path), start_ref], check=True)
    return {
        "path": wt_path.resolve().as_posix(),
        "repo": base.resolve().as_posix(),
        "branch": new_branch,
        "base_branch": base_branch,
        "remote": url,
        "worktree": True,
        "synced_local": has_sync,
    }


def _checkout_ws_branch(
    base: Path, start_ref: str, base_branch: str, clean_branch: str, url: str, has_sync: bool, bundle_head: str = "",
) -> dict[str, Any]:
    if git.run_git(base, ["status", "--porcelain"]).stdout.strip():
        raise ValueError("Target repository has uncommitted changes; enable a new Git worktree or clean it first")
    target_branch = clean_branch or (base_branch if base_branch != "HEAD" else "main")
    git.run_git(base, ["checkout", "-B", target_branch, start_ref], check=True)
    if url and not has_sync and not bundle_head:
        up = f"refs/remotes/origin/{target_branch}"
        if git.run_git(base, ["rev-parse", "--verify", up]).returncode == 0:
            git.run_git(base, ["branch", f"--set-upstream-to=origin/{target_branch}", target_branch])
    return {
        "path": base.resolve().as_posix(),
        "repo": base.resolve().as_posix(),
        "branch": target_branch,
        "base_branch": base_branch,
        "remote": url,
        "worktree": False,
        "synced_local": has_sync,
    }


def prepare_workspace(
    *,
    repo: str = "",
    branch: str = "",
    worktree: bool = True,
    session_hint: str = "",
    bundle_bytes: bytes = b"",
    bundle_ref: str = "",
    bundle_name: str = "",
    bundle_head: str = "",
) -> dict[str, Any]:
    """Clone/fetch a Git repository (or unpack a bundle) and return an isolated workspace directory."""
    clean_branch = validate_branch(branch)
    clean_head = _validate_oid(bundle_head)
    if repo.strip():
        url, repo_name = normalize_repo_url(repo)
    elif bundle_bytes and bundle_name.strip():
        url, repo_name = "", git.safe_slug(bundle_name, "repo")
    else:
        raise ValueError("repository URL or local bundle is required")

    base = _pick_base_dir(repo_name, url)
    _ensure_base_repo(base, url)
    sync_ref = ""
    try:
        if bundle_bytes:
            sync_ref = f"refs/deck/sync-in/{secrets.token_hex(6)}"
            _fetch_bundle_ref(base, bundle_bytes, bundle_ref, sync_ref)
        start_ref, base_branch = _resolve_start_ref(base, url, clean_branch, sync_ref, clean_head)
        if worktree:
            return _create_ws_worktree(base, start_ref, base_branch, url, session_hint, bool(sync_ref))
        return _checkout_ws_branch(base, start_ref, base_branch, clean_branch, url, bool(sync_ref), clean_head)
    finally:
        if sync_ref:
            git.run_git(base, ["update-ref", "-d", sync_ref])


def decode_workspace_meta(header_value: str) -> dict[str, Any]:
    try:
        raw = base64.b64decode(header_value.encode("ascii"), validate=True)
        parsed = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError(f"invalid workspace metadata header: {e}") from e
    if not isinstance(parsed, dict):
        raise ValueError("workspace metadata must be a JSON object")
    return cast(dict[str, Any], parsed)


def _check_sync_branch(cur_branch: str, want_branch: str) -> None:
    if want_branch and want_branch != cur_branch:
        if cur_branch:
            raise ValueError(
                f"local repository is on branch {cur_branch!r}, not {want_branch!r}; "
                "switch branches or uncheck local sync"
            )
        raise ValueError(
            f"local repository is detached at HEAD, not on branch {want_branch!r}; "
            f"check out {want_branch!r} or uncheck local sync"
        )


async def _post_workspace(
    peer: dict[str, Any], target_host: str, headers: dict[str, str], bundle_bytes: bytes,
) -> dict[str, Any]:
    async with (
        aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(resolver=linked_hosts.SafePeerResolver()),
            timeout=aiohttp.ClientTimeout(total=150),
            cookie_jar=aiohttp.DummyCookieJar(),
            trace_configs=[linked_hosts.no_redirect_trace()],
        ) as s,
        s.post(host_list.peer_url(peer, "/api/git/workspace/receive"), data=bundle_bytes, headers=headers,
               allow_redirects=False) as r,
    ):
        raw_text = await r.text()
        try:
            parsed = json.loads(raw_text)
        except ValueError:
            parsed = None
        res = cast(dict[str, Any], parsed) if isinstance(parsed, dict) else {}
        if r.status == 404:
            raise ValueError(f"{target_host}'s Deck is too old for Git workspaces: update it first")
        if r.status != 200:
            detail = str(res.get("error") or raw_text.strip()[:200] or r.status)
            raise ValueError(f"{target_host}: {detail}")
        if not isinstance(parsed, dict):
            raise ValueError(f"{target_host}: unexpected non-JSON response")
        return res


async def send_workspace(
    root: str,
    target_host: str,
    *,
    branch: str = "",
    worktree: bool = True,
    include_uncommitted: bool = False,
    session_hint: str = "",
) -> dict[str, Any]:
    """Bundle a local repository (and optional uncommitted changes) and prepare it on target_host."""
    want_branch = validate_branch(branch)
    hosts_info = await asyncio.to_thread(host_list.hosts)
    peer = next((h for h in hosts_info["hosts"] if h["name"] == target_host), None)
    if target_host == config.HOST_NAME or (peer and peer.get("current")):
        top = await asyncio.to_thread(git.require_repo, root)
        cur = (await asyncio.to_thread(git.run_git, top, ["rev-parse", "--abbrev-ref", "HEAD"])).stdout.strip()
        cur_branch = "" if cur in ("", "HEAD") else cur
        _check_sync_branch(cur_branch, want_branch)
        if worktree:
            wt = await asyncio.to_thread(git.create_worktree, root, session_hint or "work")
            return {**wt, "base_branch": want_branch, "worktree": True, "synced_local": False}
        return {"path": top.as_posix(), "repo": top.as_posix(), "branch": cur_branch, "base_branch": want_branch,
                "remote": "", "worktree": False, "synced_local": False}
    if not peer:
        raise ValueError(f"No Deck host named {target_host}")
    if not await asyncio.to_thread(auth.host_key):
        raise ValueError("This host has no host key")
    meta, bundle_bytes = await asyncio.to_thread(create_bundle, root, include_uncommitted=include_uncommitted)
    _check_sync_branch(meta["branch"], want_branch)
    payload_meta = {**meta, "branch": want_branch or meta["branch"], "worktree": worktree, "session_hint": session_hint}
    encoded = base64.b64encode(json.dumps(payload_meta).encode("utf-8")).decode("ascii")
    headers = {**auth.host_headers(), "Content-Type": "application/octet-stream", "X-Deck-Workspace-Meta": encoded}
    try:
        return await _post_workspace(peer, target_host, headers, bundle_bytes)
    except (TimeoutError, aiohttp.ClientError, OSError) as e:
        raise ValueError(f"Couldn't reach {target_host} ({e.__class__.__name__}): is it online?") from e
