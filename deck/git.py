"""Git integration for Deck's Code view, opt-in session worktrees, and turn-end checkpoint refs.

All file paths are checked with deck.code.check_root / deck.code.under so operations stay inside the target
repository and never pass raw user strings as git options (every pathspec follows "--")."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import agents, code, config

GIT_TIMEOUT = 30
NET_TIMEOUT = 60
MAX_CHECKPOINTS = 50
CHECKPOINT_REF_RE = re.compile(r"^refs/deck/checkpoints/[A-Za-z0-9_.-]+/\d+$")
_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _git_bin() -> str:
    return shutil.which("git") or "git"


def _run_git(cwd: Path, args: list[str], *, timeout: int = GIT_TIMEOUT,
             env: dict | None = None, check: bool = False) -> subprocess.CompletedProcess:
    full_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", **(env or {})}
    try:
        res = subprocess.run(
            [_git_bin(), "-C", str(cwd), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, timeout=timeout, env=full_env, check=False, **config.OWN_CONSOLE,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"git {args[0]} timed out") from None
    if check and res.returncode != 0:
        msg = (res.stderr or res.stdout or f"git {args[0]} failed ({res.returncode})").strip()
        raise RuntimeError(msg)
    return res


def repo_root(root: str) -> Path | None:
    """Resolve root and return its Git top-level directory, or None if not inside a Git repository."""
    r = code.check_root(root)
    res = _run_git(r, ["rev-parse", "--show-toplevel"])
    if res.returncode != 0 or not res.stdout.strip():
        return None
    return code.native(res.stdout.strip()).resolve()


def _require_repo(root: str) -> Path:
    top = repo_root(root)
    if top is None:
        raise ValueError("not a Git repository")
    return top


def _safe_repo_entry(top: Path, rel: str) -> Path:
    """Resolve rel's parent under top without resolving the final component (safe for symlinks/junctions)."""
    rel_clean = rel.replace("\\", "/").lstrip("/")
    parts = [part for part in rel_clean.split("/") if part not in ("", ".")]
    if not parts or ".." in parts:
        raise ValueError("that path is outside the repository")
    top_res = top.resolve()
    parent = code.under(top, "/".join(parts[:-1])) if len(parts) > 1 else top_res
    if parent != top_res and not parent.is_relative_to(top_res):
        raise ValueError("that path is outside the repository")
    return parent / parts[-1]


def _is_link_entry(target: Path) -> bool:
    return target.is_symlink() or (hasattr(target, "is_junction") and target.is_junction())


def _remove_untracked_entry(target: Path) -> None:
    if hasattr(target, "is_junction") and target.is_junction():
        target.rmdir()
    elif target.is_symlink() or not target.is_dir():
        target.unlink(missing_ok=True)
    else:
        shutil.rmtree(target)


def _rel_in_repo(root: str, top: Path, rel: str) -> str:
    """Validate rel against root/top and return its repo-relative POSIX path."""
    base = code.check_root(root).resolve()
    rel_clean = rel.replace("\\", "/").lstrip("/")
    if not rel_clean:
        raise ValueError("file path required")
    top_res = top.resolve()
    cand = _safe_repo_entry(top_res, rel_clean)
    if not cand.exists() and not _is_link_entry(cand) and base != top_res and base.is_relative_to(top_res):
        alt = _safe_repo_entry(base, rel_clean)
        if alt.exists() or _is_link_entry(alt):
            cand = alt
    if cand == top_res or not cand.is_relative_to(top_res):
        raise ValueError("that path is outside the repository")
    return cand.relative_to(top_res).as_posix()


def _repo_for_file(root: str, rel: str) -> tuple[Path, str]:
    """Resolve the Git repository for (root, rel), supporting both a repo (or subdir inside one)
    and a parent folder whose child path rel sits inside a nested Git repository."""
    top = repo_root(root)
    if top is not None:
        return top, _rel_in_repo(root, top, rel)
    base = code.check_root(root).resolve()
    rel_clean = rel.replace("\\", "/").lstrip("/")
    if not rel_clean:
        raise ValueError("file path required")
    target = code.under(base, rel_clean)
    probe = target if target.is_dir() else target.parent
    while probe != base and not probe.is_dir():
        probe = probe.parent
    top = repo_root(probe.as_posix())
    if top is None or not target.is_relative_to(top) or not top.is_relative_to(base):
        raise ValueError("not a Git repository")
    return top, target.relative_to(top).as_posix()


def _parse_porcelain_v2_z(raw: str) -> dict:
    """Parse `git status --porcelain=v2 --branch -z` output."""
    tokens = raw.split("\0")
    branch = {"head": "", "oid": "", "upstream": "", "ahead": 0, "behind": 0}
    files: list[dict] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if not tok:
            continue
        if tok.startswith("# "):
            parts = tok[2:].split(" ")
            key = parts[0]
            if key == "branch.oid" and len(parts) > 1:
                branch["oid"] = "" if parts[1] == "(initial)" else parts[1]
            elif key == "branch.head" and len(parts) > 1:
                branch["head"] = parts[1]
            elif key == "branch.upstream" and len(parts) > 1:
                branch["upstream"] = parts[1]
            elif key == "branch.ab" and len(parts) > 2:
                try:
                    branch["ahead"] = int(parts[1].lstrip("+"))
                    branch["behind"] = abs(int(parts[2].lstrip("-")))
                except ValueError:
                    pass
            continue
        kind = tok[0]
        if kind == "?":
            path = tok[2:]
            files.append({"path": path, "index": "?", "worktree": "?", "status": "untracked",
                          "staged": False, "unstaged": True, "untracked": True})
        elif kind == "1":
            # 1 <XY> <sub> <mH> <mI> <mW> <hH> <hI> <path>
            parts = tok.split(" ", 8)
            if len(parts) < 9:
                continue
            xy, path = parts[1], parts[8]
            idx, wt = xy[0], xy[1]
            files.append({
                "path": path, "index": idx, "worktree": wt,
                "status": _xy_label(idx, wt),
                "staged": idx != ".", "unstaged": wt != ".", "untracked": False,
            })
        elif kind == "2":
            # 2 <XY> <sub> <mH> <mI> <mW> <hH> <hI> <X><score> <path>\0<origPath>
            parts = tok.split(" ", 9)
            orig = tokens[i] if i < len(tokens) else ""
            i += 1
            if len(parts) < 10:
                continue
            xy, path = parts[1], parts[9]
            idx, wt = xy[0], xy[1]
            files.append({
                "path": path, "orig_path": orig, "index": idx, "worktree": wt,
                "status": _xy_label(idx, wt),
                "staged": idx != ".", "unstaged": wt != ".", "untracked": False,
            })
        elif kind == "u":
            # u <XY> <sub> <m1> <m2> <m3> <mW> <h1> <h2> <h3> <path>
            parts = tok.split(" ", 10)
            if len(parts) < 11:
                continue
            xy, path = parts[1], parts[10]
            files.append({
                "path": path, "index": xy[0], "worktree": xy[1],
                "status": "conflict", "staged": False, "unstaged": True, "untracked": False, "conflict": True,
            })
    return {"branch": branch, "files": files}


def _xy_label(idx: str, wt: str) -> str:
    code_ch = wt if wt != "." else idx
    labels = {"M": "modified", "A": "added", "D": "deleted", "R": "renamed", "C": "copied", "T": "typechange"}
    return labels.get(code_ch, "changed")


def _origin_url(top: Path) -> str:
    res = _run_git(top, ["remote", "get-url", "origin"])
    return res.stdout.strip() if res.returncode == 0 else ""


def _remote_visibility(top: Path) -> str:
    """Return 'PUBLIC', 'PRIVATE', or '' using gh when available (fast check before pushing)."""
    url = _origin_url(top)
    if gh := agents.find_binary("gh"):
        try:
            res = subprocess.run(
                [gh, "repo", "view", "--json", "visibility"],
                cwd=str(top), capture_output=True, text=True, encoding="utf-8", errors="replace",
                stdin=subprocess.DEVNULL, timeout=8, check=False, **config.OWN_CONSOLE,
            )
            if res.returncode == 0:
                vis = str(json.loads(res.stdout).get("visibility") or "").upper()
                if vis in ("PUBLIC", "PRIVATE", "INTERNAL"):
                    return vis
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    # Heuristic fallback when gh is unavailable or offline: repos named *-public.
    if re.search(r"-public(?:\.git)?$", url, re.I) or top.name.lower().endswith("-public"):
        return "PUBLIC"
    return ""


def repo_info(root: str) -> dict:
    """Repository branch, ahead/behind, remote, and changed files (`git status --porcelain=v2 --branch -z`)."""
    top = repo_root(root)
    if top is None:
        return {"is_repo": False, "root": code.check_root(root).resolve().as_posix()}
    res = _run_git(top, ["status", "--porcelain=v2", "--branch", "-z"], check=True)
    parsed = _parse_porcelain_v2_z(res.stdout)
    url = _origin_url(top)
    # Check if this directory is a linked worktree (.git is a file rather than a directory)
    is_worktree = (top / ".git").is_file()
    return {
        "is_repo": True,
        "root": top.as_posix(),
        "name": top.name,
        "branch": parsed["branch"]["head"],
        "oid": parsed["branch"]["oid"][:12],
        "upstream": parsed["branch"]["upstream"],
        "ahead": parsed["branch"]["ahead"],
        "behind": parsed["branch"]["behind"],
        "remote": url,
        "public_hint": bool(re.search(r"-public(?:\.git)?$", url, re.I) or top.name.lower().endswith("-public")),
        "worktree": is_worktree,
        "files": parsed["files"],
        "has_gh": bool(agents.find_binary("gh")),
    }


def _git_show_text(top: Path, spec: str) -> tuple[str, bool]:
    """Return (text, exists) for a git object spec like HEAD:path or :0:path."""
    try:
        res = subprocess.run(
            [_git_bin(), "-C", str(top), "show", spec],
            capture_output=True, stdin=subprocess.DEVNULL, timeout=GIT_TIMEOUT, check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"},
            **config.OWN_CONSOLE,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("git show timed out") from None
    if res.returncode != 0:
        return "", False
    data = res.stdout
    if len(data) > code.MAX_BYTES or b"\0" in data[:8192]:
        return "", True
    try:
        return data.decode("utf-8").removeprefix("\ufeff").replace("\r\n", "\n"), True
    except UnicodeDecodeError:
        return "", True


def file_diff(root: str, rel: str, *, staged: bool = False) -> dict:
    """Return original + current text (for editable CodeMirror MergeView) and unified patch for one file."""
    top, rel_posix = _repo_for_file(root, rel)
    p = top / rel_posix

    head_text, in_head = _git_show_text(top, f"HEAD:{rel_posix}")
    idx_text, in_index = _git_show_text(top, f":0:{rel_posix}")

    if staged:
        base_text = head_text if in_head else ""
        cur_text = idx_text if in_index else ""
        patch_res = _run_git(top, ["diff", "--cached", "--", rel_posix])
        return {
            "root": top.as_posix(),
            "path": rel_posix,
            "staged": True,
            "base_ref": "HEAD" if in_head else "empty",
            "editable": False,
            "base_text": base_text,
            "text": cur_text,
            "patch": patch_res.stdout,
            "deleted": not in_index,
        }

    # Unstaged / working-tree diff: compare against index when working tree differs from index;
    # when the file is staged with no further unstaged edits (cur == index), compare against HEAD
    # (or "" for staged new files) so the editable diff viewer highlights the file's changes.
    if p.is_file():
        cur = code.read(top.as_posix(), rel_posix)
        cur_text = cur.get("text", "")
        is_text = not cur.get("binary") and not cur.get("big")
        use_head = (not in_index) or (is_text and cur_text == idx_text)
        if use_head:
            base_text = head_text if in_head else ""
            base_ref = "HEAD" if in_head else "empty"
            diff_args = ["diff", "--cached", "--", rel_posix] if in_index else ["diff", "--", rel_posix]
            patch_res = _run_git(top, diff_args)
        else:
            base_text = idx_text
            base_ref = "index"
            patch_res = _run_git(top, ["diff", "--", rel_posix])
        return {
            "root": top.as_posix(),
            "path": rel_posix,
            "staged": False,
            "base_ref": base_ref,
            "editable": is_text,
            "base_text": base_text,
            "text": cur_text,
            "version": cur.get("version"),
            "eol": cur.get("eol", "lf"),
            "bom": bool(cur.get("bom")),
            "mtime": cur.get("mtime"),
            "size": cur.get("size"),
            "binary": bool(cur.get("binary")),
            "big": bool(cur.get("big")),
            "patch": patch_res.stdout,
            "deleted": False,
        }
    base_text = idx_text if in_index else (head_text if in_head else "")
    base_ref = "index" if in_index else ("HEAD" if in_head else "empty")
    patch_res = _run_git(top, ["diff", "--", rel_posix]) if in_index else _run_git(top, ["diff", "--cached", "--", rel_posix])
    return {
        "root": top.as_posix(),
        "path": rel_posix,
        "staged": False,
        "base_ref": base_ref,
        "editable": False,
        "base_text": base_text,
        "text": "",
        "patch": patch_res.stdout,
        "deleted": True,
    }


def stage(root: str, paths: list[str] | None = None, *, all_: bool = False) -> dict:
    top = _require_repo(root)
    if all_:
        _run_git(top, ["add", "-A"], check=True)
    else:
        clean = [_rel_in_repo(root, top, p) for p in (paths or []) if str(p).strip()]
        if not clean:
            raise ValueError("no files specified")
        _run_git(top, ["add", "--", *clean], check=True)
    return repo_info(top.as_posix())


def unstage(root: str, paths: list[str] | None = None, *, all_: bool = False) -> dict:
    top = _require_repo(root)
    has_head = _run_git(top, ["rev-parse", "--verify", "HEAD"]).returncode == 0
    if all_:
        if has_head:
            _run_git(top, ["reset", "-q", "HEAD"], check=True)
        else:
            _run_git(top, ["rm", "-r", "--cached", "-q", "--ignore-unmatch", "."], check=True)
    else:
        clean = [_rel_in_repo(root, top, p) for p in (paths or []) if str(p).strip()]
        if not clean:
            raise ValueError("no files specified")
        if has_head:
            _run_git(top, ["reset", "-q", "HEAD", "--", *clean], check=True)
        else:
            _run_git(top, ["rm", "--cached", "-q", "--ignore-unmatch", "--", *clean], check=True)
    return repo_info(top.as_posix())


def discard(root: str, paths: list[str]) -> dict:
    """Discard working-tree changes for the given paths (untracked files are deleted)."""
    top = _require_repo(root)
    clean = [_rel_in_repo(root, top, p) for p in (paths or []) if str(p).strip()]
    if not clean:
        raise ValueError("no files specified")
    tracked = set(_run_git(top, ["ls-files", "-z", "--", *clean]).stdout.split("\0"))
    to_restore = [p for p in clean if p in tracked]
    to_remove = [p for p in clean if p not in tracked]
    if to_restore:
        _run_git(top, ["checkout", "--", *to_restore], check=True)
    for rel in to_remove:
        target = _safe_repo_entry(top, rel)
        _remove_untracked_entry(target)
    return repo_info(top.as_posix())


def commit(root: str, message: str, *, stage_all: bool = False) -> dict:
    top = _require_repo(root)
    msg = str(message or "").strip()
    if not msg:
        raise ValueError("commit message required")
    if stage_all:
        _run_git(top, ["add", "-A"], check=True)
    res = _run_git(top, ["commit", "-m", msg], check=True)
    oid = _run_git(top, ["rev-parse", "--short", "HEAD"]).stdout.strip()
    return {"oid": oid, "output": (res.stdout or "").strip(), "status": repo_info(top.as_posix())}


def pull(root: str) -> dict:
    top = _require_repo(root)
    res = _run_git(top, ["pull", "--ff-only"], timeout=NET_TIMEOUT, check=True)
    return {"output": (res.stdout or res.stderr or "Up to date.").strip(), "status": repo_info(top.as_posix())}


def push(root: str, *, set_upstream: bool = False, confirm_public: bool = False) -> dict:
    top = _require_repo(root)
    if not confirm_public:
        vis = _remote_visibility(top)
        if vis == "PUBLIC":
            return {
                "needs_confirm": True,
                "visibility": "PUBLIC",
                "remote": _origin_url(top),
                "message": f"Remote {_origin_url(top) or top.name} is public. Confirm push?",
            }
    info = repo_info(top.as_posix())
    args = ["push"]
    if (set_upstream or not info.get("upstream")) and info.get("branch") and info["branch"] != "(detached)":
        args = ["push", "-u", "origin", info["branch"]]
    res = _run_git(top, args, timeout=NET_TIMEOUT, check=True)
    return {"output": (res.stdout or res.stderr or "Pushed.").strip(), "status": repo_info(top.as_posix())}


def create_pr(root: str, title: str, body: str = "", *, base: str = "", draft: bool = False) -> dict:
    top = _require_repo(root)
    title = str(title or "").strip()
    if not title:
        raise ValueError("pull request title required")
    gh = agents.find_binary("gh")
    if not gh:
        raise RuntimeError("gh CLI is not installed on this host")
    cmd = [gh, "pr", "create", "--title", title, "--body", str(body or "")]
    if base.strip():
        cmd += ["--base", base.strip()]
    if draft:
        cmd.append("--draft")
    try:
        res = subprocess.run(
            cmd, cwd=str(top), capture_output=True, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, timeout=NET_TIMEOUT, check=False, **config.OWN_CONSOLE,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("gh pr create timed out") from None
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or f"gh pr create failed ({res.returncode})").strip())
    lines = [line.strip() for line in reversed(res.stdout.splitlines()) if line.strip().startswith("http")]
    url = lines[0] if lines else res.stdout.strip()
    return {"url": url, "output": res.stdout.strip()}


# ---- Phase 3: Opt-in per-session Git worktrees ----

def _safe_slug(text: str, fallback: str = "session") -> str:
    s = _SAFE_SEGMENT_RE.sub("-", str(text or "").strip().lower()).strip("-.")[:40]
    return s or fallback


def create_worktree(cwd: str, session_hint: str = "") -> dict:
    """Create a sibling Git worktree on a fresh deck/<slug> branch from HEAD."""
    top = _require_repo(cwd)
    if _run_git(top, ["rev-parse", "--verify", "HEAD"]).returncode != 0:
        raise RuntimeError("repository has no commits yet; cannot create a worktree")
    stamp = time.strftime("%m%d-%H%M%S")
    slug = f"{_safe_slug(session_hint, 'chat')}-{stamp}"
    branch = f"deck/{slug}"
    wt_base = top.parent / ".deck-worktrees" / top.name
    wt_base.mkdir(parents=True, exist_ok=True)
    wt_path = wt_base / slug
    _run_git(top, ["worktree", "add", "-b", branch, str(wt_path), "HEAD"], check=True)
    return {"path": wt_path.resolve().as_posix(), "branch": branch, "repo": top.as_posix()}


# ---- Phase 4: Turn-end checkpoint snapshots using hidden refs (refs/deck/checkpoints/<session>/<turn>) ----

def _safe_session_ref(session: str) -> str:
    return _SAFE_SEGMENT_RE.sub("-", str(session or "session")).strip("-.")[:80] or "session"


def _next_turn_number(top: Path, safe_session: str) -> int:
    prefix = f"refs/deck/checkpoints/{safe_session}/"
    res = _run_git(top, ["for-each-ref", "--format=%(refname)", prefix])
    nums = []
    for line in res.stdout.splitlines():
        tail = line.strip().removeprefix(prefix)
        if tail.isdigit():
            nums.append(int(tail))
    return (max(nums) + 1) if nums else 1


def create_checkpoint(root: str, session: str, turn: int | None = None, *, label: str = "") -> dict | None:
    """Capture the entire working tree (tracked + untracked non-ignored files) into a hidden Git ref without
    modifying the repository's real index or HEAD."""
    top = repo_root(root)
    if top is None:
        return None
    safe = _safe_session_ref(session)
    turn_no = int(turn) if turn is not None and int(turn) > 0 else _next_turn_number(top, safe)
    ref = f"refs/deck/checkpoints/{safe}/{turn_no}"

    fd, tmp_idx = tempfile.mkstemp(prefix="deck-git-idx-")
    os.close(fd)
    try:
        os.unlink(tmp_idx)  # git requires a non-existent or valid index file
        env = {"GIT_INDEX_FILE": tmp_idx}
        _run_git(top, ["add", "-A"], env=env, check=True)
        tree_oid = _run_git(top, ["write-tree"], env=env, check=True).stdout.strip()
        if not tree_oid:
            return None

        # Skip duplicate snapshot if the previous checkpoint has the identical tree
        prev = list_checkpoints(top.as_posix(), session=session)
        if prev and prev[0]["tree"] == tree_oid and not label:
            return prev[0]

        head_res = _run_git(top, ["rev-parse", "--verify", "HEAD"])
        head_oid = head_res.stdout.strip() if head_res.returncode == 0 else ""
        ts = int(time.time())
        meta = json.dumps({"session": session, "turn": turn_no, "ts": ts, "label": label[:120]}, ensure_ascii=False)
        ct_args = ["commit-tree", tree_oid, "-m", meta]
        if head_oid:
            ct_args[2:2] = ["-p", head_oid]
        # Ensure commit-tree works even if user.name / user.email aren't configured globally
        ct_env = {
            **env,
            "GIT_AUTHOR_NAME": os.environ.get("GIT_AUTHOR_NAME", "Deck"),
            "GIT_AUTHOR_EMAIL": os.environ.get("GIT_AUTHOR_EMAIL", "deck@local"),
            "GIT_COMMITTER_NAME": os.environ.get("GIT_COMMITTER_NAME", "Deck"),
            "GIT_COMMITTER_EMAIL": os.environ.get("GIT_COMMITTER_EMAIL", "deck@local"),
        }
        commit_oid = _run_git(top, ct_args, env=ct_env, check=True).stdout.strip()
        _run_git(top, ["update-ref", ref, commit_oid], check=True)

        # Prune oldest refs beyond MAX_CHECKPOINTS for this session
        all_refs = list_checkpoints(top.as_posix(), session=session)
        for old in all_refs[MAX_CHECKPOINTS:]:
            _run_git(top, ["update-ref", "-d", old["ref"]])

        return {"ref": ref, "session": safe, "turn": turn_no, "tree": tree_oid, "commit": commit_oid, "ts": ts, "label": label}
    finally:
        try:
            Path(tmp_idx).unlink(missing_ok=True)
        except OSError:
            pass


def list_checkpoints(root: str, session: str = "") -> list[dict]:
    """List saved Deck checkpoint refs for a session (or all sessions in the repo), newest first."""
    top = repo_root(root)
    if top is None:
        return []
    prefix = f"refs/deck/checkpoints/{_safe_session_ref(session)}/" if session else "refs/deck/checkpoints/"
    fmt = "%(refname)%00%(objectname)%00%(tree)%00%(creatordate:unix)%00%(subject)"
    res = _run_git(top, ["for-each-ref", "--sort=-creatordate", f"--format={fmt}", prefix])
    if res.returncode != 0:
        return []
    out = []
    for line in res.stdout.splitlines():
        parts = line.split("\0")
        if len(parts) < 5:
            continue
        ref, commit_oid, tree_oid, ts_raw, subj = parts[:5]
        if not CHECKPOINT_REF_RE.fullmatch(ref):
            continue
        tail = ref.removeprefix("refs/deck/checkpoints/").split("/")
        sess_part, turn_str = tail[0], tail[1]
        meta = {}
        try:
            parsed = json.loads(subj)
            if isinstance(parsed, dict):
                meta = parsed
        except ValueError:
            pass
        out.append({
            "ref": ref,
            "session": str(meta.get("session") or sess_part),
            "turn": int(turn_str),
            "commit": commit_oid[:12],
            "tree": tree_oid,
            "ts": int(meta.get("ts") or (int(ts_raw) if ts_raw.isdigit() else 0)),
            "label": str(meta.get("label") or ""),
        })
    out.sort(key=lambda x: (x["ts"], x["turn"]), reverse=True)
    return out


def restore_checkpoint(root: str, ref: str, *, paths: list[str] | None = None) -> dict:
    """Restore working-tree files from a validated hidden Deck checkpoint ref, creating a safety snapshot first."""
    top = _require_repo(root)
    if not CHECKPOINT_REF_RE.fullmatch(str(ref or "")):
        raise ValueError("invalid checkpoint ref")
    if _run_git(top, ["rev-parse", "--verify", ref]).returncode != 0:
        raise FileNotFoundError(f"checkpoint not found: {ref}")

    sess_part = ref.removeprefix("refs/deck/checkpoints/").split("/")[0]
    safety = create_checkpoint(top.as_posix(), sess_part, label="pre-restore")

    if paths:
        clean = [_rel_in_repo(root, top, p) for p in paths if str(p).strip()]
        if not clean:
            raise ValueError("no files specified")
        _run_git(top, ["checkout", ref, "--", *clean], check=True)
    else:
        # Remove non-ignored working-tree files that did not exist in the target snapshot, then restore snapshot files
        # without clobbering the real Git index or HEAD.
        raw_tree = _run_git(top, ["ls-tree", "-r", "--name-only", "-z", ref], check=True).stdout
        snap_files = {f for f in raw_tree.split("\0") if f}
        fd, tmp_idx = tempfile.mkstemp(prefix="deck-git-restore-")
        os.close(fd)
        try:
            os.unlink(tmp_idx)
            env = {"GIT_INDEX_FILE": tmp_idx}
            _run_git(top, ["add", "-A"], env=env, check=True)
            cur_files = set(f for f in _run_git(top, ["ls-files", "-z"], env=env, check=True).stdout.split("\0") if f)
            for extra in sorted(cur_files - snap_files, reverse=True):
                target = _safe_repo_entry(top, extra)
                if _is_link_entry(target):
                    _remove_untracked_entry(target)
                elif target.is_file():
                    target.unlink(missing_ok=True)
            # Checkout every file from the checkpoint tree directly into the working tree via temp index
            _run_git(top, ["read-tree", ref], env=env, check=True)
            _run_git(top, ["checkout-index", "-a", "-f"], env=env, check=True)
        finally:
            try:
                Path(tmp_idx).unlink(missing_ok=True)
            except OSError:
                pass
    return {"restored": ref, "safety": safety, "status": repo_info(top.as_posix())}


def maybe_checkpoint_cwd(cwd: str, session: str, turn: int | None = None) -> dict | None:
    """Best-effort turn-end checkpoint when Settings → General → Advanced → Git turn checkpoints is enabled."""
    from . import settings
    try:
        if not settings.load_settings().get("git_checkpoints"):
            return None
        return create_checkpoint(cwd, session, turn)
    except Exception:
        return None
