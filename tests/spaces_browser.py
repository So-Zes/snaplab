"""Spaces in a real Chrome against the real server (Playwright, channel "chrome"). Not part of the unit suite.

    python tests/spaces_browser.py [--out <folder for screenshots>] [--port 18560] [--keep]

Starts tools/spaces_browser_fixture.py (scripted model, no API calls) with a fresh data folder, pairs a phone-sized
browser, and checks: the Spaces tab, Home and dashboard pins, a space's app in its sandboxed frame (opaque origin, no
network, no cookies, no storage), writes from the app and from another device, dark mode, the version banner, the
widget link (read-only, revocable, no cookie needed) and the Scriptable script. Screenshots go to --out.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OWNER = {"Tailscale-User-Login": "demo@example.com"}


def start_fixture(data: Path, port: int, lang: str):
    env = {k: v for k, v in os.environ.items() if not any(s in k.upper() for s in ("KEY", "TOKEN", "SECRET", "PASSWORD"))}
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen([sys.executable, "-u", str(ROOT / "tools" / "spaces_browser_fixture.py"), "--data", str(data),
                             "--port", str(port), "--lang", lang], cwd=ROOT, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8")
    end = time.time() + 60
    while time.time() < end:
        line = proc.stdout.readline()
        if line.startswith("PAIR "):
            return proc, line.split(" ", 1)[1].strip()
        if not line and proc.poll() is not None:
            break
    proc.kill()
    raise SystemExit("the fixture did not start")


def app_frame(page, sid: str, ready: str):
    """The space's frame inside SnapLab's page, once its app has drawn `ready`."""
    end = time.time() + 20
    while time.time() < end:
        el = page.query_selector("iframe.spaces-frame")
        fr = el.content_frame() if el else None
        if fr and f"/spaces/{sid}/frame" in fr.url:
            try:
                fr.wait_for_selector(ready, timeout=3000)
                return fr
            except Exception:  # noqa: BLE001 - the frame was replaced while loading; look again
                pass
        time.sleep(0.1)
    raise AssertionError(f"the frame of {sid} did not load")


def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(os.environ.get("SNAPLAB_SHOTS") or tempfile.gettempdir()) / "spaces-shots"))
    ap.add_argument("--port", type=int, default=18560)
    ap.add_argument("--lang", default="en")
    ap.add_argument("--data-root", default=str(Path.home() / "sv" / "v13-f"))
    ap.add_argument("--keep", action="store_true", help="keep the data folder")
    a = ap.parse_args()
    from playwright.sync_api import sync_playwright
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    data = Path(a.data_root) / f"browser-{a.lang}-{int(time.time())}"
    data.parent.mkdir(parents=True, exist_ok=True)
    proc, pair = start_fixture(data, a.port, a.lang)
    base = f"http://127.0.0.1:{a.port}"
    checks = []

    def ok(cond, what):
        checks.append((bool(cond), what))
        print(("ok   " if cond else "FAIL ") + what, flush=True)

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            phone = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True,
                                        extra_http_headers=OWNER, locale="ja-JP" if a.lang == "ja" else "en-US")
            page = phone.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            frame_headers = {}
            page.on("response", lambda r: frame_headers.setdefault("csp", r.headers.get("content-security-policy", ""))
                    if "/frame?" in r.url and r.status == 200 else None)
            page.goto(pair)
            page.click("#pair-go")
            page.wait_for_url(base + "/", timeout=15000)
            page.wait_for_selector(".tabbar")
            ok(page.locator(".tabbar:not(.rail-only) .tab").count() == 4, "the tab bar has four tabs (Spaces added)")
            page.wait_for_selector(".spaces-home .spaces-tile")
            ok(page.locator(".spaces-home .spaces-tile").count() == 2, "Home shows the two spaces pinned there")
            page.screenshot(path=str(out / f"{a.lang}-1-home.png"))

            page.click('[data-tab="spaces"]')
            page.wait_for_selector(".spaces-grid .spaces-tile")
            page.wait_for_selector(".spaces-template")
            ok(page.locator(".spaces-grid .spaces-tile").count() == 3, "the Spaces screen lists three spaces")
            ok(page.locator(".spaces-template").count() == 3, "three templates are offered")
            no_scroll = page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            ok(no_scroll, "the Spaces screen has no sideways scroll at phone width")
            page.screenshot(path=str(out / f"{a.lang}-2-spaces.png"), full_page=True)

            spaces = page.evaluate("fetch('/api/spaces').then(r => r.json())")["spaces"]
            by_tpl = {s["template"]: s for s in spaces}
            tracker = by_tpl["tracker"]
            page.click(f'.spaces-grid a[href="#/space/{tracker["id"]}"]')
            f = app_frame(page, tracker["id"], "#saved")
            f.wait_for_function("document.getElementById('saved').textContent.length > 0")
            ok("420" in f.inner_text("#saved"), "the tracker app shows the saved amount from the data")
            sandbox = f.evaluate("""async () => {
              const out = { origin: self.origin };
              try { out.cookie = document.cookie; } catch (e) { out.cookie = 'blocked'; }
              try { localStorage.setItem('x', '1'); out.storage = 'open'; } catch (e) { out.storage = 'blocked'; }
              try { await fetch('/api/bootstrap'); out.fetch = 'open'; } catch (e) { out.fetch = 'blocked'; }
              try { parent.document.title; out.parent = 'open'; } catch (e) { out.parent = 'blocked'; }
              return out; }""")
            ok(sandbox["origin"] == "null", f"the app runs in an opaque origin ({sandbox['origin']})")
            ok(sandbox["cookie"] in ("", "blocked"), "the app cannot read SnapLab's cookie")
            ok(sandbox["storage"] == "blocked", "the app has no localStorage")
            ok(sandbox["fetch"] == "blocked", "the app cannot call SnapLab's API (its own origin; https services only)")
            ok(sandbox["parent"] == "blocked", "the app cannot reach SnapLab's page")
            page.screenshot(path=str(out / f"{a.lang}-3-tracker.png"))

            # the user adds an amount in the app: it shows at once and is saved on the PC
            f.fill("#amount", "80")
            f.fill("#note", "Coins")
            f.click("#add-btn")
            f.wait_for_function("document.getElementById('saved').textContent.includes('500')")
            ok(True, "the app updates at once after the user adds an amount")
            time.sleep(0.6)
            d = page.evaluate(f"fetch('/api/spaces/{tracker['id']}/data').then(r => r.json())")
            ok(len(d["data"]["entries"]) == 3 and d["rev"] >= 3, "the new entry was saved on the PC")

            # another device (or a bot) changes the data: the open app follows
            page.evaluate(f"""fetch('/api/spaces/{tracker['id']}/data', {{method: 'POST', headers: {{'Content-Type': 'application/json', 'X-SnapLab': '1'}},
              body: JSON.stringify({{ops: [{{op: 'append', path: 'entries', value: {{id: 'x9', amount: 500, note: 'From the bot', date: '2026-12-01'}}}}]}})}})""")
            f.wait_for_function("document.getElementById('saved').textContent.includes('1,000') || document.getElementById('saved').textContent.includes('1000')", timeout=10000)
            ok(True, "a change from elsewhere reaches the open app (live events)")
            ok("100%" in f.inner_text("#pct") or a.lang != "en", "the ring shows the goal reached (the English sample goal is 1,000)")

            # a new version while the app is open: a banner offers to reload
            page.evaluate(f"""fetch('/api/spaces/{tracker['id']}', {{method: 'POST', headers: {{'Content-Type': 'application/json', 'X-SnapLab': '1'}}, body: JSON.stringify({{name: 'Okinawa trip 2027'}})}})""")
            page.wait_for_function("document.querySelector('.spaces-title span:last-child').textContent.includes('2027')")
            ok(True, "a rename shows in the open space's header")

            # the menu: pins, widget link
            page.click('.top-actions button[aria-label]:last-child')
            page.wait_for_selector(".sheet.in .spaces-menu")
            page.screenshot(path=str(out / f"{a.lang}-4-menu.png"))
            page.click(".sheet.in .spaces-menu-row:has(.ic) >> nth=2")
            page.wait_for_selector(".sheet.in .spaces-seg")
            page.click(".sheet.in .spaces-seg button[data-p='iphone']")
            page.locator(".sheet.in button.btn.primary.wide").last.click()
            page.wait_for_selector(".sheet.in .spaces-steps")
            page.screenshot(path=str(out / f"{a.lang}-5-widget-iphone.png"), full_page=False)
            widgets = page.evaluate("fetch('/api/widgets').then(r => r.json())")
            ok(len(widgets["widgets"]) == 1 and "digest" not in json.dumps(widgets), "a widget link was made and its token is never listed")
            code = page.locator(".sheet.in .spaces-copy code").first.inner_text()
            ok("/widget/" in code and code.endswith(".json"), "the sheet shows the widget's link")
            status, body, headers = get(code, OWNER)
            payload = json.loads(body) if status == 200 else {}
            if status != 200:
                print("widget answer", status, body[:300])
            ok(status == 200 and payload.get("kind") == "space" and payload["card"]["type"] == "progress", "the widget link answers without a cookie")
            ok(headers.get("Cache-Control") == "no-store", "the widget answer is not cached (KWGT)")
            ok(payload.get("open_url", "").endswith("#/space/" + tracker["id"]), "the widget opens the space when tapped")
            ok(get(code)[0] == 403, "the widget link still needs the tailnet owner")
            page.click(".sheet.in .spaces-seg button[data-p='android']")
            page.wait_for_selector(".sheet.in .spaces-copy-list")
            ok("$wg(" in page.locator(".sheet.in .spaces-copy-list code").first.inner_text(), "the Android steps show KWGT formulas")
            page.screenshot(path=str(out / f"{a.lang}-6-widget-android.png"))
            page.keyboard.press("Escape")
            page.keyboard.press("Escape")

            # opened on its own (not in SnapLab's frame) the space is refused
            top = phone.new_page()
            r = top.goto(f"{base}/spaces/{tracker['id']}/frame")
            ok(r.status == 403, "a space's document opened on its own is refused")
            csp = frame_headers.get("csp", "")
            top.close()

            # the other two templates
            for tpl in ("planner", "board"):
                page.goto(f"{base}/#/space/{by_tpl[tpl]['id']}")
                fr = app_frame(page, by_tpl[tpl]["id"], "#title")
                fr.wait_for_function("document.getElementById('title').textContent.length > 0")
                ok(True, f"the {tpl} app opens")
                time.sleep(0.4)
                page.screenshot(path=str(out / f"{a.lang}-7-{tpl}.png"))
            board_frame = fr
            board_frame.fill(".col >> nth=0 >> input", "Order the oven")
            board_frame.press(".col >> nth=0 >> input", "Enter")
            board_frame.wait_for_function("document.querySelectorAll('.card').length === 4")
            ok(True, "a card added on the board shows at once")

            # dashboard: pinned space cards, the phone button on a bot's card
            page.goto(base + "/#/dashboard")
            page.wait_for_selector(".spaces-card")
            ok(page.locator(".spaces-card").count() == 2, "the dashboard shows the two spaces pinned there")
            ok(page.locator(".spaces-card-phone").count() >= 1, "a bot's dashboard card offers Add to the phone's home screen")
            page.screenshot(path=str(out / f"{a.lang}-8-dashboard.png"), full_page=True)

            # dark mode reaches the app
            page.emulate_media(color_scheme="dark")
            page.goto(f"{base}/#/space/{tracker['id']}")
            fr = app_frame(page, tracker["id"], "#saved")
            time.sleep(0.4)
            ok(fr.evaluate("document.documentElement.dataset.theme") == "dark", "the app follows SnapLab's dark theme")
            page.screenshot(path=str(out / f"{a.lang}-9-tracker-dark.png"))
            page.emulate_media(color_scheme="light")

            # a PC-sized window
            pc = browser.new_context(viewport={"width": 1280, "height": 860}, extra_http_headers=OWNER)
            pc.add_cookies(phone.cookies())
            p2 = pc.new_page()
            p2.goto(base + "/#/spaces")
            p2.wait_for_selector(".spaces-grid .spaces-tile")
            p2.screenshot(path=str(out / f"{a.lang}-10-pc-spaces.png"))
            p2.goto(f"{base}/#/space/{by_tpl['board']['id']}")
            p2.wait_for_selector("iframe.spaces-frame")
            time.sleep(1.0)
            p2.screenshot(path=str(out / f"{a.lang}-11-pc-board.png"))
            pc.close()

            ok("sandbox allow-scripts" in csp and "connect-src https:" in csp and "allow-same-origin" not in csp,
               "the frame's policy sandboxes it in its own origin; https services are allowed (spaces.web, on by default)")
            ok(not errors, "no script errors on SnapLab's page: " + "; ".join(errors[:3]))
            browser.close()
    finally:
        proc.kill()
        proc.wait(timeout=10)
        if not a.keep:
            shutil.rmtree(data, ignore_errors=True)
    failed = [w for good, w in checks if not good]
    print(f"\n{len(checks) - len(failed)} of {len(checks)} checks passed; screenshots in {out}")
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
