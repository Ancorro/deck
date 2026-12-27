import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

from ..agents import agent_programs
from ..core import config, settings, store
from . import code

GIT_TIMEOUT = 30
NET_TIMEOUT = 60
MAX_CHECKPOINTS = 50
CHECKPOINT_REF_RE = re.compile(r"^refs/deck/checkpoints/[A-Za-z0-9_.-]+/\d+$")
_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _git_bin() -> str:
    return shutil.which("git") or "git"


def _git_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", **(extra or {})}


def run_git(cwd: Path, args: list[str], *, timeout: int = GIT_TIMEOUT,
             env: dict[str, str] | None = None, check: bool = False) -> subprocess.CompletedProcess[str]:
    try:
        res = subprocess.run(
            [_git_bin(), "-C", str(cwd), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, timeout=timeout, env=_git_env(env), check=False, **config.OWN_CONSOLE,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"git {args[0]} timed out") from None
    if check and res.returncode != 0:
        msg = (res.stderr or res.stdout or f"git {args[0]} failed ({res.returncode})").strip()
        raise RuntimeError(msg)
    return res


def repo_root(root: str) -> Path | None:
    r = code.check_root(root)
    res = run_git(r, ["rev-parse", "--show-toplevel"])
    if res.returncode != 0 or not res.stdout.strip():
        return None
    return code.native(res.stdout.strip()).resolve()


def require_repo(root: str) -> Path:
    top = repo_root(root)
    if top is None:
        raise ValueError("not a Git repository")
    return top


def _safe_repo_entry(top: Path, rel: str) -> Path:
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
    return target.is_symlink() or store.is_junction(target)


def _remove_untracked_entry(target: Path) -> None:
    if store.is_junction(target):
        target.rmdir()
    elif target.is_symlink() or not target.is_dir():
        target.unlink(missing_ok=True)
    else:
        shutil.rmtree(target)


def _rel_in_repo(root: str, top: Path, rel: str) -> str:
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


def _parse_branch_header(branch: dict[str, Any], tok: str) -> None:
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
            return


def _parse_porcelain_entry(tok: str, orig: str) -> dict[str, Any] | None:
    entry: dict[str, Any] | None = None
    match tok[0]:
        case "?":
            entry = {"path": tok[2:], "index": "?", "worktree": "?", "status": "untracked",
                     "staged": False, "unstaged": True, "untracked": True}
        case "1":
            parts = tok.split(" ", 8)
            if len(parts) >= 9:
                idx, wt = parts[1][0], parts[1][1]
                entry = {"path": parts[8], "index": idx, "worktree": wt, "status": _xy_label(idx, wt),
                         "staged": idx != ".", "unstaged": wt != ".", "untracked": False}
        case "2":
            parts = tok.split(" ", 9)
            if len(parts) >= 10:
                idx, wt = parts[1][0], parts[1][1]
                entry = {"path": parts[9], "orig_path": orig, "index": idx, "worktree": wt, "status": _xy_label(idx, wt),
                         "staged": idx != ".", "unstaged": wt != ".", "untracked": False}
        case "u":
            parts = tok.split(" ", 10)
            if len(parts) >= 11:
                entry = {"path": parts[10], "index": parts[1][0], "worktree": parts[1][1], "status": "conflict",
                         "staged": False, "unstaged": True, "untracked": False, "conflict": True}
        case _:
            pass
    return entry


def _parse_porcelain_v2_z(raw: str) -> dict[str, Any]:
    tokens = raw.split("\0")
    branch: dict[str, Any] = {"head": "", "oid": "", "upstream": "", "ahead": 0, "behind": 0}
    files: list[dict[str, Any]] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if not tok:
            continue
        if tok.startswith("# "):
            _parse_branch_header(branch, tok)
            continue
        orig = tokens[i] if tok[0] == "2" and i < len(tokens) else ""
        if tok[0] == "2":
            i += 1
        if (entry := _parse_porcelain_entry(tok, orig)) is not None:
            files.append(entry)
    return {"branch": branch, "files": files}


def _xy_label(idx: str, wt: str) -> str:
    code_ch = wt if wt != "." else idx
    labels = {"M": "modified", "A": "added", "D": "deleted", "R": "renamed", "C": "copied", "T": "typechange"}
    return labels.get(code_ch, "changed")


def origin_url(top: Path) -> str:
    res = run_git(top, ["remote", "get-url", "origin"])
    return res.stdout.strip() if res.returncode == 0 else ""


def _is_public_hint(url: str, top: Path) -> bool:
    return bool(re.search(r"-public(?:\.git)?$", url, re.I) or top.name.lower().endswith("-public"))


def _remote_visibility(top: Path) -> str:
    url = origin_url(top)
    if gh := agent_programs.find_binary("gh"):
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
    return "PUBLIC" if _is_public_hint(url, top) else ""


def repo_info(root: str) -> dict[str, Any]:
    top = repo_root(root)
    if top is None:
        return {"is_repo": False, "root": code.check_root(root).resolve().as_posix()}
    res = run_git(top, ["status", "--porcelain=v2", "--branch", "-z"], check=True)
    parsed = _parse_porcelain_v2_z(res.stdout)
    url = origin_url(top)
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
        "public_hint": _is_public_hint(url, top),
        "worktree": (top / ".git").is_file(),
        "files": parsed["files"],
        "has_gh": bool(agent_programs.find_binary("gh")),
    }


def _git_show_text(top: Path, spec: str) -> tuple[str, bool]:
    try:
        res = subprocess.run(
            [_git_bin(), "-C", str(top), "show", spec],
            capture_output=True, stdin=subprocess.DEVNULL, timeout=GIT_TIMEOUT, check=False,
            env=_git_env(), **config.OWN_CONSOLE,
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


def _diff_base(top: Path, rel_posix: str, *, staged: bool, base_ref: str, editable: bool,
               base_text: str, text: str, patch: str, deleted: bool) -> dict[str, Any]:
    return {
        "root": top.as_posix(), "path": rel_posix, "staged": staged, "base_ref": base_ref,
        "editable": editable, "base_text": base_text, "text": text, "patch": patch, "deleted": deleted,
    }


def file_diff(root: str, rel: str, *, staged: bool = False) -> dict[str, Any]:
    top, rel_posix = _repo_for_file(root, rel)
    p = top / rel_posix
    head_text, in_head = _git_show_text(top, f"HEAD:{rel_posix}")
    idx_text, in_index = _git_show_text(top, f":0:{rel_posix}")

    if staged:
        patch = run_git(top, ["diff", "--cached", "--", rel_posix]).stdout
        return _diff_base(top, rel_posix, staged=True, base_ref="HEAD" if in_head else "empty", editable=False,
                          base_text=head_text, text=idx_text, patch=patch, deleted=not in_index)

    if p.is_file():
        cur = code.read(top.as_posix(), rel_posix)
        cur_text = cur.get("text", "")
        is_text = not cur.get("binary") and not cur.get("big")
        if (not in_index) or (is_text and cur_text == idx_text):
            base_text = head_text
            base_ref = "HEAD" if in_head else "empty"
            diff_args = ["diff", "--cached", "--", rel_posix] if in_index else ["diff", "--", rel_posix]
            patch_res = run_git(top, diff_args)
        else:
            base_text, base_ref = idx_text, "index"
            patch_res = run_git(top, ["diff", "--", rel_posix])
        return {
            **_diff_base(top, rel_posix, staged=False, base_ref=base_ref, editable=is_text,
                         base_text=base_text, text=cur_text, patch=patch_res.stdout, deleted=False),
            "version": cur.get("version"), "eol": cur.get("eol", "lf"), "bom": bool(cur.get("bom")),
            "mtime": cur.get("mtime"), "size": cur.get("size"), "binary": bool(cur.get("binary")),
            "big": bool(cur.get("big")),
        }
    base_text = idx_text if in_index else head_text
    base_ref = "index" if in_index else ("HEAD" if in_head else "empty")
    patch_res = run_git(top, ["diff", "--", rel_posix]) if in_index else run_git(top, ["diff", "--cached", "--", rel_posix])
    return _diff_base(top, rel_posix, staged=False, base_ref=base_ref, editable=False,
                      base_text=base_text, text="", patch=patch_res.stdout, deleted=True)


def _clean_paths(root: str, top: Path, paths: list[str] | None) -> list[str]:
    clean = [_rel_in_repo(root, top, p) for p in (paths or []) if str(p).strip()]
    if not clean:
        raise ValueError("no files specified")
    return clean


def stage(root: str, paths: list[str] | None = None, *, all_: bool = False) -> dict[str, Any]:
    top = require_repo(root)
    if all_:
        run_git(top, ["add", "-A"], check=True)
    else:
        run_git(top, ["add", "--", *_clean_paths(root, top, paths)], check=True)
    return repo_info(top.as_posix())


def unstage(root: str, paths: list[str] | None = None, *, all_: bool = False) -> dict[str, Any]:
    top = require_repo(root)
    has_head = run_git(top, ["rev-parse", "--verify", "HEAD"]).returncode == 0
    if all_:
        args = ["reset", "-q", "HEAD"] if has_head else ["rm", "-r", "--cached", "-q", "--ignore-unmatch", "."]
    else:
        clean = _clean_paths(root, top, paths)
        args = (["reset", "-q", "HEAD", "--", *clean] if has_head
                else ["rm", "--cached", "-q", "--ignore-unmatch", "--", *clean])
    run_git(top, args, check=True)
    return repo_info(top.as_posix())


def discard(root: str, paths: list[str]) -> dict[str, Any]:
    top = require_repo(root)
    clean = _clean_paths(root, top, paths)
    tracked = set(run_git(top, ["ls-files", "-z", "--", *clean], check=True).stdout.split("\0"))
    to_restore = [p for p in clean if p in tracked]
    if to_restore:
        run_git(top, ["checkout", "--", *to_restore], check=True)
    for rel in clean:
        if rel not in tracked:
            _remove_untracked_entry(_safe_repo_entry(top, rel))
    return repo_info(top.as_posix())


def commit(root: str, message: str, *, stage_all: bool = False) -> dict[str, Any]:
    top = require_repo(root)
    msg = str(message or "").strip()
    if not msg:
        raise ValueError("commit message required")
    if stage_all:
        run_git(top, ["add", "-A"], check=True)
    res = run_git(top, ["commit", "-m", msg], check=True)
    oid = run_git(top, ["rev-parse", "--short", "HEAD"]).stdout.strip()
    return {"oid": oid, "output": (res.stdout or "").strip(), "status": repo_info(top.as_posix())}


def pull(root: str) -> dict[str, Any]:
    top = require_repo(root)
    res = run_git(top, ["pull", "--ff-only"], timeout=NET_TIMEOUT, check=True)
    return {"output": (res.stdout or res.stderr or "Up to date.").strip(), "status": repo_info(top.as_posix())}


def push(root: str, *, set_upstream: bool = False, confirm_public: bool = False) -> dict[str, Any]:
    top = require_repo(root)
    if not confirm_public and _remote_visibility(top) == "PUBLIC":
        url = origin_url(top)
        return {"needs_confirm": True, "visibility": "PUBLIC", "remote": url,
                "message": f"Remote {url or top.name} is public. Confirm push?"}
    info = repo_info(top.as_posix())
    args = ["push"]
    if (set_upstream or not info.get("upstream")) and info.get("branch") and info["branch"] != "(detached)":
        args = ["push", "-u", "origin", info["branch"]]
    res = run_git(top, args, timeout=NET_TIMEOUT, check=True)
    return {"output": (res.stdout or res.stderr or "Pushed.").strip(), "status": repo_info(top.as_posix())}


def create_pr(root: str, title: str, body: str = "", *, base: str = "", draft: bool = False) -> dict[str, Any]:
    top = require_repo(root)
    title = str(title or "").strip()
    if not title:
        raise ValueError("pull request title required")
    gh = agent_programs.find_binary("gh")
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


def safe_slug(text: str, fallback: str = "session") -> str:
    s = _SAFE_SEGMENT_RE.sub("-", str(text or "").strip().lower()).strip("-.")[:40]
    return s or fallback


def create_worktree(cwd: str, session_hint: str = "") -> dict[str, Any]:
    top = require_repo(cwd)
    if run_git(top, ["rev-parse", "--verify", "HEAD"]).returncode != 0:
        raise RuntimeError("repository has no commits yet; cannot create a worktree")
    stamp = time.strftime("%m%d-%H%M%S")
    slug = f"{safe_slug(session_hint, 'chat')}-{stamp}"
    branch = f"deck/{slug}"
    wt_base = top.parent / ".deck-worktrees" / top.name
    wt_base.mkdir(parents=True, exist_ok=True)
    wt_path = wt_base / slug
    run_git(top, ["worktree", "add", "-b", branch, str(wt_path), "HEAD"], check=True)
    return {"path": wt_path.resolve().as_posix(), "branch": branch, "repo": top.as_posix()}


def _safe_session_ref(session: str) -> str:
    return _SAFE_SEGMENT_RE.sub("-", str(session or "session")).strip("-.")[:80] or "session"


def _next_turn_number(top: Path, safe_session: str) -> int:
    prefix = f"refs/deck/checkpoints/{safe_session}/"
    res = run_git(top, ["for-each-ref", "--format=%(refname)", prefix])
    nums = [int(tail) for line in res.stdout.splitlines() if (tail := line.strip().removeprefix(prefix)).isdigit()]
    return (max(nums) + 1) if nums else 1


@contextmanager
def temp_index(prefix: str) -> Generator[dict[str, str]]:
    fd, tmp_idx = tempfile.mkstemp(prefix=prefix)
    os.close(fd)
    try:
        os.unlink(tmp_idx)
        yield {"GIT_INDEX_FILE": tmp_idx}
    finally:
        try:
            Path(tmp_idx).unlink(missing_ok=True)
        except OSError:
            pass


def create_checkpoint(root: str, session: str, turn: int | None = None, *, label: str = "") -> dict[str, Any] | None:
    top = repo_root(root)
    if top is None:
        return None
    safe = _safe_session_ref(session)
    turn_no = int(turn) if turn is not None and int(turn) > 0 else _next_turn_number(top, safe)
    ref = f"refs/deck/checkpoints/{safe}/{turn_no}"

    with temp_index("deck-git-idx-") as env:
        run_git(top, ["add", "-A"], env=env, check=True)
        tree_oid = run_git(top, ["write-tree"], env=env, check=True).stdout.strip()
        if not tree_oid:
            return None

        prev = list_checkpoints(top.as_posix(), session=session)
        if prev and prev[0]["tree"] == tree_oid and not label:
            return prev[0]

        head_res = run_git(top, ["rev-parse", "--verify", "HEAD"])
        head_oid = head_res.stdout.strip() if head_res.returncode == 0 else ""
        ts = int(time.time())
        meta = json.dumps({"session": session, "turn": turn_no, "ts": ts, "label": label[:120]}, ensure_ascii=False)
        ct_args = ["commit-tree", tree_oid, "-m", meta]
        if head_oid:
            ct_args[2:2] = ["-p", head_oid]
        ct_env = {
            **env,
            "GIT_AUTHOR_NAME": os.environ.get("GIT_AUTHOR_NAME", "Deck"),
            "GIT_AUTHOR_EMAIL": os.environ.get("GIT_AUTHOR_EMAIL", "deck@local"),
            "GIT_COMMITTER_NAME": os.environ.get("GIT_COMMITTER_NAME", "Deck"),
            "GIT_COMMITTER_EMAIL": os.environ.get("GIT_COMMITTER_EMAIL", "deck@local"),
        }
        commit_oid = run_git(top, ct_args, env=ct_env, check=True).stdout.strip()
        run_git(top, ["update-ref", ref, commit_oid], check=True)

        for old in list_checkpoints(top.as_posix(), session=session)[MAX_CHECKPOINTS:]:
            run_git(top, ["update-ref", "-d", old["ref"]])

        return {"ref": ref, "session": safe, "turn": turn_no, "tree": tree_oid, "commit": commit_oid, "ts": ts, "label": label}


def list_checkpoints(root: str, session: str = "") -> list[dict[str, Any]]:
    top = repo_root(root)
    if top is None:
        return []
    prefix = f"refs/deck/checkpoints/{_safe_session_ref(session)}/" if session else "refs/deck/checkpoints/"
    fmt = "%(refname)%00%(objectname)%00%(tree)%00%(creatordate:unix)%00%(subject)"
    res = run_git(top, ["for-each-ref", "--sort=-creatordate", f"--format={fmt}", prefix])
    if res.returncode != 0:
        return []
    out: list[dict[str, Any]] = []
    for line in res.stdout.splitlines():
        parts = line.split("\0")
        if len(parts) < 5:
            continue
        ref, commit_oid, tree_oid, ts_raw, subj = parts[:5]
        if not CHECKPOINT_REF_RE.fullmatch(ref):
            continue
        sess_part, turn_str = ref.removeprefix("refs/deck/checkpoints/").split("/")[:2]
        meta: dict[str, Any] = {}
        try:
            parsed = json.loads(subj)
            if isinstance(parsed, dict):
                meta = cast(dict[str, Any], parsed)
        except ValueError:
            pass
        out.append({
            "ref": ref, "session": str(meta.get("session") or sess_part), "turn": int(turn_str),
            "commit": commit_oid[:12], "tree": tree_oid,
            "ts": int(meta.get("ts") or (int(ts_raw) if ts_raw.isdigit() else 0)),
            "label": str(meta.get("label") or ""),
        })
    out.sort(key=lambda x: (x["ts"], x["turn"]), reverse=True)
    return out


def restore_checkpoint(root: str, ref: str, *, paths: list[str] | None = None) -> dict[str, Any]:
    top = require_repo(root)
    if not CHECKPOINT_REF_RE.fullmatch(str(ref or "")):
        raise ValueError("invalid checkpoint ref")
    if run_git(top, ["rev-parse", "--verify", ref]).returncode != 0:
        raise FileNotFoundError(f"checkpoint not found: {ref}")

    sess_part = ref.removeprefix("refs/deck/checkpoints/").split("/")[0]
    safety = create_checkpoint(top.as_posix(), sess_part, label="pre-restore")

    if paths:
        run_git(top, ["checkout", ref, "--", *_clean_paths(root, top, paths)], check=True)
    else:
        raw_tree = run_git(top, ["ls-tree", "-r", "--name-only", "-z", ref], check=True).stdout
        snap_files = {f for f in raw_tree.split("\0") if f}
        with temp_index("deck-git-restore-") as env:
            run_git(top, ["add", "-A"], env=env, check=True)
            cur_files = {f for f in run_git(top, ["ls-files", "-z"], env=env, check=True).stdout.split("\0") if f}
            for extra in sorted(cur_files - snap_files, reverse=True):
                target = _safe_repo_entry(top, extra)
                if _is_link_entry(target):
                    _remove_untracked_entry(target)
                elif target.is_file():
                    target.unlink(missing_ok=True)
            run_git(top, ["read-tree", ref], env=env, check=True)
            run_git(top, ["checkout-index", "-a", "-f"], env=env, check=True)
    return {"restored": ref, "safety": safety, "status": repo_info(top.as_posix())}


def maybe_checkpoint_cwd(cwd: str, session: str, turn: int | None = None) -> dict[str, Any] | None:
    try:
        if not settings.load_settings().get("git_checkpoints"):
            return None
        return create_checkpoint(cwd, session, turn)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return None
