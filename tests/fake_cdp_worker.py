"""Stands in for `remote_worker.py` in live mode and the browser behind it: answers DevTools commands like Chrome.

Every command and control line is appended to the file named by the first argument (one JSON object per line).

The page behind it (1.3) is a small login form: Runtime.evaluate answers the scripts of snaplab/logins.py (find the
fields, focus one, read a field's length) and of browser_live.py (focus info, copy), Input.insertText fills the
focused field, and Page.navigate changes location.href. Options after the log file name (SnapLab passes the fake
no environment):
  url=ADDRESS   the page's address at the start (default https://example.com/)
  otp           the page also has a one-time-code field
  stay          Page.navigate leaves the address as it was (a page that sends the browser elsewhere)
  repaint       input that changes the page (a release, a key going up, text, the wheel, a drag) makes Chrome paint
                a new screencast frame, sent when the previous one was acknowledged, as Chrome does: for measuring
                the time from input to picture
  delay=MS      every line takes this long to cross, each way (stands for the SSH and WSL hop); lines sent one after
                another travel together, as on a real connection
  jpeg=PATH     frames are this JPEG (base64), for checks in a real browser; a layout override (the panel's phone or
                panel size) changes the frame's size like Chrome and paints a new frame
"""
import json
import queue
import sys
import threading
import time

LOG = sys.argv[1]
OPTS = dict((a.split("=", 1) + [""])[:2] for a in sys.argv[2:])
sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8")
DELAY = float(OPTS.get("delay") or 0) / 1000
REPAINT = "repaint" in OPTS
page = {"url": OPTS.get("url") or "https://example.com/", "focus": None, "values": {}, "otp": "otp" in OPTS,
        "w": 1000, "h": 500}
JPEG = ""
if OPTS.get("jpeg"):
    import base64
    with open(OPTS["jpeg"], "rb") as f:
        JPEG = base64.b64encode(f.read()).decode("ascii")
cast = {"session": None, "unacked": False, "pending": False, "n": 0}


def log(obj):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj) + "\n")


outbox = queue.Queue()


def out(obj):
    if not DELAY:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()
    else:
        outbox.put((time.perf_counter() + DELAY, json.dumps(obj) + "\n"))


def writer():
    while True:
        due, text = outbox.get()
        if text is None:
            return
        wait = due - time.perf_counter()
        if wait > 0:
            time.sleep(wait)
        sys.stdout.write(text)
        sys.stdout.flush()


def reader(inbox):
    # Lines that arrive in one piece get one arrival time (they crossed the link together).
    import os
    pending = b""
    while True:
        chunk = os.read(sys.stdin.fileno(), 1 << 16)
        now = time.perf_counter()
        if not chunk:
            break
        *lines, pending = (pending + chunk).split(b"\n")
        for line in lines:
            if line.strip():
                inbox.put((now, line.decode("utf-8")))
    inbox.put((time.perf_counter(), None))


def changes_page(method, params):
    if method == "Input.dispatchMouseEvent":
        return params.get("type") in ("mouseReleased", "mouseWheel") or (params.get("type") == "mouseMoved" and params.get("buttons"))
    if method == "Input.dispatchKeyEvent":
        return params.get("type") == "keyUp"
    return method in ("Input.insertText", "Input.imeSetComposition")


def cdp(m):
    out({"kind": "cdp", "m": m})


def frame():
    cast["n"] += 1
    cast["unacked"], cast["pending"] = True, False
    data = JPEG or ("BBBB" if cast["n"] == 1 else "CC%02d" % (cast["n"] % 100))
    cdp({"method": "Page.screencastFrame", "sessionId": cast["session"],
         "params": {"data": data, "sessionId": cast["n"], "metadata": {"deviceWidth": page["w"], "deviceHeight": page["h"]}}})


def evaluate(expr):
    if "data-snaplab-fill" in expr and "querySelectorAll('input')" in expr:
        return {"url": page["url"], "user": True, "pass": True, "otp": page["otp"], "otp_exact": page["otp"],
                "new_password": False}
    if expr.startswith("((k) =>") and "e.focus()" in expr:
        page["focus"] = expr.rsplit("(", 1)[1].strip(")'\" ")
        return True
    if expr.startswith("((k) =>") and "value || ''" in expr:
        return len(page["values"].get(expr.rsplit("(", 1)[1].strip(")'\" "), ""))
    if "removeAttribute('data-snaplab-fill')" in expr:
        page["focus"] = None
        return True
    if expr == "location.href":
        return page["url"]
    if expr == "document.readyState":
        return "complete"
    if "getSelection" in expr:
        return "copied words"
    if "isContentEditable" in expr:
        return {"tag": "input", "type": "email", "editable": True, "label": "Email", "autocomplete": "username",
                "inputmode": ""}
    if "selectedIndex" in expr:
        return True
    return "visible"


inbox = queue.Queue()
threading.Thread(target=reader, args=(inbox,), daemon=True).start()
out_thread = threading.Thread(target=writer, daemon=True)
out_thread.start()
req = json.loads(inbox.get()[1])
log({"request": {k: v for k, v in req.items() if k != "helpers"}, "helpers": sorted(req.get("helpers") or {})})
out({"kind": "connected", "host": bool(req.get("host"))})
while True:
    arrived, line = inbox.get()
    if line is None:
        break
    wait = arrived + DELAY - time.perf_counter()
    if wait > 0:
        time.sleep(wait)
    msg = json.loads(line)
    log(msg)
    if msg.get("snaplab"):
        continue
    method, mid, session = msg.get("method"), msg.get("id"), msg.get("sessionId")
    params = msg.get("params") or {}
    result = {}
    events = []
    if method == "Target.getTargets":
        result = {"targetInfos": [{"targetId": "T1", "type": "page", "url": page["url"], "title": "Example"},
                                  {"targetId": "D1", "type": "page", "url": "devtools://devtools/x", "title": "DevTools"}]}
    elif method == "Target.attachToTarget":
        result = {"sessionId": "S-" + params["targetId"]}
    elif method == "Page.getLayoutMetrics":
        result = {"cssVisualViewport": {"clientWidth": page["w"], "clientHeight": page["h"], "pageX": 0, "pageY": 0}}
    elif method == "Page.captureScreenshot":
        result = {"data": JPEG or "AAAA"}
    elif method == "Page.startScreencast":
        cast["session"] = session
        if REPAINT:
            cast["start"] = True
        else:
            events.append({"method": "Page.screencastFrame", "sessionId": session,
                           "params": {"data": JPEG or "BBBB", "sessionId": 7, "metadata": {"deviceWidth": page["w"], "deviceHeight": page["h"]}}})
    elif method in ("Emulation.setDeviceMetricsOverride", "Emulation.clearDeviceMetricsOverride") and JPEG:
        page["w"], page["h"] = (params["width"], params["height"]) if params else (1000, 500)
        if cast["session"]:
            cast["unacked"] = False
            cast["redraw"] = True
    elif method == "Page.stopScreencast":
        cast["session"] = None
    elif method == "Page.screencastFrameAck":
        cast["unacked"] = False
    elif method == "Page.navigate":
        if "stay" not in OPTS:                       # stay: the page sends the browser back where it was
            page["url"] = params.get("url") or page["url"]
        result = {"frameId": "F1"}
    elif method == "Page.getNavigationHistory":
        result = {"currentIndex": 1, "entries": [{"id": 11, "url": "https://a.example/"}, {"id": 12, "url": "https://example.com/"}]}
    elif method == "Target.createTarget":
        result = {"targetId": "T2"}
        events.append({"method": "Target.targetCreated", "params": {"targetInfo": {"targetId": "T2", "type": "page",
                                                                                   "url": "about:blank", "title": ""}}})
    elif method == "Runtime.evaluate":
        result = {"result": {"type": "object", "value": evaluate(params.get("expression") or "")}}
    elif method == "Input.insertText" and page["focus"]:
        page["values"][page["focus"]] = page["values"].get(page["focus"], "") + params.get("text", "")
    if mid:
        cdp({"id": mid, "result": result})
    for ev in events:
        cdp(ev)
    if cast.pop("redraw", False):
        frame()
    if REPAINT and cast["session"]:
        if cast.pop("start", False) or changes_page(method, params):
            cast["pending"] = True
        if cast["pending"] and not cast["unacked"]:
            frame()
    if method == "Browser.close":
        out({"kind": "host_ended", "exit_code": 0})
        break
out({"kind": "disconnected"})
outbox.put((0, None))
out_thread.join(timeout=5)
