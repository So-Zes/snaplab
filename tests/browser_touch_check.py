"""The browser panel, Settings > Logins and the outbound notice in a real Chrome (Playwright, channel "chrome"):
a phone with touch (portrait and landscape) and a PC, against SnapLab's real server and tests/fake_cdp_worker.py
standing in for the workspace's Chrome. No model, no workspace, no real site or password.

Run: python tests/browser_touch_check.py [--port 18550] [--data DIR] [--shots DIR]
Screenshots go to --shots. Exit code 0 when every check passed.
"""
import argparse
import http.client
import json
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import fake_credentials, make_app, onboard  # noqa: E402
from snaplab import credentials  # noqa: E402
from snaplab.browser_live import LiveBrowsers  # noqa: E402
from snaplab.harnesses import remote  # noqa: E402
from snaplab.server import make_server  # noqa: E402

FAKE = str(Path(__file__).with_name("fake_cdp_worker.py"))
SID = "s-0000abcd"
SECRET = "Touch-Canary-pw-55120!"
checks = []


def check(name, ok, detail=""):
    checks.append((name, bool(ok)))
    print(("ok   " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""), flush=True)


def page_jpeg(path: Path):
    """A login page to look at (drawn with Pillow), so the screenshots show something real."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (1000, 500), "#f6f7fb")
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 1000, 60], fill="#2f6fed")
    d.text((24, 22), "Example Shop", fill="white")
    d.rectangle([300, 110, 700, 430], fill="white", outline="#d0d4e0")
    d.text((330, 130), "Sign in", fill="#111")
    for y, label in ((180, "Email"), (260, "Password")):
        d.text((330, y), label, fill="#555")
        d.rectangle([330, y + 20, 670, y + 56], outline="#9aa3b5")
    d.rectangle([330, 360, 670, 400], fill="#2f6fed")
    d.text((470, 373), "Sign in", fill="white")
    img.save(path, "JPEG", quality=80)


def wait_for(fn, timeout=10.0):
    """Poll a check that reads the page with evaluate (the app's CSP refuses Playwright's wait_for_function)."""
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.1)
    raise AssertionError("timed out waiting")


def log_lines(path):
    try:
        return [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines()]
    except OSError:
        return []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18550)
    scratch = Path(tempfile.gettempdir()) / "snaplab-touch-check"
    ap.add_argument("--data", default=str(scratch / "data"), help="a folder for the throwaway installation")
    ap.add_argument("--shots", default=str(scratch / "shots"), help="where the screenshots go")
    a = ap.parse_args()
    if not 18550 <= a.port <= 18559:
        raise SystemExit("use a port from 18550 to 18559")
    base = Path(a.data)
    base.mkdir(parents=True, exist_ok=True)
    shots = Path(a.shots)
    shots.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="run-", dir=base))
    jpeg = work / "page.jpg"
    page_jpeg(jpeg)
    log = work / "browser.log"
    saved = {}
    from playwright.sync_api import sync_playwright
    with fake_credentials(), \
         patch.object(credentials, "write_credential", lambda t, v: saved.__setitem__(t, v)), \
         patch.object(credentials, "read_credential", lambda t: saved.get(t)), \
         patch.object(credentials, "delete_credential", lambda t: saved.pop(t, None)), \
         patch("snaplab.gitops.available", return_value=False), \
         patch.object(LiveBrowsers, "connect_config", lambda self_, sid, stack, host: ({"host_addresses": []}, None, None, None)), \
         patch.object(remote, "ssh_command", lambda cfg, x, y: [sys.executable, FAKE, str(log), "url=https://shop.example.com/login", f"jpeg={jpeg}"]):
        app, _, _ = make_app(tmp=str(work / "app"), local_mode=True, listen_port=a.port)
        onboard(app)
        app.store.update_settings(tour_done=True)
        project = app.create_project(name="Shop work")
        app.store.save_session({"id": SID, "project": project["id"], "harness": "codex", "execution_backend": "wsl",
                                "title": "Shop order", "status": "done"})
        app.logins.save({"site": "Shop", "patterns": ["shop.example.com"], "username": "alice@example.com", "password": SECRET})
        app.outbound.judge = lambda item, cancel=None, quick=False: ("block", "a password would go into a public post")
        server = make_server(app, "127.0.0.1", a.port)
        app.public_url = f"http://127.0.0.1:{a.port}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        origin = app.public_url

        def cookie():
            token, _ = app.auth.new_pairing("touch-check", 1)
            conn = http.client.HTTPConnection("127.0.0.1", a.port, timeout=10)
            conn.request("POST", "/api/pair", json.dumps({"token": token}), {"Content-Type": "application/json", "X-SnapLab": "1", "Origin": origin})
            r = conn.getresponse()
            r.read()
            name, value = r.getheader("Set-Cookie").split(";", 1)[0].split("=", 1)
            return {"name": name, "value": value, "url": origin}

        def sent(method, since=0, **match):
            return [m for m in log_lines(log)[since:] if m.get("method") == method
                    and all((m.get("params") or {}).get(k) == v for k, v in match.items())]

        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="chrome", headless=True)
                # ---------------------------------------------------------------- a phone, portrait
                phone = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=3, is_mobile=True,
                                            has_touch=True, locale="en-US")
                phone.add_cookies([cookie()])
                phone.add_init_script("try { localStorage.setItem('snaplab.browser', JSON.stringify({layout: 'desktop'})) } catch (e) {}")
                p = phone.new_page()
                errors = []
                p.on("pageerror", lambda e: errors.append(str(e)))
                p.goto(origin + "/#/browser/" + SID)
                p.wait_for_selector(".bp-stage.drive-host", timeout=20000)
                wait_for(lambda: p.evaluate("document.querySelector('.bp-canvas').width === 1000"))
                time.sleep(0.5)
                m = p.evaluate("""() => { const r = (s) => document.querySelector(s).getBoundingClientRect();
                  return {sw: document.documentElement.scrollWidth, iw: innerWidth, ih: innerHeight, stage: r('.bp-stage'),
                          compose: r('.bp-compose'), keys: r('.bp-keys'), drive: document.querySelector('.bp-drive').textContent,
                          fill: !document.querySelector('.bp-fill').classList.contains('hide')}; }""")
                check("phone: no sideways scrolling", m["sw"] <= m["iw"], m)
                check("phone: the page takes most of the screen", m["stage"]["height"] > 0.45 * m["ih"], m["stage"])
                check("phone: typing bar and key row are on screen", m["compose"]["bottom"] <= m["ih"] and m["keys"]["bottom"] <= m["ih"] + 1, m)
                check("phone: says who drives", m["drive"].startswith("You are driving"), m["drive"])
                check("phone: Fill login is offered", m["fill"])
                p.screenshot(path=str(shots / "phone-portrait.png"))
                stage = m["stage"]
                cx, cy = stage["x"] + stage["width"] / 2, stage["y"] + stage["height"] / 2
                cdp = phone.new_cdp_session(p)

                def touch(kind, points):
                    cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [{"x": x, "y": y, "id": i} for i, (x, y) in enumerate(points)]})

                # a small (desktop) page: a single tap clicks after a moment; a double tap zooms in
                n = len(log_lines(log))
                p.touchscreen.tap(cx, cy)
                time.sleep(0.6)
                presses = sent("Input.dispatchMouseEvent", n, type="mousePressed")
                check("phone: a tap clicks where it lands", presses and abs(presses[0]["params"]["x"] - 500) < 15 and abs(presses[0]["params"]["y"] - 250) < 15,
                      presses[:1])
                check("phone: a ring shows the tap", p.evaluate("document.querySelector('.bp-marker').classList.contains('on')"))
                label = p.evaluate("document.querySelector('.bp-compose-label').textContent")
                check("phone: the bar says which field it types into", "Email" in label, label)
                n = len(log_lines(log))
                p.touchscreen.tap(cx, cy)
                time.sleep(0.08)
                p.touchscreen.tap(cx, cy)
                time.sleep(0.5)
                zoom = p.evaluate("document.querySelector('.bp-zoomtag').textContent")
                check("phone: a double tap zooms into a small page", not p.evaluate("document.querySelector('.bp-zoomtag').classList.contains('hide')"), zoom)
                check("phone: the zooming double tap clicks nothing", not sent("Input.dispatchMouseEvent", n, type="mousePressed"))
                p.screenshot(path=str(shots / "phone-zoomed.png"))
                p.click(".bp-zoomtag")
                # one finger scrolls the page
                n = len(log_lines(log))
                touch("touchStart", [(cx, cy + 80)])
                for i in range(1, 9):
                    touch("touchMove", [(cx, cy + 80 - i * 25)])
                    time.sleep(0.016)
                touch("touchEnd", [])
                time.sleep(0.6)
                wheel = sum(w["params"].get("deltaY", 0) for w in sent("Input.dispatchMouseEvent", n, type="mouseWheel"))
                check("phone: a swipe scrolls the page", wheel > 150, wheel)
                # two fingers zoom the picture
                touch("touchStart", [(cx - 30, cy), (cx + 30, cy)])
                for i in range(1, 8):
                    touch("touchMove", [(cx - 30 - i * 15, cy), (cx + 30 + i * 15, cy)])
                    time.sleep(0.016)
                touch("touchEnd", [])
                time.sleep(0.3)
                check("phone: a pinch zooms the picture", not p.evaluate("document.querySelector('.bp-zoomtag').classList.contains('hide')"))
                p.click(".bp-zoomtag")
                # a long press opens the menu; Right-click is a right click
                touch("touchStart", [(cx, cy)])
                time.sleep(0.8)
                held = p.evaluate("document.querySelector('.bp-menu').className")
                touch("touchEnd", [])
                time.sleep(0.2)
                check("phone: a long press opens the menu", p.is_visible(".bp-menu"),
                      f"while held: {held}; after: {p.evaluate('document.querySelector(`.bp-menu`).className')}")
                n = len(log_lines(log))
                p.tap(".bp-menu-item >> nth=0")
                time.sleep(0.4)
                check("phone: the menu's right click", sent("Input.dispatchMouseEvent", n, type="mousePressed", button="right"))
                # the typing bar: Enter that finishes a Japanese conversion stays; Enter sends
                n = len(log_lines(log))
                p.fill(".bp-compose", "山田 太郎")
                p.dispatch_event(".bp-compose", "keydown", {"key": "Enter", "isComposing": True, "keyCode": 229})
                time.sleep(0.3)
                check("phone: Enter inside an IME conversion sends nothing", not sent("Input.insertText", n))
                p.press(".bp-compose", "Enter")
                time.sleep(0.4)
                check("phone: Enter sends the bar's text", [x["params"]["text"] for x in sent("Input.insertText", n)] == ["山田 太郎"])
                n = len(log_lines(log))
                p.tap(".bp-key[data-key='Tab']")
                time.sleep(0.3)
                check("phone: the key row's Tab", sent("Input.dispatchKeyEvent", n, type="rawKeyDown", key="Tab"))
                # the options: lay the page out for this phone; the picture changes to the phone's size
                p.tap(".bp-more")
                p.wait_for_selector(".sheet .seg button")
                p.tap(".sheet .bp-opt >> nth=0 >> button >> nth=0")
                time.sleep(0.8)
                over = sent("Emulation.setDeviceMetricsOverride")
                check("phone: the page is laid out for this phone", over and over[-1]["params"]["mobile"] and abs(over[-1]["params"]["width"] - stage["width"]) < 8,
                      over[-1:] if over else None)
                p.click(".sheet-head .icon-btn")
                time.sleep(0.5)
                n = len(log_lines(log))
                t0 = time.time()
                p.touchscreen.tap(cx, cy)
                time.sleep(0.15)
                check("phone: on a phone-sized page a tap clicks at once", sent("Input.dispatchMouseEvent", n, type="mousePressed"),
                      f"{time.time() - t0:.2f}s")
                p.screenshot(path=str(shots / "phone-phone-layout.png"))
                # Fill login
                n = len(log_lines(log))
                p.tap(".bp-fill")
                p.wait_for_selector(".bp-login.here")
                p.screenshot(path=str(shots / "phone-fill-login.png"))
                p.tap(".bp-login.here")
                p.wait_for_selector(".toast")
                time.sleep(0.3)
                typed = [x["params"]["text"] for x in sent("Input.insertText", n)]
                check("phone: Fill login types the saved login into the page", typed == ["alice@example.com", SECRET], typed)
                check("phone: the secret never reaches the page of SnapLab", SECRET not in p.content())
                # landscape
                p.set_viewport_size({"width": 844, "height": 390})
                time.sleep(0.8)
                m = p.evaluate("""() => { const r = (s) => document.querySelector(s).getBoundingClientRect();
                  return {sw: document.documentElement.scrollWidth, iw: innerWidth, ih: innerHeight, stage: r('.bp-stage'),
                          compose: r('.bp-compose'), control: r('.bp-fill')}; }""")
                check("landscape: no sideways scrolling", m["sw"] <= m["iw"], m)
                check("landscape: the page keeps most of the height", m["stage"]["height"] > 0.4 * m["ih"], m["stage"])
                check("landscape: the typing bar stays on screen", m["compose"]["bottom"] <= m["ih"], m["compose"])
                p.screenshot(path=str(shots / "phone-landscape.png"))
                over = sent("Emulation.setDeviceMetricsOverride")
                check("landscape: the page is laid out again for the turned phone", over and over[-1]["params"]["width"] > 600, over[-1:] if over else None)
                # Settings > Logins on the phone
                p.set_viewport_size({"width": 390, "height": 844})
                p.goto(origin + "/#/settings/logins")
                p.wait_for_selector("#set-logins .logins-row")
                p.tap("#set-logins .logins-add")
                p.wait_for_selector(".sheet input")
                inputs = p.locator(".sheet .input")
                inputs.nth(0).fill("Bank")
                inputs.nth(1).fill("bank.example")
                inputs.nth(2).fill("alice")
                inputs.nth(3).fill(SECRET + "-bank")
                p.screenshot(path=str(shots / "phone-add-login.png"))
                p.tap(".sheet .btn.primary")
                wait_for(lambda: p.evaluate("document.querySelectorAll('#set-logins .logins-row').length === 2"))
                check("settings: a login is added from the phone", saved.get(next(k for k in saved if "password" in k and saved[k].endswith("-bank")), ""))
                check("settings: no password is shown", SECRET not in p.content())
                p.locator("#set-logins").scroll_into_view_if_needed()
                p.screenshot(path=str(shots / "phone-logins.png"))
                # the outbound notice and Allow
                threading.Thread(target=lambda: _try(lambda: app.outbound.check("post", "https://forum.example/t/1", f"password: {SECRET}x",
                                                                               actor={"bot_name": "Marlin"})), daemon=True).start()
                p.wait_for_selector(".obc-notice.in", timeout=10000)
                time.sleep(0.4)
                p.screenshot(path=str(shots / "phone-outbound-notice.png"))
                p.tap(".obc-notice .btn.primary")
                try:
                    wait_for(lambda: app.outbound.decisions()[0]["status"] == "allowed", 5)
                except AssertionError:
                    pass
                check("outbound: the notice's Allow allows it", app.outbound.decisions()[0]["status"] == "allowed",
                      app.outbound.decisions()[:2])
                check("phone: no script errors", not errors, errors)
                phone.close()

                # ---------------------------------------------------------------- a PC
                pc = browser.new_context(viewport={"width": 1280, "height": 800}, locale="en-US")
                pc.grant_permissions(["clipboard-read", "clipboard-write"], origin=origin)
                pc.add_cookies([cookie()])
                q = pc.new_page()
                errors = []
                q.on("pageerror", lambda e: errors.append(str(e)))
                q.goto(origin + "/#/browser/" + SID)
                q.wait_for_selector(".bp-stage.drive-host", timeout=20000)
                time.sleep(1)
                over = sent("Emulation.setDeviceMetricsOverride")
                box = q.evaluate("(() => { const r = document.querySelector('.bp-stage').getBoundingClientRect(); return {x: r.x, y: r.y, w: r.width, h: r.height}; })()")
                check("pc: the page is laid out at the panel's size", over and not over[-1]["params"]["mobile"] and abs(over[-1]["params"]["width"] - box["w"]) < 8,
                      over[-1:] if over else None)
                q.screenshot(path=str(shots / "pc.png"))
                n = len(log_lines(log))
                q.mouse.click(box["x"] + box["w"] / 2, box["y"] + box["h"] / 2)
                q.keyboard.press("Control+a")
                q.keyboard.type("ab")
                q.keyboard.press("F12")
                time.sleep(0.5)
                keys = [(k["params"]["type"], k["params"]["key"], k["params"].get("text"), tuple(k["params"].get("commands") or ()))
                        for k in sent("Input.dispatchKeyEvent", n) if k["params"]["type"] != "keyUp"]
                check("pc: shortcuts and keys go to the page", ("rawKeyDown", "a", None, ("selectAll",)) in keys and ("keyDown", "a", "a", ()) in keys
                      and ("keyDown", "b", "b", ()) in keys and ("rawKeyDown", "F12", None, ()) in keys, keys)
                q.keyboard.press("Control+c")
                time.sleep(0.6)
                check("pc: Ctrl+C copies the page's selection to this PC", q.evaluate("navigator.clipboard.readText()") == "copied words")
                n = len(log_lines(log))
                q.mouse.wheel(0, 300)
                time.sleep(0.4)
                check("pc: the wheel scrolls the page", sent("Input.dispatchMouseEvent", n, type="mouseWheel"))
                n = len(log_lines(log))
                q.mouse.move(box["x"] + 100, box["y"] + 100)
                q.mouse.down()
                for i in range(10):
                    q.mouse.move(box["x"] + 100 + i * 20, box["y"] + 100)
                q.mouse.up()
                time.sleep(0.4)
                drag = sent("Input.dispatchMouseEvent", n, type="mouseMoved")
                check("pc: a drag moves with the button held", any(d["params"].get("buttons") == 1 for d in drag), len(drag))
                q.keyboard.down("Control")
                q.mouse.wheel(0, -400)
                q.keyboard.up("Control")
                time.sleep(0.3)
                check("pc: Ctrl+wheel zooms the picture", not q.evaluate("document.querySelector('.bp-zoomtag').classList.contains('hide')"))
                q.screenshot(path=str(shots / "pc-zoomed.png"))
                check("pc: no script errors", not errors, errors)
                pc.close()
                browser.close()
        finally:
            app.browsers.close_all()
            server.shutdown()
            server.server_close()
            app.archive.close()
        leaks = [str(f) for f in Path(app.cfg["data_dir"]).rglob("*") if f.is_file() and SECRET.encode() in f.read_bytes()]
        check("no file in the data folder holds the password", not leaks, leaks)
    failed = [n for n, ok in checks if not ok]
    print(f"{len(checks) - len(failed)} of {len(checks)} checks passed; screenshots in {shots}")
    return 1 if failed else 0


def _try(fn):
    try:
        fn()
    except Exception:  # noqa: BLE001 - the stopped send raises; the notice is what is checked
        pass


if __name__ == "__main__":
    sys.exit(main())
