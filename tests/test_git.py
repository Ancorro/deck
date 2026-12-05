"""Tests for Deck's Git integration (Phases 1-4) and /api/git/* endpoints."""
import subprocess
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from deck import git, server


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    for args in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.name", "Test User"],
        ["git", "config", "user.email", "test@example.com"],
    ):
        subprocess.run(args, cwd=path, check=True, capture_output=True)
    (path / "hello.txt").write_text("line 1\nline 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "hello.txt"], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=path, check=True, capture_output=True)
    return path


def test_repo_info_diff_stage_unstage_discard_commit(tmp_path):
    repo = _init_repo(tmp_path / "proj")
    info = git.repo_info(str(repo))
    assert info["is_repo"] is True
    assert info["branch"] == "main"
    assert info["files"] == []

    # Modify tracked file and add untracked file
    (repo / "hello.txt").write_text("line 1\nline 2 edited\n", encoding="utf-8")
    (repo / "new.txt").write_text("brand new\n", encoding="utf-8")

    st = git.repo_info(str(repo))
    by_path = {f["path"]: f for f in st["files"]}
    assert by_path["hello.txt"]["unstaged"] is True
    assert by_path["new.txt"]["untracked"] is True

    # Phase 1: diff returns base_text, editable current text + SHA-256 version, and patch
    diff = git.file_diff(str(repo), "hello.txt")
    assert diff["editable"] is True
    assert diff["base_text"] == "line 1\nline 2\n"
    assert diff["text"] == "line 1\nline 2 edited\n"
    assert diff["version"]
    assert "line 2 edited" in diff["patch"]

    # Path containment rejects traversal outside repo
    with pytest.raises(ValueError):
        git.file_diff(str(repo), "../outside.txt")

    # Phase 2: stage, unstage, discard, commit (no AI credit)
    st2 = git.stage(str(repo), ["hello.txt"])
    assert any(f["path"] == "hello.txt" and f["staged"] for f in st2["files"])

    st3 = git.unstage(str(repo), ["hello.txt"])
    assert any(f["path"] == "hello.txt" and not f["staged"] and f["unstaged"] for f in st3["files"])

    # Discard untracked file deletes it; discard tracked restores it
    st4 = git.discard(str(repo), ["new.txt"])
    assert not (repo / "new.txt").exists()
    assert "new.txt" not in {f["path"] for f in st4["files"]}

    commit_res = git.commit(str(repo), "Update greeting", stage_all=True)
    assert commit_res["oid"]
    assert commit_res["status"]["files"] == []
    log_msg = subprocess.run(["git", "-C", str(repo), "log", "-1", "--pretty=%B"], capture_output=True, text=True, check=True).stdout
    assert log_msg.strip() == "Update greeting"
    assert "Co-Authored-By" not in log_msg


def test_public_repo_push_requires_confirmation(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path / "proj-public")
    monkeypatch.setattr(git, "_remote_visibility", lambda _top: "PUBLIC")
    res = git.push(str(repo), confirm_public=False)
    assert res["needs_confirm"] is True
    assert res["visibility"] == "PUBLIC"


def test_phase3_create_worktree_and_phase4_checkpoints(tmp_path):
    repo = _init_repo(tmp_path / "demo")

    # Phase 3: opt-in sibling worktree
    wt = git.create_worktree(str(repo), "claude")
    wt_path = Path(wt["path"])
    assert wt_path.is_dir()
    assert wt["branch"].startswith("deck/claude-")
    assert git.repo_info(str(wt_path))["worktree"] is True

    # Phase 4: checkpoints via hidden refs leave real Git index untouched
    (repo / "hello.txt").write_text("turn 1 edit\n", encoding="utf-8")
    (repo / "extra.txt").write_text("untracked file\n", encoding="utf-8")
    cp1 = git.create_checkpoint(str(repo), "sess-1", turn=1)
    assert cp1 is not None
    assert cp1["ref"] == "refs/deck/checkpoints/sess-1/1"
    # Real git index must still have nothing staged!
    assert not any(f["staged"] for f in git.repo_info(str(repo))["files"])

    # Turn 2 modifies both files and adds another
    (repo / "hello.txt").write_text("turn 2 broken\n", encoding="utf-8")
    (repo / "temp2.txt").write_text("turn 2 extra\n", encoding="utf-8")
    cp2 = git.create_checkpoint(str(repo), "sess-1", turn=2)
    assert cp2["ref"] == "refs/deck/checkpoints/sess-1/2"

    listed = git.list_checkpoints(str(repo), session="sess-1")
    assert [c["turn"] for c in listed] == [2, 1]

    # Restore turn 1: restores hello.txt, keeps extra.txt, removes temp2.txt, creates pre-restore safety snapshot
    restored = git.restore_checkpoint(str(repo), cp1["ref"])
    assert restored["restored"] == cp1["ref"]
    assert restored["safety"] is not None
    assert (repo / "hello.txt").read_text(encoding="utf-8") == "turn 1 edit\n"
    assert (repo / "extra.txt").read_text(encoding="utf-8") == "untracked file\n"
    assert not (repo / "temp2.txt").exists()

    # Invalid ref rejected
    with pytest.raises(ValueError):
        git.restore_checkpoint(str(repo), "refs/heads/main")


async def test_git_api_routes(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path / "api-repo")
    (repo / "hello.txt").write_text("line 1\nchanged\n", encoding="utf-8")
    monkeypatch.setattr("deck.sessions.list_sessions", lambda: [])
    app = server.make_app()
    async with TestClient(TestServer(app)) as cli:
        r = await cli.get("/api/git/status", params={"root": str(repo)})
        assert r.status == 200
        d = await r.json()
        assert d["is_repo"] is True
        assert d["branch"] == "main"
        assert len(d["files"]) == 1

        r2 = await cli.get("/api/git/diff", params={"root": str(repo), "path": "hello.txt"})
        assert r2.status == 200
        dd = await r2.json()
        assert dd["editable"] is True
        assert dd["base_text"] == "line 1\nline 2\n"
        assert dd["text"] == "line 1\nchanged\n"

        r3 = await cli.post("/api/git/checkpoints", json={"root": str(repo), "session": "api-test", "label": "snap"})
        assert r3.status == 200
        cp = await r3.json()
        assert cp["ref"].startswith("refs/deck/checkpoints/api-test/")

        r4 = await cli.get("/api/git/checkpoints", params={"root": str(repo), "session": "api-test"})
        assert r4.status == 200
        assert len((await r4.json())["checkpoints"]) == 1


def test_file_diff_staged_deleted_and_nested_repo(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    repo = _init_repo(ws / "nested-repo")

    # 1. Staged-only modification: working tree equals index, so default diff falls back to HEAD
    (repo / "hello.txt").write_text("line 1\nline 2 staged\n", encoding="utf-8")
    git.stage(str(repo), ["hello.txt"])
    diff_default = git.file_diff(str(repo), "hello.txt")
    assert diff_default["base_ref"] == "HEAD"
    assert diff_default["base_text"] == "line 1\nline 2\n"
    assert diff_default["text"] == "line 1\nline 2 staged\n"
    assert "line 2 staged" in diff_default["patch"]

    # 2. Both staged and unstaged edits: unstaged compares against index; staged=True compares against HEAD
    (repo / "hello.txt").write_text("line 1\nline 2 unstaged\n", encoding="utf-8")
    diff_wt = git.file_diff(str(repo), "hello.txt")
    assert diff_wt["base_ref"] == "index"
    assert diff_wt["base_text"] == "line 1\nline 2 staged\n"
    assert diff_wt["text"] == "line 1\nline 2 unstaged\n"
    diff_staged = git.file_diff(str(repo), "hello.txt", staged=True)
    assert diff_staged["base_ref"] == "HEAD"
    assert diff_staged["base_text"] == "line 1\nline 2\n"
    assert diff_staged["text"] == "line 1\nline 2 staged\n"

    # 3. Newly added and staged file: default diff compares against empty base so additions highlight
    (repo / "added.txt").write_text("new content\n", encoding="utf-8")
    git.stage(str(repo), ["added.txt"])
    diff_added = git.file_diff(str(repo), "added.txt")
    assert diff_added["base_text"] == ""
    assert diff_added["text"] == "new content\n"

    # 4. Nested repository file opened under a non-repo parent folder (workspace root)
    diff_nested = git.file_diff(str(ws), "nested-repo/hello.txt")
    assert diff_nested["path"] == "hello.txt"
    assert diff_nested["base_text"] == "line 1\nline 2 staged\n"
    assert diff_nested["text"] == "line 1\nline 2 unstaged\n"

    # Non-repo file under workspace still rejected, as is path traversal
    (ws / "plain.txt").write_text("not in git\n", encoding="utf-8")
    with pytest.raises(ValueError):
        git.file_diff(str(ws), "plain.txt")
    with pytest.raises(ValueError):
        git.file_diff(str(ws), "../escape.txt")

    # 5. Deleted file (working tree and staged) returns deleted=True with full base_text
    (repo / "hello.txt").unlink()
    diff_del = git.file_diff(str(repo), "hello.txt")
    assert diff_del["deleted"] is True
    assert diff_del["editable"] is False
    assert diff_del["base_text"] == "line 1\nline 2 staged\n"
    assert diff_del["text"] == ""

    git.stage(str(repo), ["hello.txt"])
    diff_del_staged = git.file_diff(str(repo), "hello.txt", staged=True)
    assert diff_del_staged["deleted"] is True
    assert diff_del_staged["base_text"] == "line 1\nline 2\n"
    assert diff_del_staged["text"] == ""


def test_discard_symlink_only_removes_link_not_target(tmp_path):
    repo = _init_repo(tmp_path / "symrepo")
    target_dir = repo / "realdir"
    target_dir.mkdir()
    secret = target_dir / "keep.txt"
    secret.write_text("important\n", encoding="utf-8")
    link = repo / "dirlink"
    try:
        link.symlink_to(target_dir, target_is_directory=True)
    except OSError:
        # Windows without symlink privileges: test Windows directory junction instead.
        import _winapi
        _winapi.CreateJunction(str(target_dir), str(link))

    git.discard(str(repo), ["dirlink"])
    assert not link.exists() and not link.is_symlink()
    assert target_dir.is_dir() and secret.read_text(encoding="utf-8") == "important\n"


