"""Run bash tests/run.sh browser against a running Deck server.

Exercise the installed page in Chromium. Intercept all sockets and writes so the
test cannot send messages to an agent or edit the operator's preferences.
The timing includes two animation frames and checks for a pending row with
nonzero height. It does not measure first paint or message delivery.
"""
import os
import statistics
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


def run():
    with sync_playwright() as pw:
        cache = Path(os.getenv("LOCALAPPDATA", str(Path.home() / ".cache"))) / "ms-playwright"
        executable = next(cache.glob("chromium_headless_shell-*/**/chrome-headless-shell.exe"), None)
        browser = pw.chromium.launch(executable_path=executable)
        page = browser.new_page(viewport={"width": 1480, "height": 930}, service_workers="block")
        page.set_default_timeout(10000)
        saves = []

        def intercept(route):
            req = route.request
            path = urlsplit(req.url).path
            if req.method not in ("GET", "HEAD"):
                if req.method == "PUT" and path == "/api/settings":
                    saves.append(req.post_data_json)
                route.fulfill(json={})
            elif path == "/api/sessions/all":
                sessions = [{"name": name, "type": "claude", "deck": True, "chat": True, "running": True,
                                 "label": "Claude", "created": i} for i, name in enumerate(("alpha", "beta"), 1)]
                route.fulfill(json={"sync": {"rev": 1}, "hosts": [
                    {"name": "test", "online": True, "sessions": sessions}]})
            elif path == "/api/settings":
                route.fulfill(json={"tabs": ["test/alpha", "test/beta"], "agents": ["claude"], "agent": "claude"})
            elif path == "/api/hosts":
                route.fulfill(json={"current": "test", "hosts": [{"name": "test", "current": True}]})
            else:
                route.continue_()

        page.route("**/*", intercept)
        page.route_web_socket("**/*", lambda ws: ws.on_message(lambda msg: None))
        page.add_init_script("localStorage.setItem('deck-padcol','open')")
        page.goto("http://127.0.0.1:8787/?pc", wait_until="domcontentloaded", timeout=30000)
        rows = page.locator("#chips .chip[data-name]:visible")
        rows.nth(1).wait_for()
        page.locator("#hostbtn").click()
        assert page.locator("#settings").is_visible()
        assert page.get_by_text("Choose agent each time").count() == 0
        assert "Review" not in page.locator("#setplugins").inner_text()
        page.keyboard.press("Escape")
        page.locator("#layoutbtn").click()
        menu = page.locator("#tabmenu").element_handle()
        for direction in ("bigger", "smaller"):
            page.get_by_role("button", name=f"UI size {direction}", exact=True).click()
            assert menu.evaluate("node => node.isConnected"), "zoom replaced the open menu"
        page.keyboard.press("Escape")
        a, b = (rows.nth(i).bounding_box() for i in (1, 0))
        page.mouse.move(a["x"] + 25, a["y"] + 15)
        page.mouse.down()
        page.mouse.move(b["x"] + 25, b["y"] + 3, steps=10)
        page.mouse.up()
        page.wait_for_timeout(200)
        assert any(s.get("tabs") == ["test/beta", "test/alpha"] for s in saves), saves
        assert rows.first.get_attribute("data-name") == "test/beta"
        rows.first.click()
        page.locator("#msg").wait_for()
        delays = page.evaluate("""async () => {
          const box = document.querySelector('#msg'), form = document.querySelector('#say');
          const times = [];
          for (let i = 0; i < 5; i++) {
            box.value = 'browser latency probe ' + i;
            box.dispatchEvent(new Event('input', {bubbles: true}));
            const start = performance.now();
            form.requestSubmit();
            await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
            const row = [...document.querySelectorAll('.csending')].find(
              el => el.textContent.includes('browser latency probe ' + i));
            if (!row || !row.getBoundingClientRect().height) throw Error('No visible pending message');
            times.push(Math.round(performance.now() - start));
          }
          return times;
        }""")
        print("Submit through two animation frames, milliseconds", delays)
        assert statistics.median(delays) < 100
        browser.close()


if __name__ == "__main__":
    run()

