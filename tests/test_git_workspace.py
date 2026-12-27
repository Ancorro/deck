import base64
import json
import subprocess
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from deck.api import app as api_app
from deck.core import auth, config, folders
from deck.features import git_workspace
from deck.hosts import host_list


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True, capture_output=True, text=True, encoding="utf-8",
    ).stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test")
    _git(path, "config", "user.email", "test@example.com")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-m", "initial")
    return path


@pytest.mark.parametrize(("raw", "want"), [
    ("Ancorro/deck", ("https://github.com/Ancorro/deck.git", "deck")),
    ("https://github.com/Ancorro/deck", ("https://github.com/Ancorro/deck", "deck")),
    ("https://github.com/Ancorro/deck.git", ("https://github.com/Ancorro/deck.git", "deck")),
    ("git@github.com:Ancorro/deck.git", ("https://github.com/Ancorro/deck.git", "deck")),
    ("ssh://git@github.com/Ancorro/deck", ("https://github.com/Ancorro/deck.git", "deck")),
    ("git@gitlab.com:team/proj.git", ("git@gitlab.com:team/proj.git", "proj")),
])
def test_normalize_repo_url_accepts_standard_forms(raw, want):
    assert git_workspace.normalize_repo_url(raw) == want


@pytest.mark.parametrize("raw", [
    "",
    "   ",
    "--upload-pack=sh",
    "file:///tmp/repo",
    "ext::sh -c id",
    "/local/path/repo",
    "owner/repo with space",
    "../secret",
])
def test_normalize_repo_url_rejects_unsafe_forms(raw):
    with pytest.raises(ValueError):
        git_workspace.normalize_repo_url(raw)


@pytest.mark.parametrize("good", ["", "main", "feature/test-1", "release_2.0"])
def test_validate_branch_accepts_valid_names(good):
    assert git_workspace.validate_branch(good) == good


@pytest.mark.parametrize("bad", ["-bad", "/lead", "trail/", "a..b", "a@{0}", "foo.lock", "bad name", "a\\b"])
def test_validate_branch_rejects_invalid_names(bad):
    with pytest.raises(ValueError):
        git_workspace.validate_branch(bad)


def test_list_repos_finds_standard_and_linked_worktree_without_git(tmp_path, monkeypatch):
    home = tmp_path / "home"
    work = home / "work"
    repo = _init_repo(work / "demo")
    _git(repo, "remote", "add", "origin", "git@github.com:Ancorro/demo.git")
    wt = work / "demo-wt"
    _git(repo, "worktree", "add", "-b", "feat/x", str(wt), "HEAD")
    monkeypatch.setattr(config, "HOME", home)
    monkeypatch.setattr(config, "WORK", str(work))
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setattr(config, "HOST_NAME", "pc")
    monkeypatch.setattr(folders, "recent_folders", lambda: [str(wt)])
    monkeypatch.setattr(folders, "project_roots", lambda: [work])
    monkeypatch.setattr(git_workspace.subprocess, "run", lambda *a, **k: pytest.fail("must not spawn git"))

    got = git_workspace.list_repos(include_github=False)
    by_name = {r["name"]: r for r in got["local"]}
    assert by_name["demo"]["remote"] == "https://github.com/Ancorro/demo.git"
    assert by_name["demo"]["branch"] == "main"
    assert by_name["demo-wt"]["remote"] == "https://github.com/Ancorro/demo.git"
    assert by_name["demo-wt"]["branch"] == "feat/x"


def test_bundle_roundtrip_excludes_sensitive_files_and_creates_worktree(tmp_path, monkeypatch):
    src = _init_repo(tmp_path / "src" / "myproj")
    bare = tmp_path / "origin.git"
    _git(tmp_path, "clone", "--bare", str(src), str(bare))
    _git(src, "remote", "add", "origin", str(bare))
    _git(src, "fetch", "origin")

    meta_clean, data_clean = git_workspace.create_bundle(str(src), include_uncommitted=False)
    assert meta_clean["repo"] == ""
    assert meta_clean["has_bundle"] is True

    (src / "feature.txt").write_text("unpushed\n", encoding="utf-8")
    _git(src, "add", "feature.txt")
    _git(src, "commit", "-m", "unpushed commit")
    (src / "wip.txt").write_text("dirty edit\n", encoding="utf-8")
    (src / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (src / "private").mkdir()
    (src / "private" / "note.md").write_text("secret note\n", encoding="utf-8")
    (src / "server.key").write_text("PRIVATE\n", encoding="utf-8")
    (src / "secrets.enc.yaml").write_text("enc\n", encoding="utf-8")

    meta, bundle_bytes = git_workspace.create_bundle(str(src), include_uncommitted=True)
    assert meta["has_bundle"] is True and bundle_bytes

    target_work = tmp_path / "target-work"
    monkeypatch.setattr(config, "WORK", str(target_work))
    ws = git_workspace.prepare_workspace(
        branch=meta["branch"],
        worktree=True,
        session_hint="claude",
        bundle_bytes=bundle_bytes,
        bundle_ref=meta["ref"],
        bundle_name=meta["repo_name"],
    )
    wt_path = Path(ws["path"])
    assert ws["worktree"] is True and ws["synced_local"] is True
    assert ws["branch"].startswith("deck/claude-")
    assert (wt_path / "feature.txt").read_text(encoding="utf-8") == "unpushed\n"
    assert (wt_path / "wip.txt").read_text(encoding="utf-8") == "dirty edit\n"
    for denied in (".env", "private/note.md", "server.key", "secrets.enc.yaml"):
        assert not (wt_path / denied).exists()


def test_prepare_workspace_non_worktree_rejects_dirty_repo(tmp_path, monkeypatch):
    src = _init_repo(tmp_path / "src" / "proj")
    meta, bundle_bytes = git_workspace.create_bundle(str(src))
    work = tmp_path / "work"
    monkeypatch.setattr(config, "WORK", str(work))
    ws = git_workspace.prepare_workspace(
        worktree=False,
        bundle_bytes=bundle_bytes,
        bundle_ref=meta["ref"],
        bundle_name=meta["repo_name"],
    )
    base = Path(ws["path"])
    assert ws["worktree"] is False and (base / "README.md").exists()
    (base / "README.md").write_text("modified\n", encoding="utf-8")
    with pytest.raises(ValueError, match="uncommitted changes"):
        git_workspace.prepare_workspace(
            worktree=False,
            bundle_bytes=bundle_bytes,
            bundle_ref=meta["ref"],
            bundle_name=meta["repo_name"],
        )


def test_create_bundle_empty_when_clean_and_pushed_to_https_origin(tmp_path):
    src = _init_repo(tmp_path / "proj")
    _git(src, "remote", "add", "origin", "https://github.com/Ancorro/proj.git")
    head = _git(src, "rev-parse", "HEAD")
    _git(src, "update-ref", "refs/remotes/origin/main", head)
    meta, bundle_bytes = git_workspace.create_bundle(str(src), include_uncommitted=False)
    assert meta["repo"] == "https://github.com/Ancorro/proj.git"
    assert meta["has_bundle"] is False
    assert bundle_bytes == b""


@pytest.mark.asyncio
async def test_git_workspace_api_routes_and_auth(tmp_path, monkeypatch):
    work = tmp_path / "work"
    src = _init_repo(work / "demo")
    _git(src, "remote", "add", "origin", "https://github.com/Ancorro/demo.git")
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setattr(config, "WORK", str(work))
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "HOST_NAME", "pc")
    monkeypatch.setattr(folders, "recent_folders", list)
    monkeypatch.setattr(folders, "project_roots", lambda: [work])
    monkeypatch.setattr(auth, "host_key", lambda: "secret-key")
    monkeypatch.setattr(auth, "enforced", lambda: False)

    called = {}

    def fake_prepare(**kw):
        called.update(kw)
        return {"path": str(work / "wt-demo"), "branch": "deck/demo", "worktree": True}

    monkeypatch.setattr(git_workspace, "prepare_workspace", fake_prepare)
    monkeypatch.setattr("deck.api.sessions.sessions.start_run", lambda b: "deck-claude-1")
    monkeypatch.setattr("deck.api.sessions.sessions.bridges.exists", lambda _n: False)

    app = api_app.make_app()
    async with TestClient(TestServer(app)) as client:
        r = await client.get("/api/git/repos")
        assert r.status == 200
        body = await r.json()
        assert body["local"][0]["name"] == "demo"

        meta_hdr = base64.b64encode(json.dumps({"repo": "Ancorro/demo", "branch": "main", "worktree": True}).encode()).decode()
        unauth = await client.post("/api/git/workspace/receive", headers={"X-Deck-Workspace-Meta": meta_hdr}, data=b"")
        assert unauth.status == 403

        ok = await client.post(
            "/api/git/workspace/receive",
            headers={"X-Deck-Workspace-Meta": meta_hdr, "Authorization": "Bearer secret-key"},
            data=b"",
        )
        assert ok.status == 200
        assert (await ok.json())["branch"] == "deck/demo"

        agent = await client.post(
            "/api/agent",
            json={"agent": "claude", "workspace": {"repo": "Ancorro/demo", "branch": "main", "worktree": True}},
        )
        assert agent.status == 200
        res = await agent.json()
        assert res["session"] == "deck-claude-1"
        assert res["workspace"]["branch"] == "deck/demo"
        assert called["repo"] == "Ancorro/demo"


def test_empty_bundle_checks_out_exact_head_for_unpushed_zero_commit_and_stale_branches(tmp_path, monkeypatch):
    bare = tmp_path / "origin.git"
    src = _init_repo(tmp_path / "src" / "myproj")
    _git(tmp_path, "clone", "--bare", str(src), str(bare))
    _git(src, "remote", "add", "origin", "https://github.com/Ancorro/myproj.git")
    old_head = _git(src, "rev-parse", "HEAD")
    _git(src, "update-ref", "refs/remotes/origin/main", old_head)

    # Unpushed local branch at origin/main with 0 new commits and 0 edits.
    _git(src, "checkout", "-b", "unpushed-zero")
    meta_zero, data_zero = git_workspace.create_bundle(str(src), include_uncommitted=False)
    assert meta_zero["has_bundle"] is False and data_zero == b""
    assert meta_zero["head"] == old_head

    # Advance bare origin/main so old_head is now behind origin/main.
    adv = tmp_path / "adv"
    _git(tmp_path, "clone", str(bare), str(adv))
    _git(adv, "config", "user.name", "Test")
    _git(adv, "config", "user.email", "test@example.com")
    (adv / "later.txt").write_text("newer\n", encoding="utf-8")
    _git(adv, "add", "later.txt")
    _git(adv, "commit", "-m", "newer on origin")
    _git(adv, "push", "origin", "main")

    target_work = tmp_path / "target-work"
    monkeypatch.setattr(config, "WORK", str(target_work))
    real_norm = git_workspace.normalize_repo_url
    monkeypatch.setattr(
        git_workspace, "normalize_repo_url",
        lambda raw: (str(bare), "myproj") if "Ancorro/myproj" in raw else real_norm(raw),
    )

    ws_zero = git_workspace.prepare_workspace(
        repo="https://github.com/Ancorro/myproj.git",
        branch="unpushed-zero",
        worktree=True,
        session_hint="zero",
        bundle_bytes=b"",
        bundle_head=meta_zero["head"],
    )
    assert _git(Path(ws_zero["path"]), "rev-parse", "HEAD") == old_head

    ws_stale = git_workspace.prepare_workspace(
        repo="https://github.com/Ancorro/myproj.git",
        branch="main",
        worktree=False,
        bundle_bytes=b"",
        bundle_head=old_head,
    )
    assert _git(Path(ws_stale["path"]), "rev-parse", "HEAD") == old_head
    assert not (Path(ws_stale["path"]) / "later.txt").exists()


def test_prepare_workspace_cleans_per_call_sync_in_refs(tmp_path, monkeypatch):
    src = _init_repo(tmp_path / "src" / "proj")
    meta, bundle_bytes = git_workspace.create_bundle(str(src))
    work = tmp_path / "work"
    monkeypatch.setattr(config, "WORK", str(work))
    ws = git_workspace.prepare_workspace(
        worktree=True, bundle_bytes=bundle_bytes, bundle_ref=meta["ref"], bundle_name="proj",
    )
    refs = _git(Path(ws["repo"]), "for-each-ref", "refs/deck/sync-in")
    assert refs == ""


def test_list_branches_creates_missing_work_dir(tmp_path, monkeypatch):
    missing_work = tmp_path / "does-not-exist-yet"
    monkeypatch.setattr(config, "WORK", str(missing_work))
    seen = {}

    def fake_run_git(cwd, args, **kw):
        seen["exists"] = cwd.is_dir()
        return subprocess.CompletedProcess(args, 0, stdout="ref: refs/heads/main\tHEAD\nabcd\trefs/heads/main\n", stderr="")

    monkeypatch.setattr(git_workspace.git, "run_git", fake_run_git)
    out = git_workspace.list_branches(repo="Ancorro/demo")
    assert seen["exists"] is True
    assert out == {"branches": ["main"], "default": "main"}


def test_same_origin_matches_without_dot_git_and_case_insensitive(tmp_path, monkeypatch):
    work = tmp_path / "work"
    repo = _init_repo(work / "demo")
    _git(repo, "remote", "add", "origin", "https://github.com/Ancorro/demo.git")
    monkeypatch.setattr(config, "WORK", str(work))
    picked = git_workspace._pick_base_dir("demo", "https://github.com/ancorro/demo")
    assert picked == repo


@pytest.mark.asyncio
async def test_send_workspace_rejects_mismatched_branch_before_network(tmp_path, monkeypatch):
    src = _init_repo(tmp_path / "demo")
    monkeypatch.setattr(config, "HOST_NAME", "pc")
    monkeypatch.setattr(auth, "host_key", lambda: "k")
    monkeypatch.setattr(
        host_list, "hosts",
        lambda: {"hosts": [{"name": "pc", "current": True}, {"name": "spot-1", "url": "http://127.0.0.1:9"}]},
    )
    called = []
    monkeypatch.setattr(git_workspace, "_post_workspace", lambda *a: called.append(a))
    with pytest.raises(ValueError, match="branch 'main'.*'feature-x'"):
        await git_workspace.send_workspace(str(src), "spot-1", branch="feature-x", worktree=True)
    assert called == []


@pytest.mark.asyncio
async def test_send_workspace_handles_non_json_error_response(tmp_path, monkeypatch):
    from aiohttp import web

    src = _init_repo(tmp_path / "demo")
    app = web.Application()

    async def bad_gw(_req):
        return web.Response(status=502, text="Bad Gateway", content_type="text/plain")

    app.router.add_post("/api/git/workspace/receive", bad_gw)
    async with TestServer(app) as srv:
        url = str(srv.make_url("")).rstrip("/")
        monkeypatch.setattr(config, "HOST_NAME", "pc")
        monkeypatch.setattr(auth, "host_key", lambda: "k")
        monkeypatch.setattr(
            host_list, "hosts",
            lambda: {"hosts": [{"name": "pc", "current": True}, {"name": "spot-1", "url": url}]},
        )
        with pytest.raises(ValueError, match="Bad Gateway"):
            await git_workspace.send_workspace(str(src), "spot-1", branch="main", worktree=True)


def test_list_repos_discovers_sibling_worktrees_directories(tmp_path, monkeypatch):
    home = tmp_path / "home"
    projects = home / "projects"
    repo = _init_repo(projects / "quantum")
    _git(repo, "remote", "add", "origin", "https://github.com/Ancorro/quantum.git")
    wt = projects / "quantum-worktrees" / "dec21-prize"
    wt.parent.mkdir(parents=True)
    _git(repo, "worktree", "add", "-b", "feat/dec21", str(wt), "HEAD")
    monkeypatch.setattr(config, "HOME", home)
    monkeypatch.setattr(config, "WORK", str(projects))
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setattr(config, "HOST_NAME", "pc")
    monkeypatch.setattr(folders, "recent_folders", list)
    monkeypatch.setattr(folders, "project_roots", lambda: [projects])
    monkeypatch.setattr(git_workspace.subprocess, "run", lambda *a, **k: pytest.fail("must not spawn git"))

    got = git_workspace.list_repos(include_github=False)
    by_name = {r["name"]: r for r in got["local"]}
    assert by_name["quantum"]["worktree"] is False
    assert by_name["dec21-prize"]["worktree"] is True
    assert by_name["dec21-prize"]["branch"] == "feat/dec21"
    assert by_name["dec21-prize"]["remote"] == "https://github.com/Ancorro/quantum.git"


@pytest.mark.asyncio
async def test_send_workspace_same_host_succeeds_when_host_absent_from_inventory(tmp_path, monkeypatch):
    src = _init_repo(tmp_path / "standalone-repo")
    monkeypatch.setattr(config, "HOST_NAME", "standalone")
    monkeypatch.setattr(host_list, "hosts", lambda: {"hosts": []})

    res = await git_workspace.send_workspace(str(src), "standalone", branch="main", worktree=False)
    assert res["path"] == src.as_posix()
    assert res["branch"] == "main"
    assert res["worktree"] is False
    assert res["synced_local"] is False

    wt = await git_workspace.send_workspace(str(src), "standalone", branch="main", worktree=True, session_hint="check")
    assert wt["worktree"] is True
    assert Path(wt["path"]).is_dir()
