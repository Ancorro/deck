"""deck/skills.py: Shelf skill listing/editor and startup pull delegating to infra/bin/fleet-sync.py."""
import os
import subprocess
import sys

from deck import config, skills


def _skill(root, name):
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: test\n---\nbody\n")
    return d


def _link(link, target):
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))


def test_listing_reads_descriptions_and_text_files(tmp_path):
    src = tmp_path / "skills"
    d = _skill(src, "reports")
    (d / "SKILL.md").write_text("---\nname: reports\ndescription: >-\n  Write reports\n  and papers.\n---\nbody\n")
    (d / "refs").mkdir()
    (d / "refs" / "a.md").write_text("a")
    (d / "logo.png").write_bytes(b"\x89PNG")
    (d / ".cache").mkdir()
    (d / ".cache" / "x.md").write_text("x")
    (src / "loose").mkdir()  # no SKILL.md: not a skill
    out = skills.listing(src)
    assert out["path"] == str(src)
    assert out["skills"] == [{"name": "reports", "description": "Write reports and papers.", "files": ["SKILL.md", "refs/a.md"]}]


def test_skill_files_stay_inside_their_skill(tmp_path):
    src = tmp_path / "skills"
    _skill(src, "a")
    _skill(src, "b")
    (tmp_path / "secret.md").write_text("no")
    (src / "a" / ".hidden.md").write_text("no")
    assert skills.read("a/SKILL.md", src).startswith("---")
    for bad in ("a/../b/SKILL.md", "a/../../secret.md", str(tmp_path / "secret.md"), f"a/{tmp_path / 'secret.md'}",
                "nope/SKILL.md", "a", "a/.hidden.md", "a/missing.md"):
        try:
            skills.resolve(bad, src)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_notes_files_listed_and_restricted_to_agents_and_hosts(tmp_path):
    src = tmp_path / "skills"
    src.mkdir()
    notes = tmp_path / "notes"
    (notes / "hosts").mkdir(parents=True)
    (notes / "AGENTS.md").write_bytes(b"# rules\n")
    (notes / "hosts" / "alpha.md").write_bytes(b"# alpha\n")
    (notes / "hosts" / ".hidden.md").write_bytes(b"hidden\n")
    (notes / "secrets.enc.yaml").write_bytes(b"topsecret\n")
    out = skills.listing(src, notes)
    assert out["notes"] == {"path": str(notes), "files": ["AGENTS.md", "hosts/alpha.md"]}
    assert skills.read("@notes/AGENTS.md", src, notes) == "# rules\n"
    assert skills.read("@notes/hosts/alpha.md", src, notes) == "# alpha\n"
    assert skills.stat_of("@notes/AGENTS.md", src, notes)["size"] == len("# rules\n")
    for bad in ("@notes/secrets.enc.yaml", "@notes/../secrets.enc.yaml", "@notes/hosts/../secrets.enc.yaml",
                "@notes/hosts/.hidden.md", "@notes/hosts/sub/a.md", "@notes/missing.md"):
        try:
            skills.resolve(bad, src, notes)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_a_linked_skill_reads_and_saves_keeping_line_ends(tmp_path):
    src, elsewhere = tmp_path / "skills", tmp_path / "repo"
    src.mkdir()
    _skill(tmp_path, "repo")
    (elsewhere / "SKILL.md").write_bytes(b"---\r\nname: repo\r\n---\r\nold\r\n")
    _link(src / "repo", elsewhere)  # a skill linked in from another folder (a junction on Windows)
    assert skills.read("repo/SKILL.md", src) == "---\r\nname: repo\r\n---\r\nold\r\n"
    skills.write("repo/SKILL.md", "---\nname: repo\n---\nnew é\n", src)
    assert (elsewhere / "SKILL.md").read_bytes() == "---\r\nname: repo\r\n---\r\nnew é\r\n".encode()


def test_pull_delegates_to_fleet_sync_when_present(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    (tmp_path / "data").mkdir()
    repo = tmp_path / "infra"
    _skill(repo / "skills", "demo")
    (repo / "bin").mkdir()
    sync_py = repo / "bin" / "fleet-sync.py"
    sync_py.write_text("# stub\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    calls, resolved = [], []
    real_run = skills.subprocess.run

    def fake_run(argv, **kw):
        if str(sync_py) in map(str, argv):
            calls.append(argv)
            if len(calls) == 1:
                return subprocess.CompletedProcess(argv, 0, '{"ok": true}', "")
            return subprocess.CompletedProcess(argv, 1, "CONFLICT in AGENTS.md", "")
        return real_run(argv, **kw)

    monkeypatch.setattr(skills.subprocess, "run", fake_run)
    assert skills.pull(repo / "skills") == "skills pull: synced"
    assert calls[0][:2] == [sys.executable, str(sync_py)] and "--no-auth" in calls[0] and "--json" in calls[0]
    msg = skills.pull(repo / "skills", launch=lambda top, why: resolved.append((top, why)) or "s-merge")
    assert "s-merge" in msg and resolved and "CONFLICT" in resolved[0][1]


def test_pull_falls_back_to_git_when_fleet_sync_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    (tmp_path / "data").mkdir()
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(remote), str(work)], check=True)
    subprocess.run(["git", "-C", str(work), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(work), "config", "user.name", "Test"], check=True)
    _skill(work / "skills", "demo")
    subprocess.run(["git", "-C", str(work), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-qm", "init"], check=True)
    subprocess.run(["git", "-C", str(work), "push", "-q", "origin", "HEAD"], check=True)

    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
    subprocess.run(["git", "-C", str(clone), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(clone), "config", "user.name", "Test"], check=True)
    assert skills.pull(clone / "skills") == "skills pull: up to date"

    (work / "skills" / "demo" / "extra.md").write_text("new", encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-qm", "upstream"], check=True)
    subprocess.run(["git", "-C", str(work), "push", "-q"], check=True)
    assert skills.pull(clone / "skills") == "skills pull: pulled"
    assert (clone / "skills" / "demo" / "extra.md").read_text(encoding="utf-8") == "new"


def test_disabled_skills_filtered_and_unlinked(tmp_path, monkeypatch):
    from deck import settings
    data = tmp_path / "data"
    data.mkdir()
    src = tmp_path / "skills"
    _skill(src, "alpha")
    _skill(src, "beta")
    home = tmp_path / "home"
    claude_skills = home / ".claude" / "skills"
    claude_skills.mkdir(parents=True)
    (claude_skills / "alpha").symlink_to(src / "alpha", target_is_directory=True)
    (claude_skills / "beta").symlink_to(src / "beta", target_is_directory=True)

    monkeypatch.setattr(config, "DATA", data)
    monkeypatch.setattr(config, "SKILLS", src)
    monkeypatch.setattr(config, "HOME", home)
    monkeypatch.setattr(config, "NOTES", tmp_path / "notes")
    settings.save_settings({"disabled_skills": ["alpha"]})

    listed = {s["name"]: s for s in skills.listing(src)["skills"]}
    assert listed["alpha"].get("disabled") is True
    assert not listed["beta"].get("disabled")
    slash = [s["name"] for s in skills.slash_skills(src)]
    assert "alpha" not in slash and "beta" in slash
    assert not (claude_skills / "alpha").exists() and not (claude_skills / "alpha").is_symlink()
    assert (claude_skills / "beta").is_symlink()

    settings.save_settings({"disabled_skills": []})
    assert (claude_skills / "alpha").is_symlink()
    assert "alpha" in [s["name"] for s in skills.slash_skills(src)]


def test_site_restore_triggers_apply_disabled_when_settings_restored(tmp_path, monkeypatch):
    import io
    import json
    import tarfile

    from deck import site

    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(config, "DATA", data)
    monkeypatch.setattr(site, "_state", {"role": "follower", "rev": 0, "since": 0.0, "misses": {}, "last_seen": {}})
    applied = []
    monkeypatch.setattr(skills, "apply_disabled", lambda: applied.append(True))

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, raw in (("rev.txt", b"2"), ("settings.json", json.dumps({"disabled_skills": ["x"]}).encode("utf-8"))):
            ti = tarfile.TarInfo(name)
            ti.size = len(raw)
            tar.addfile(ti, io.BytesIO(raw))

    site.restore(buf.getvalue())
    assert applied == [True]

