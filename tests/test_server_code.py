import pytest

from deck import server
from deck.api import identity
from deck.core import config
from deck.features import code, session_info, sessions


@pytest.fixture
async def client(aiohttp_client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    (tmp_path / "data").mkdir()
    return await aiohttp_client(server.make_app())


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    (r / "src").mkdir(parents=True)
    (r / "node_modules").mkdir()
    (r / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")
    (r / "README.md").write_bytes(b"# Title\r\nline two\r\n")
    (r / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\0\0\0")
    (r / "page.html").write_text("<script>alert(1)</script>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside", encoding="utf-8")
    return r


async def test_lists_folders_first_and_marks_heavy_ones(client, repo):
    r = await client.get("/api/code/list", params={"root": str(repo)})
    assert r.status == 200
    d = await r.json()
    assert [e["name"] for e in d["entries"]] == ["node_modules", "src", "logo.png", "page.html", "README.md"]
    assert d["entries"][0] == {"name": "node_modules", "dir": True, "heavy": True}
    assert d["entries"][1] == {"name": "src", "dir": True}
    assert d["path"] == ""
    sub = await (await client.get("/api/code/list", params={"root": str(repo), "path": "src"})).json()
    assert [e["name"] for e in sub["entries"]] == ["main.py"] and sub["path"] == "src"


async def test_reads_text_as_json_with_line_ends_and_refuses_binary_and_html_is_never_served_raw(client, repo):
    r = await client.get("/api/code/file", params={"root": str(repo), "path": "README.md"})
    assert r.status == 200 and r.content_type == "application/json"
    d = await r.json()
    assert d["text"] == "# Title\nline two\n" and d["eol"] == "crlf" and d["version"]
    png = await (await client.get("/api/code/file", params={"root": str(repo), "path": "logo.png"})).json()
    assert png["binary"] is True and "text" not in png
    html = await client.get("/api/code/file", params={"root": str(repo), "path": "page.html"})
    assert html.content_type == "application/json"
    assert (await html.json())["text"] == "<script>alert(1)</script>"


async def test_paths_cannot_leave_the_folder(client, repo):
    for bad in ("../secret.txt", "src/../../secret.txt", "..", "/../secret.txt"):
        r = await client.get("/api/code/file", params={"root": str(repo), "path": bad})
        assert r.status == 400, bad
        assert "outside" in (await r.json())["error"]
    r = await client.put("/api/code/file", json={"root": str(repo), "path": "../secret.txt", "text": "x", "base": None})
    assert r.status == 400
    assert (repo.parent / "secret.txt").read_text(encoding="utf-8") == "outside"
    assert (await client.get("/api/code/list", params={"root": str(repo), "path": ".."})).status == 400
    assert (await client.get("/api/code/list", params={"root": "relative/path"})).status == 400
    assert (await client.get("/api/code/list", params={"root": str(repo / "nope")})).status == 404


async def test_save_keeps_line_ends_and_refuses_a_stale_base(client, repo):
    d = await (await client.get("/api/code/file", params={"root": str(repo), "path": "README.md"})).json()
    r = await client.put("/api/code/file", json={"root": str(repo), "path": "README.md", "text": "# New\nmore\n",
                                                 "base": d["version"], "eol": d["eol"]})
    assert r.status == 200
    saved = await r.json()
    assert (repo / "README.md").read_bytes() == b"# New\r\nmore\r\n"
    (repo / "README.md").write_bytes(b"agent's\r\n")
    r = await client.put("/api/code/file", json={"root": str(repo), "path": "README.md", "text": "mine\n",
                                                 "base": saved["version"], "eol": "crlf"})
    assert r.status == 409
    body = await r.json()
    assert body["conflict"] is True and body["now"]["text"] == "agent's\n"
    assert (repo / "README.md").read_bytes() == b"agent's\r\n"
    r = await client.put("/api/code/file", json={"root": str(repo), "path": "README.md", "text": "mine\n", "base": None,
                                                 "eol": "crlf"})
    assert r.status == 200 and (repo / "README.md").read_bytes() == b"mine\r\n"
    assert not list(repo.glob(".*.deck-save"))


async def test_save_keeps_a_byte_order_mark_and_creates_only_new_files(client, repo):
    (repo / "bom.txt").write_bytes("\ufeffhello\n".encode("utf-8"))
    d = await (await client.get("/api/code/file", params={"root": str(repo), "path": "bom.txt"})).json()
    assert d["text"] == "hello\n" and d["bom"] is True
    r = await client.put("/api/code/file", json={"root": str(repo), "path": "bom.txt", "text": "bye\n", "base": d["version"],
                                                 "bom": True})
    assert r.status == 200 and (repo / "bom.txt").read_bytes() == "\ufeffbye\n".encode("utf-8")
    r = await client.put("/api/code/file", json={"root": str(repo), "path": "src/new.py", "text": "x = 1\n", "create": True})
    assert r.status == 200 and (repo / "src" / "new.py").read_text(encoding="utf-8") == "x = 1\n"
    r = await client.put("/api/code/file", json={"root": str(repo), "path": "src/new.py", "text": "y\n", "create": True})
    assert r.status == 409
    r = await client.put("/api/code/file", json={"root": str(repo), "path": "gone.txt", "text": "y\n", "base": None})
    assert r.status == 404


async def test_big_files_open_read_only_and_stat_answers_cheaply(client, repo, monkeypatch):
    monkeypatch.setattr(code, "MAX_BYTES", 10)
    (repo / "big.txt").write_text("x" * 50, encoding="utf-8")
    d = await (await client.get("/api/code/file", params={"root": str(repo), "path": "big.txt"})).json()
    assert d["big"] is True and "text" not in d
    s = await (await client.get("/api/code/stat", params={"root": str(repo), "path": "big.txt"})).json()
    assert s["size"] == 50 and s["mtime"] > 0


async def test_saves_need_a_known_origin_and_the_tunnel_needs_pairing(client, repo, monkeypatch):
    monkeypatch.setenv("DECK_ORIGINS", "https://good.example")
    r = await client.put("/api/code/file", json={"root": str(repo), "path": "README.md", "text": "x", "base": None},
                         headers={"Origin": "https://evil.example"})
    assert r.status == 403
    assert (repo / "README.md").read_bytes() == b"# Title\r\nline two\r\n"
    monkeypatch.setattr(identity, "via_tunnel", lambda r: True)
    monkeypatch.setattr(identity, "is_local", lambda r: False)
    for path in ("/api/code/list", "/api/code/file", "/api/code/stat"):
        assert (await client.get(path, params={"root": str(repo), "path": "README.md"})).status == 401, path
    assert (await client.put("/api/code/file", json={"root": str(repo), "path": "README.md", "text": "x"})).status == 401


def test_a_reported_folder_is_the_sessions_tree_root(monkeypatch, tmp_path):
    updates = {}
    monkeypatch.setattr(sessions.bridges, "exists", lambda n: True)
    monkeypatch.setattr(sessions.bridges, "update", lambda n, **kw: updates.update(kw))
    monkeypatch.setattr(sessions, "project_of", lambda f: "github.com/me/repo")
    assert sessions.set_session_project("deck-x", folder=str(tmp_path)) == "github.com/me/repo"
    assert updates["folder"] == config.win_path(str(tmp_path)) and updates["project"] == "github.com/me/repo"
    monkeypatch.setattr(session_info, "session_meta", lambda n: {"project": ""})
    sessions.set_session_project("deck-x")
    assert updates["folder"] is None and updates["project"] is None
    assert session_info.work_folder("/c/Users/x/repo") == ("C:/Users/x/repo" if config.WINDOWS else "/c/Users/x/repo")
    assert session_info.work_folder("") == ""


async def test_local_file_info_and_safe_download_headers(client, repo):
    pdf = repo / "Revision - Final (diff).pdf"
    pdf.write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n")
    svg = repo / "icon.svg"
    svg.write_text("<svg onload='alert(1)'></svg>", encoding="utf-8")

    r = await client.get("/api/file/info", params={"path": str(pdf)})
    assert r.status == 200
    info = await r.json()
    assert info["name"] == "Revision - Final (diff).pdf"
    assert info["type"] == "application/pdf"
    assert info["inline"] is True
    assert info["text"] is False
    assert info["size"] == len(pdf.read_bytes())

    r_inline = await client.get("/api/file", params={"path": str(pdf)})
    assert r_inline.status == 200
    assert r_inline.content_type == "application/pdf"
    assert r_inline.headers["Content-Disposition"] == "inline"
    assert r_inline.headers["X-Content-Type-Options"] == "nosniff"
    assert "default-src 'none'" in r_inline.headers["Content-Security-Policy"]
    assert await r_inline.read() == pdf.read_bytes()

    r_dl = await client.get("/api/file", params={"path": str(pdf), "download": "1"})
    assert r_dl.status == 200
    assert r_dl.content_type == "application/octet-stream"
    assert r_dl.headers["Content-Disposition"] == 'attachment; filename="Revision - Final (diff).pdf"'
    assert "sandbox; default-src 'none'" in r_dl.headers["Content-Security-Policy"]

    for name in ("page.html", "icon.svg"):
        f = repo / name
        fi = await (await client.get("/api/file/info", params={"path": str(f)})).json()
        assert fi["inline"] is False and fi["text"] is True
        rf = await client.get("/api/file", params={"path": str(f)})
        assert rf.status == 200
        assert rf.content_type == "application/octet-stream"
        assert rf.headers["Content-Disposition"].startswith("attachment;")
        assert "sandbox; default-src 'none'" in rf.headers["Content-Security-Policy"]
        assert rf.headers["X-Content-Type-Options"] == "nosniff"

    png_info = await (await client.get("/api/file/info", params={"path": str(repo / "logo.png")})).json()
    assert png_info["inline"] is True and png_info["text"] is False

    assert (await client.get("/api/file/info", params={"path": "relative/file.pdf"})).status == 400
    assert (await client.get("/api/file/info", params={"path": str(repo)})).status == 403
    assert (await client.get("/api/file/info", params={"path": str(repo / "missing.pdf")})).status == 404
    assert (await client.get("/api/file", params={"path": str(repo / "missing.pdf")})).status == 404


async def test_local_file_routes_require_pairing_over_tunnel(client, repo, monkeypatch):
    monkeypatch.setattr(identity, "via_tunnel", lambda r: True)
    monkeypatch.setattr(identity, "is_local", lambda r: False)
    for route in ("/api/file/info", "/api/file"):
        r = await client.get(route, params={"path": str(repo / "README.md")})
        assert r.status == 401, route
    r_rev = await client.post("/api/file/reveal", json={"path": str(repo / "README.md")})
    assert r_rev.status == 401


async def test_local_file_reveal(client, repo, monkeypatch):
    launched = []
    monkeypatch.setattr(code.config, "WINDOWS", True)
    monkeypatch.setattr(code.subprocess, "Popen", lambda args: launched.append(args))

    target = repo / "README.md"
    info = await (await client.get("/api/file/info", params={"path": str(target)})).json()
    assert info["can_reveal"] is True
    assert info["reveal_label"] == "Reveal in Explorer"

    r = await client.post("/api/file/reveal", json={"path": str(target)})
    assert r.status == 200
    body = await r.json()
    assert body["ok"] is True
    assert launched == [["explorer.exe", f"/select,{target.resolve()}"]]

    assert (await client.post("/api/file/reveal", json={"path": str(repo / "missing.pdf")})).status == 404
    assert (await client.post("/api/file/reveal", json={"path": str(repo)})).status == 403

    monkeypatch.setattr(code.config, "WINDOWS", False)
    monkeypatch.setattr(code.sys, "platform", "darwin")
    assert (await (await client.get("/api/file/info", params={"path": str(target)})).json())["reveal_label"] == "Reveal in Finder"
    monkeypatch.setattr(code.sys, "platform", "linux")
    assert (await (await client.get("/api/file/info", params={"path": str(target)})).json())["reveal_label"] == "Reveal in folder"
