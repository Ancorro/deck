import subprocess

import pytest

from deck import server
from deck.core import config
from deck.features import logins, sessions
from deck.hosts import host_list


@pytest.fixture(autouse=True)
def fresh_cache(tmp_path, monkeypatch):
    logins._cache.update(at=0.0, list=[])
    monkeypatch.setattr(config, "HOME", tmp_path / "home")
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))  # gh keeps the real login there on Windows
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("HF_TOKEN", raising=False)


def fake_tools(monkeypatch, installed: dict[str, int], opencode_out: str = ""):
    monkeypatch.setattr(logins, "find", lambda t: f"/bin/{t}" if t in installed else "")
    real_run = subprocess.run

    def run(argv, **kw):
        if str(argv[0]).lower().endswith(("icacls.exe", "whoami.exe")):
            return real_run(argv, **kw)
        tool = argv[0].rsplit("/", 1)[-1]
        out = opencode_out if tool == "opencode" else ""
        return subprocess.CompletedProcess(argv, installed.get(tool, 1), out, "")
    monkeypatch.setattr(logins.subprocess, "run", run)


def test_status_lists_only_installed_tools_with_their_state(monkeypatch):
    fake_tools(monkeypatch, {"claude": 0, "codex": 1, "gh": 0})
    got = {t["tool"]: t["signedin"] for t in logins.status()}
    assert got == {"claude": True, "codex": False, "gh": True}


def test_opencode_counts_as_signed_in_only_with_a_credential(monkeypatch):
    fake_tools(monkeypatch, {"opencode": 0}, opencode_out="Credentials ~/.local/share/opencode/auth.json\n└  0 credentials\n")
    assert logins.status(fresh=True)[0]["signedin"] is False
    fake_tools(monkeypatch, {"opencode": 0}, opencode_out="●  OpenRouter api\n└  3 credentials\n")
    assert logins.status(fresh=True)[0]["signedin"] is True


def test_login_is_refused_when_already_signed_in_unknown_or_missing(monkeypatch):
    fake_tools(monkeypatch, {"codex": 0, "claude": 1})
    with pytest.raises(ValueError, match="already signed in"):
        logins.login_key("codex")
    with pytest.raises(ValueError, match="unknown tool"):
        logins.login_key("rm -rf")
    with pytest.raises(ValueError, match="isn't installed"):
        logins.login_key("gh")
    key = logins.login_key("claude")
    assert key["type"] == "shell" and key["text"].startswith("claude auth login;")


def test_switch_signs_out_then_in_even_when_signed_in(monkeypatch, tmp_path):
    fake_tools(monkeypatch, dict.fromkeys(logins.TOOLS, 0))
    monkeypatch.setattr(config, "NOTES", tmp_path)
    for tool in logins.TOOLS:
        key = logins.login_key(tool, switch=True)
        assert key["text"].startswith(logins.TOOLS[tool].switch + ";")
        assert key["label"].endswith("account switch")
    assert logins.login_key("codex", switch=True)["text"].startswith("codex logout; codex login")


def test_switch_uses_the_notes_script_for_the_tools_it_manages(monkeypatch, tmp_path):
    fake_tools(monkeypatch, {"claude": 0, "codex": 0})
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "switch-login.py").write_text("")
    monkeypatch.setattr(config, "NOTES", tmp_path)
    real_run = logins.subprocess.run

    def run(argv, **kw):
        if str(argv[1]).endswith("switch-login.py"):
            return subprocess.CompletedProcess(argv, 0, "claude\ngh\n", "")
        return real_run(argv, **kw)
    monkeypatch.setattr(logins.subprocess, "run", run)
    assert logins.login_key("claude", switch=True)["text"].split(";")[0].endswith("switch-login.py claude")
    assert logins.login_key("codex", switch=True)["text"].startswith("codex logout;")

@pytest.fixture
async def client(aiohttp_client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    return await aiohttp_client(server.make_app())


async def test_routes_list_and_start_a_login_tab(client, monkeypatch, tmp_path):
    fake_tools(monkeypatch, {"claude": 1, "gh": 0})
    monkeypatch.setattr(config, "NOTES", tmp_path / "notes")
    started = []
    monkeypatch.setattr(sessions, "start_run", lambda key: started.append(key) or "deck-claude-code-login-1")
    r = await client.get("/api/logins?fresh=1")
    assert r.status == 200 and [t["tool"] for t in await r.json()] == ["claude", "gh"]
    r = await client.post("/api/logins/claude")
    assert r.status == 200 and (await r.json())["session"] == "deck-claude-code-login-1"
    assert started[0]["label"] == "Claude Code login"
    assert (await client.post("/api/logins/gh")).status == 400
    r = await client.post("/api/logins/gh?switch=1")
    assert r.status == 200 and started[-1]["label"] == "GitHub account switch"


def test_merge_combines_per_host_logins_in_tools_order():
    per_host = [
        ("workstation", [
            {"tool": "hf", "name": "Hugging Face", "what": "Hugging Face account", "optional": True, "signedin": True},
            {"tool": "claude", "name": "Claude Code", "what": "Anthropic account", "optional": False, "signedin": True},
            {"tool": "agy", "name": "Gemini", "what": "Google account: Gemini (agy) sessions", "optional": True, "signedin": True},
        ]),
        ("server", [
            {"tool": "claude", "name": "Claude Code", "what": "Anthropic account", "optional": False, "signedin": True},
            {"tool": "gh", "name": "GitHub", "what": "GitHub account", "optional": False, "signedin": False},
        ]),
        ("laptop", [
            {"tool": "claude", "name": "Claude Code", "what": "Anthropic account", "optional": False, "signedin": True},
            {"tool": "gh", "name": "GitHub", "what": "GitHub account", "optional": False, "signedin": True},
            {"tool": "codex", "name": "Codex", "what": "ChatGPT account", "optional": False, "signedin": False},
        ]),
    ]
    merged = logins.merge(per_host)
    assert [t["tool"] for t in merged] == ["claude", "codex", "gh", "agy", "hf"]
    by_tool = {t["tool"]: t for t in merged}
    assert by_tool["claude"]["signedin"] is True and by_tool["claude"]["missing"] == []
    assert by_tool["claude"]["hosts"] == ["workstation", "server", "laptop"]
    assert by_tool["gh"]["signedin"] is False and by_tool["gh"]["missing"] == ["server"]
    assert by_tool["codex"]["signedin"] is False and by_tool["codex"]["missing"] == ["laptop"]
    assert by_tool["agy"]["name"] == "Gemini" and by_tool["agy"]["signedin"] is True


async def test_route_merges_peers_and_supports_here_param(client, monkeypatch):
    from deck.core import auth
    from deck.hosts import site

    fake_tools(monkeypatch, {"claude": 0, "gh": 0})
    monkeypatch.setattr(auth, "host_key", lambda: "k-test")
    monkeypatch.setattr(site, "order", lambda: ["workstation", "laptop", "offline"])
    monkeypatch.setattr(site, "host_of", lambda name: {
        "workstation": {"name": "workstation", "url": "http://me", "current": True},
        "laptop": {"name": "laptop", "url": "http://laptop", "current": False},
        "offline": {"name": "offline", "url": "http://down", "current": False},
    }.get(name))

    peer_calls = []

    class Resp:
        def __init__(self, status, data):
            self.status = status
            self._data = data

        async def json(self):
            return self._data

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class HTTP:
        async def close(self):
            pass

        def get(self, url, **_kw):
            peer_calls.append(url)
            if url.startswith("http://laptop/"):
                return Resp(200, [
                    {"tool": "claude", "name": "Claude Code", "what": "Anthropic", "optional": False, "signedin": True},
                    {"tool": "gh", "name": "GitHub", "what": "GitHub", "optional": False, "signedin": False},
                ])
            raise OSError("down")

    await client.app["peer_http"].close()
    client.app._state["peer_http"] = HTTP()

    r_here = await client.get("/api/logins?here=1&fresh=1")
    assert r_here.status == 200
    here_data = await r_here.json()
    assert [t["tool"] for t in here_data] == ["claude", "gh"]
    assert all("missing" not in t for t in here_data)
    assert peer_calls == []

    r_merged = await client.get("/api/logins?fresh=1")
    assert r_merged.status == 200
    merged = {t["tool"]: t for t in await r_merged.json()}
    assert merged["claude"]["signedin"] is True and merged["claude"]["missing"] == []
    assert merged["gh"]["signedin"] is False and merged["gh"]["missing"] == ["laptop"]
    assert any(u == "http://laptop/api/logins?here=1&fresh=1" for u in peer_calls)


def test_fast_file_status_extracts_accounts_without_spawning_cli(monkeypatch):
    import base64
    import json

    monkeypatch.setattr(logins, "find", lambda t: f"/bin/{t}")
    monkeypatch.setattr(logins.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not spawn CLI")))

    payload = base64.urlsafe_b64encode(json.dumps({
        "email": "alice@example.com",
        "https://api.openai.com/auth": {"chatgpt_plan_type": "pro"},
    }).encode()).decode().rstrip("=")
    codex_p = config.HOME / ".codex" / "auth.json"
    codex_p.parent.mkdir(parents=True, exist_ok=True)
    codex_p.write_text(json.dumps({"tokens": {"id_token": f"hdr.{payload}.sig", "access_token": "tok"}}))

    claude_p = config.HOME / ".claude" / ".credentials.json"
    claude_p.parent.mkdir(parents=True, exist_ok=True)
    claude_p.write_text(json.dumps({"claudeAiOauth": {"accessToken": "tok", "subscriptionType": "max"}}))
    (config.HOME / ".claude.json").write_text(json.dumps({"oauthAccount": {"emailAddress": "bob@example.com"}}))

    agy_p = config.HOME / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    agy_p.parent.mkdir(parents=True, exist_ok=True)
    agy_p.write_text(json.dumps({"token": "tok", "id_token_email": "carol@example.com"}))

    oc_p = logins._opencode_auth_path()
    oc_p.parent.mkdir(parents=True, exist_ok=True)
    oc_p.write_text(json.dumps({"openrouter": {"type": "api", "key": "k"}, "meta": {"type": "api", "key": "k2"}}))

    gh_p = logins._gh_hosts_path()
    gh_p.parent.mkdir(parents=True, exist_ok=True)
    gh_p.write_text("github.com:\n    user: Ancorro\n    oauth_token: gho_xxx\n")

    hf_p = config.HOME / ".cache" / "huggingface" / "token"
    hf_p.parent.mkdir(parents=True, exist_ok=True)
    hf_p.write_text("hf_secret123")

    by_tool = {t["tool"]: t for t in logins.status(fresh=True)}
    assert by_tool["codex"]["account"] == "alice@example.com (pro)"
    assert by_tool["claude"]["account"] == "bob@example.com (max)"
    assert by_tool["agy"]["account"] == "carol@example.com"
    assert by_tool["opencode"]["account"] == "meta, openrouter"
    assert by_tool["gh"]["account"] == "Ancorro"
    assert by_tool["hf"]["signedin"] is True
    assert logins._pick_auth_url("Read https://gh.io/gh-expiring-tokens then https://github.com/login/device") == "https://github.com/login/device"
    merged = logins.merge([
        ("h1", [{"tool": "agy", "name": "Gemini", "what": "Google", "signedin": True, "account": "Signed in"}]),
        ("h2", [{"tool": "agy", "name": "Gemini", "what": "Google", "signedin": True, "account": "a@example.com"}]),
    ])
    assert merged[0]["mismatch"] is False and merged[0]["account"] == "a@example.com"


async def test_profiles_token_login_and_host_only_apply(client, monkeypatch):
    from deck.core import auth, store

    r1 = await client.post("/api/logins/opencode/token", json={"token": "sk-1", "label": "work", "provider": "openrouter"})
    assert r1.status == 200
    d1 = await r1.json()
    p1 = d1["profile"]["id"]
    assert "payload" not in d1["profile"]

    r2 = await client.post("/api/logins/opencode/token", json={"token": "sk-2", "label": "personal", "provider": "meta"})
    assert r2.status == 200
    profs = logins.list_profiles("opencode")["opencode"]
    assert len(profs) == 2 and all("payload" not in p for p in profs)

    r_use = await client.post(f"/api/logins/opencode/profiles/{p1}/use", json={})
    assert r_use.status == 200
    assert (await r_use.json())["profile"]["active"] is True

    r_del = await client.delete(f"/api/logins/opencode/profiles/{p1}")
    assert r_del.status == 200
    assert len(logins.list_profiles("opencode")["opencode"]) == 1

    store.write_bytes(auth.host_key_path(), b"secret-host-key\n", mode=0o600)
    r_no = await client.post("/api/logins/apply", json={"tool": "hf", "payload": {"token": "hf_pushed"}})
    assert r_no.status == 403
    r_ok = await client.post("/api/logins/apply", json={"tool": "hf", "payload": {"token": "hf_pushed"}},
                             headers=auth.host_headers())
    assert r_ok.status == 200
    assert (config.HOME / ".cache" / "huggingface" / "token").read_text() == "hf_pushed"


async def test_export_sync_pulls_from_peer_and_applies_synced_profiles(client, monkeypatch):
    from deck.core import auth, store
    from deck.hosts import site

    store.write_bytes(auth.host_key_path(), b"secret-host-key\n", mode=0o600)
    fake_tools(monkeypatch, {"codex": 0})
    assert (await client.get("/api/logins/hf/export")).status == 403
    assert (await client.get("/api/logins/hf/export", headers=auth.host_headers())).status == 404

    monkeypatch.setattr(site, "order", lambda: [config.HOST_NAME, "laptop"])
    monkeypatch.setattr(site, "host_of", lambda name: {
        config.HOST_NAME: {"name": config.HOST_NAME, "url": "http://me", "current": True},
        "laptop": {"name": "laptop", "url": "http://laptop", "current": False},
    }.get(name))
    monkeypatch.setattr(host_list, "peers", lambda: [{"name": "laptop", "url": "http://laptop", "current": False}])

    pushed = []

    class Resp:
        def __init__(self, status, data):
            self.status, self._data = status, data

        async def json(self):
            return self._data

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class HTTP:
        async def close(self):
            pass

        def get(self, url, **_kw):
            if url == "http://laptop/api/logins/codex/export":
                return Resp(200, {"ok": True, "account": "me@example.com (plus)",
                                  "payload": {"auth_json": '{"OPENAI_API_KEY": "sk-from-laptop"}'}})
            return Resp(404, {})

        def post(self, url, json=None, **_kw):
            pushed.append((url, json))
            return Resp(200, {"ok": True})

    await client.app["peer_http"].close()
    client.app._state["peer_http"] = HTTP()

    r_sync = await client.post("/api/logins/sync", json={"tool": "codex"})
    assert r_sync.status == 200
    assert "codex" in (await r_sync.json())["results"]
    assert "sk-from-laptop" in (config.HOME / ".codex" / "auth.json").read_text()
    assert any(u == "http://laptop/api/logins/apply" and body.get("tool") == "codex" for u, body in pushed)

    # Catch-up when auth-profiles.json arrives on an offline host
    (config.HOME / ".codex" / "auth.json").unlink()
    assert "codex" in logins.apply_synced_profiles()
    assert "sk-from-laptop" in (config.HOME / ".codex" / "auth.json").read_text()



