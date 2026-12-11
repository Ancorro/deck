"""Skills reader/editor (DATA/skills) and startup pull via infra/bin/fleet-sync.py."""
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from . import buttons, config, plugins, sessions, settings, store

TEXT = {".md", ".txt", ".py", ".sh", ".ps1", ".toml", ".json", ".yml", ".yaml",
        ".tex", ".sty", ".cls", ".bib", ".js", ".html", ".css", ""}
SKIP = {"__pycache__", "node_modules", ".venv", "venv"}
MAX_FILES, MAX_BYTES, PULL_TIMEOUT, PULL_MARK = 60, 2_000_000, 60, "skills-pull.json"
NOTES_PREFIX = "@notes/"
_NOTE_HOST_RE = re.compile(r"^hosts/[^/.][^/]*\.md$")


def skill_names(src: Path) -> list[str]:
    try:
        return sorted(d.name for d in src.iterdir() if (d / "SKILL.md").is_file())
    except OSError:
        return []


def plugin_skill_dirs(pdir: Path) -> list[tuple[str, Path]]:
    """Return [(skill_name, skill_dir)] shipped under a plugin's skills/ folder."""
    sdir = pdir / "skills"
    if not sdir.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    if (sdir / "SKILL.md").is_file():
        found.append((pdir.name, sdir))
    try:
        found.extend((c.name, c) for c in sorted(sdir.iterdir()) if c.is_dir() and (c / "SKILL.md").is_file())
    except OSError:
        pass
    return found


def _git(top: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    try:
        return subprocess.run(["git", "-C", str(top), *args], capture_output=True, text=True,
                              timeout=PULL_TIMEOUT, env=env, encoding="utf-8", errors="replace", **config.OWN_CONSOLE)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(args, 124, "", str(e))


def _launch_resolver(top: Path, why: str) -> str:
    text = (f"Deck could not pull the skills repo {top.as_posix()} when the PC app opened. git said:\n{why}\n\n"
            f"Pull it (git -C {top.as_posix()} pull --no-rebase) and resolve any conflicts so both sides' changes stay. "
            "Keep uncommitted edits (the shelf's reader edits skill files in place): commit them, never reset, stash "
            "or clean them away. Commit the merge, push, then say in one line what you merged.")
    return sessions.start_run(buttons.new_agent_button("claude", text, str(top), bool(settings.settings()["yolo"])))


def _record_conflict(top: Path, why: str, launch: Callable[[Path, str], str] | None) -> str:
    name = (launch or _launch_resolver)(top, why)
    store.write_json(config.DATA / PULL_MARK, {"session": name}, indent=None, trailing_newline=False)
    return f"skills pull: could not merge; session {name} is resolving it"


def _pull_via_fleet_sync(top: Path, sync_py: Path, launch: Callable[[Path, str], str] | None) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    try:
        res = subprocess.run([sys.executable, str(sync_py), "--no-auth", "--json"], capture_output=True, text=True,
                             timeout=PULL_TIMEOUT, env=env, encoding="utf-8", errors="replace", **config.OWN_CONSOLE)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"skills pull: fleet-sync failed: {e}"
    out = (res.stdout or res.stderr).strip()
    if res.returncode == 0:
        return "skills pull: synced"
    if "conflict" in out.lower() or "merge" in out.lower():
        return _record_conflict(top, out[-1500:], launch)
    return f"skills pull: fleet-sync failed: {(out.splitlines() or ['?'])[-1]}"


def _pull_git_merge(top: Path, launch: Callable[[Path, str], str] | None) -> str:
    gitdir = Path(_git(top, "rev-parse", "--absolute-git-dir").stdout.strip())
    if (gitdir / "MERGE_HEAD").exists():
        return "skills pull: a merge is already in progress; left alone"
    if _git(top, "rev-parse", "--abbrev-ref", "@{u}").returncode != 0:
        return "skills pull: the branch has no upstream"
    f = _git(top, "fetch", "--quiet")
    if f.returncode != 0:
        return "skills pull: fetch failed: " + ((f.stderr or f.stdout).strip().splitlines() or ["?"])[0]
    before = _git(top, "rev-parse", "HEAD").stdout.strip()
    m = _git(top, "merge", "--no-edit", "@{u}")
    if m.returncode == 0:
        return "skills pull: up to date" if _git(top, "rev-parse", "HEAD").stdout.strip() == before else "skills pull: pulled"
    if (gitdir / "MERGE_HEAD").exists():
        _git(top, "merge", "--abort")
    return _record_conflict(top, "\n".join((m.stdout + m.stderr).strip().splitlines()[-15:]), launch)


def pull(src: Path | None = None, launch: Callable[[Path, str], str] | None = None) -> str:
    """Sync the skills repo via infra/bin/fleet-sync.py, falling back to git fetch+merge if absent."""
    src = Path(src or config.SKILLS)
    r = _git(src, "rev-parse", "--show-toplevel")
    if r.returncode != 0:
        return f"skills pull: {src} is not in a git repo"
    top = Path(r.stdout.strip())
    mark = store.read_json(config.DATA / PULL_MARK, {})
    if isinstance(mark, dict) and (sess := cast(dict[str, Any], mark).get("session")) and sessions.session_exists(str(sess)):
        return "skills pull: a session is still resolving the last pull"
    sync_py = top / "bin" / "fleet-sync.py"
    return _pull_via_fleet_sync(top, sync_py, launch) if sync_py.is_file() else _pull_git_merge(top, launch)


def pull_quietly() -> None:
    try:
        print(pull(), file=sys.stderr, flush=True)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
        print(f"skills pull: {e}", file=sys.stderr, flush=True)


def _text_files(root: Path) -> list[str]:
    out: list[str] = []
    root_res = root.resolve()
    seen_dirs: set[Path] = set()
    for dirpath, dirs, names in os.walk(root, followlinks=True):
        try:
            key = Path(dirpath).resolve()
        except OSError:
            dirs[:] = []
            continue
        if key in seen_dirs:
            dirs[:] = []
            continue
        seen_dirs.add(key)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP)
        rel = Path(dirpath).relative_to(root)
        if len(rel.parts) > 3:
            dirs[:] = []
            continue
        for n in names:
            if not n.startswith(".") and Path(n).suffix.lower() in TEXT:
                try:
                    if (Path(dirpath) / n).resolve().is_relative_to(root_res):
                        out.append((rel / n).as_posix())
                except OSError:
                    pass
    out.sort(key=lambda f: (f != "SKILL.md", f.count("/"), f.lower()))
    return out[:MAX_FILES]


def _description(md: Path) -> str:
    try:
        lines = md.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    if not lines or lines[0].strip() != "---":
        return ""
    out: list[str] = []
    on = False
    for ln in lines[1:]:
        if ln.strip() == "---":
            break
        if on:
            if ln[:1] in (" ", "\t"):
                out.append(ln.strip())
                continue
            break
        if ln.startswith("description:"):
            v = ln.split(":", 1)[1].strip()
            if v and v not in (">", ">-", "|", "|-"):
                return v.strip("'\"")
            on = True
    return " ".join(out)


def _notes_files(notes: Path) -> list[str]:
    """AGENTS.md and hosts/*.md from the notes folder (never secrets or arbitrary files)."""
    files: list[str] = []
    try:
        root = notes.resolve()
        agents_md = (notes / "AGENTS.md").resolve()
        if agents_md.is_file() and (agents_md.parent == root or root in agents_md.parents):
            files.append("AGENTS.md")
        hosts_dir = notes / "hosts"
        if hosts_dir.is_dir():
            for p in sorted(hosts_dir.iterdir(), key=lambda x: x.name.lower()):
                if not p.name.startswith(".") and p.suffix.lower() == ".md":
                    rp = p.resolve()
                    if rp.is_file() and root in rp.parents:
                        files.append(f"hosts/{p.name}")
    except OSError:
        pass
    return files


def disabled_set() -> set[str]:
    """Skill names disabled in Deck settings."""
    raw = cast(list[Any], settings.settings().get("disabled_skills") or ())
    return {str(x).strip() for x in raw if str(x).strip()}


def _agent_skill_roots(home: Path | None = None) -> list[Path]:
    h = Path(home or config.HOME)
    return [h / ".claude" / "skills", h / ".agents" / "skills", h / ".codex" / "skills",
            h / ".gemini" / "config" / "skills", h / ".cursor" / "skills", h / ".config" / "opencode" / "skills"]


def _is_junction(p: Path) -> bool:
    fn = getattr(p, "is_junction", None)
    return bool(fn and fn())


def _is_dir_link(p: Path) -> bool:
    return p.is_symlink() or _is_junction(p)


def _unlink_skill(link: Path, target: Path, src_res: Path) -> None:
    try:
        resolved = link.resolve()
        if resolved == target.resolve() or src_res in resolved.parents:
            if _is_junction(link):
                link.rmdir()
            else:
                link.unlink()
    except OSError:
        return


def _link_skill(target: Path, link: Path) -> None:
    try:
        os.symlink(str(target), str(link), target_is_directory=True)
    except OSError:
        if sys.platform == "win32":
            try:
                import _winapi  # noqa: PLC0415
                cast(Any, _winapi).CreateJunction(str(target), str(link))
            except OSError:
                return


def apply_disabled(src: Path | None = None, disabled: set[str] | None = None, home: Path | None = None) -> None:
    """Unlink disabled skills (symlinks or Windows junctions pointing into DECK_SKILLS) and relink enabled ones."""
    src = Path(src or config.SKILLS)
    if not src.is_dir():
        return
    try:
        src_res = src.resolve()
    except OSError:
        return
    off = disabled_set() if disabled is None else set(disabled)
    names = skill_names(src)
    for root in _agent_skill_roots(home):
        if not root.is_dir():
            continue
        for name in names:
            link, target = root / name, src / name
            is_link = _is_dir_link(link)
            if name in off and is_link:
                _unlink_skill(link, target, src_res)
            elif name not in off and not link.exists() and not is_link:
                _link_skill(target, link)


def listing(src: Path | None = None, notes: Path | None = None) -> dict[str, Any]:
    src, notes_dir, off = Path(src or config.SKILLS), Path(notes or config.NOTES), disabled_set()
    return {
        "path": str(src),
        "skills": [{"name": n, "description": _description(src / n / "SKILL.md"),
                    "files": _text_files(src / n), **({"disabled": True} if n in off else {})} for n in skill_names(src)],
        "notes": {"path": str(notes_dir), "files": _notes_files(notes_dir)},
    }


def slash_skills(src: Path | None = None) -> list[dict[str, str]]:
    """Skills for Chat's / palette: DECK_SKILLS plus skills shipped by enabled plugins, deduplicated by name."""
    src, off = Path(src or config.SKILLS), disabled_set()
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for n in skill_names(src):
        if n not in off:
            seen.add(n)
            out.append({"name": n, "description": _description(src / n / "SKILL.md"), "source": ""})
    try:
        for p in plugins.discover():
            if not p.get("enabled") or p.get("builtin"):
                continue
            raw_dir = str(p.get("_dir") or p.get("dir") or "")
            if not raw_dir:
                continue
            source = str(p.get("displayName") or p["id"])
            for sname, sdir in plugin_skill_dirs(Path(raw_dir)):
                if sname not in seen and sname not in off:
                    seen.add(sname)
                    out.append({"name": sname, "description": _description(sdir / "SKILL.md"), "source": source})
    except OSError:
        pass
    out.sort(key=lambda x: x["name"].lower())
    return out


def resolve(rel: str, src: Path | None = None, notes: Path | None = None) -> Path:
    norm = str(rel).replace("\\", "/")
    if norm.startswith(NOTES_PREFIX):
        sub = norm[len(NOTES_PREFIX):]
        if sub != "AGENTS.md" and not _NOTE_HOST_RE.fullmatch(sub):
            raise ValueError("not a notes file")
        notes_root = Path(notes or config.NOTES).resolve()
        p = (notes_root / sub).resolve()
        if (notes_root not in p.parents and p.parent != notes_root) or not p.is_file():
            raise ValueError("not a notes file")
        return p
    src = Path(src or config.SKILLS)
    name, _, rest = norm.partition("/")
    if name not in skill_names(src) or not rest:
        raise ValueError("not a skill file")
    root = (src / name).resolve()
    p = (root / rest).resolve()
    if root not in p.parents or p.suffix.lower() not in TEXT or not p.is_file() \
            or any(x.startswith(".") for x in p.relative_to(root).parts):
        raise ValueError("not a skill file")
    return p


def stat_of(rel: str, src: Path | None = None, notes: Path | None = None) -> dict[str, float | int]:
    st = resolve(rel, src, notes).stat()
    return {"mtime": st.st_mtime, "size": st.st_size}


def read(rel: str, src: Path | None = None, notes: Path | None = None) -> str:
    p = resolve(rel, src, notes)
    if p.stat().st_size > MAX_BYTES:
        raise ValueError("too big to show")
    return p.read_bytes().decode("utf-8", errors="replace")


def write(rel: str, text: str, src: Path | None = None, notes: Path | None = None) -> None:
    p = resolve(rel, src, notes)
    if len(text) > MAX_BYTES:
        raise ValueError("too long")
    with p.open("rb") as fh:
        crlf = b"\r\n" in fh.read(65536)
    body = text.replace("\r\n", "\n")
    store.write_bytes(p, (body.replace("\n", "\r\n") if crlf else body).encode("utf-8"))
