import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from deck import deck_mcp as dm
from deck.api.app import make_app
from deck.core import config
from deck.features import buttons, custom_ui
from deck.hosts import site

CSS = {"style.css": ":root:root { --accent: #2f9e6e; }"}
PNG = "iVBORw0KGgo="


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setattr(config, "UI_DIR", str(tmp_path / "work"))
    monkeypatch.setattr(custom_ui, "_reports", {})
    (tmp_path / "data").mkdir()
    return tmp_path


def test_save_needs_the_version_it_was_made_from_and_undo_goes_back(data):
    first = custom_ui.save("calm", {"name": "Calm", "files": CSS})
    assert (first["id"], first["name"], first["css"], first["js"], first["undo"]) == ("calm", "Calm", True, False, False)
    second = custom_ui.save("calm", {"name": "Calm", "base": first["version"], "files": {"ui.js": "export default () => {}"}})
    assert second["undo"] and second["js"] and not second["css"]
    for base in ("", first["version"]):
        with pytest.raises(custom_ui.Conflict):
            custom_ui.save("calm", {"name": "Calm", "base": base, "files": CSS})
    same = custom_ui.save("calm", {"name": "Calm", "base": second["version"], "files": {"ui.js": "export default () => {}"}})
    assert same["version"] == second["version"] and custom_ui.get("calm")["undo"], "saving the same files keeps the earlier version"
    assert custom_ui.undo("calm")["version"] == first["version"]
    assert custom_ui.get("calm")["files"] == CSS
    assert custom_ui.undo("calm")["version"] == second["version"], "undo again is redo"


def test_several_customs_copy_list_and_delete(data):
    assert custom_ui.listing() == []
    custom_ui.save("calm", {"name": "Calm", "files": CSS})
    custom_ui.save("busy", {"name": "busy board", "files": CSS})
    assert custom_ui.copy("calm")["id"] == "calm-2"
    assert custom_ui.copy("calm")["id"] == "calm-3"
    assert [x["name"] for x in custom_ui.listing()] == ["busy board", "Calm", "Calm 2", "Calm 3"]
    custom_ui.delete("calm")
    assert [x["id"] for x in custom_ui.listing()] == ["busy", "calm-2", "calm-3"]
    with pytest.raises(FileNotFoundError):
        custom_ui.get("calm")


@pytest.mark.parametrize("files", [
    {}, None, {"notes.json": "{}"}, {"style.css": " "}, {**CSS, "../x.css": "a"}, {**CSS, "a/b.css": "a"}, {**CSS, "x.html": "a"},
    {**CSS, "x.png": "not base64!"}, {**CSS, "n": 1}, {"style.css": "a" * (custom_ui.MAX_BYTES + 1)},
])
def test_files_that_are_refused(data, files):
    with pytest.raises(ValueError):
        custom_ui.save("calm", {"files": files})
    assert custom_ui.listing() == []


def test_ids_cannot_leave_the_folder_and_there_is_a_cap(data):
    for uid in ("../settings", "A", "", "a/b", "x" * 41):
        with pytest.raises(ValueError):
            custom_ui.save(uid, {"files": CSS})
    for n in range(custom_ui.MAX_CUSTOMS):
        custom_ui.save(f"u{n}", {"files": CSS})
    for more in (lambda: custom_ui.save("extra", {"files": CSS}), lambda: custom_ui.copy("u1")):
        with pytest.raises(ValueError, match="delete one first"):
            more()


def test_customs_reach_another_host_and_deletions_too(data, monkeypatch):
    def on(name):
        (data / name).mkdir(exist_ok=True)
        monkeypatch.setattr(config, "DATA", data / name)

    on("a")
    custom_ui.save("calm", {"name": "Calm", "files": CSS})
    copy = site.snapshot()
    on("b")
    assert custom_ui.listing() == []
    site.restore(copy)
    assert custom_ui.get("calm")["files"] == CSS
    on("a")
    custom_ui.delete("calm")
    copy = site.snapshot()
    on("b")
    site.restore(copy)
    assert custom_ui.listing() == []


async def test_api_saves_serves_switches_and_deletes(data):
    async with TestClient(TestServer(make_app())) as c:
        r = await c.put("/api/custom-ui/calm", json={"name": "Calm", "files": {**CSS, "dot.png": PNG}})
        assert r.status == 200, await r.text()
        version = (await r.json())["version"]
        assert (await c.put("/api/custom-ui/calm", json={"files": CSS})).status == 409
        assert (await c.put("/api/custom-ui/bad", json={"files": {"x.exe": ""}})).status == 400

        r = await c.get(f"/api/custom-ui/calm/{version}/style.css")
        assert r.status == 200 and r.content_type == "text/css" and await r.text() == CSS["style.css"]
        r = await c.get(f"/api/custom-ui/calm/{version}/dot.png")
        assert r.content_type == "image/png" and (await r.read()).startswith(b"\x89PNG")
        assert (await c.get("/api/custom-ui/calm/000000000000/style.css")).status == 404

        assert (await c.put("/api/settings", json={"customui": "../x"})).status == 400
        assert (await c.put("/api/settings", json={"customui": "calm"})).status == 200
        prefs = await (await c.get("/api/settings")).json()
        assert prefs["customui"] == "calm" and [x["id"] for x in prefs["custom_uis"]] == ["calm"]
        listed = await (await c.get("/api/custom-ui")).json()
        assert listed["using"] == "calm" and listed["folder"] == config.UI_DIR

        await c.post("/api/custom-ui/calm/report", json={"version": version, "ok": False, "error": "boom", "page": "PC"})
        rows = (await (await c.post("/api/custom-ui/calm/report", json={})).json())["reports"]
        assert rows == [{"version": version, "ok": False, "error": "boom", "page": "PC"}]

        assert (await c.delete("/api/custom-ui/calm")).status == 200
        prefs = await (await c.get("/api/settings")).json()
        assert prefs["customui"] == "" and prefs["custom_uis"] == [], "deleting the one in use goes back to Default"


def test_the_agent_prompt_names_the_interface(data):
    custom_ui.save("calm", {"name": "Calm", "files": CSS})
    changed, new = buttons.ui_button("make it green", ui="calm")["text"], buttons.ui_button("make it green")["text"]
    assert "make it green" in changed and "Change the custom interface `calm`" in changed
    assert "make it green" in new and "Make a new custom interface" in new
    with pytest.raises(FileNotFoundError):
        buttons.ui_button("x", ui="gone")


class LocalClient(dm.DeckClient):
    """Answers the tool's requests from the storage module, as the API does."""
    def __init__(self):
        super().__init__(base_url="http://127.0.0.1:8787", session="s1", host="a", retry_delay=0.0)
        self.settings = {}

    def _request(self, method, path, body=None, **_kw):
        parts = path.strip("/").split("/")[1:]
        try:
            if parts == ["settings"]:
                self.settings.update(body)
                out = {}
            elif parts == ["custom-ui"]:
                out = {"using": "", "folder": config.UI_DIR, "customs": custom_ui.listing()}
            elif parts[-1] == "report":
                out = {"reports": custom_ui.report(parts[1], body)}
            else:
                out = custom_ui.save(parts[1], body) if method == "PUT" else custom_ui.get(parts[1])
        except custom_ui.Conflict as e:
            return 409, json.dumps({"error": str(e)})
        except (OSError, ValueError) as e:
            return 404, json.dumps({"error": str(e)})
        return 200, json.dumps(out)


def test_an_agent_makes_opens_changes_and_checks_one_with_the_tool(data):
    cli, folder = LocalClient(), data / "work" / "calm"

    def ui(action, **a):
        return cli.call("custom_ui", {"action": action, **a})

    assert "export default function (deck)" in ui("guide")
    folder.mkdir(parents=True)
    (folder / "style.css").write_text(CSS["style.css"], encoding="utf-8")
    (folder / "dot.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    assert "Saved Calm (calm)" in ui("save", id="calm", name="Calm", description="Green")
    assert custom_ui.get("calm")["files"]["dot.png"] == PNG

    (folder / "ui.js").write_text("export default () => {}\n", encoding="utf-8")
    ui("save", id="calm")
    doc = custom_ui.get("calm")
    assert (doc["name"], doc["description"], doc["js"]) == ("Calm", "Green", True), "a second save keeps the name"

    custom_ui.save("calm", {"name": "Calm", "base": doc["version"], "files": {"style.css": "b{}"}})
    (folder / "style.css").write_text("mine{}", encoding="utf-8")
    with pytest.raises(Exception, match="open it again"):
        ui("save", id="calm")
    assert "before-" in ui("open", id="calm")
    assert (folder / "style.css").read_text(encoding="utf-8") == "b{}"
    assert next(folder.glob("before-*/style.css")).read_text(encoding="utf-8") == "mine{}", "unsaved edits are kept"
    ui("save", id="calm")

    ui("use", id="calm")
    assert cli.settings == {"customui": "calm"}
    assert "?ui=calm" in ui("check", id="calm")
    custom_ui.report("calm", {"version": custom_ui.get("calm")["version"], "ok": True, "page": "PC"})
    assert json.loads(ui("check", id="calm"))[0]["ok"] is True
    ui("use", id="default")
    assert cli.settings == {"customui": ""}
    with pytest.raises(Exception, match="no custom interface"):
        ui("use", id="nope")
    with pytest.raises(ValueError):
        ui("save")
