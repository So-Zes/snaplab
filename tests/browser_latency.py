"""Measure the browser panel's input-to-picture time against tests/fake_cdp_worker.py (no workspace, no model).

Run: python tests/browser_latency.py [--runs 60] [--delay-ms 0,3]

For each input kind it posts one input batch to /api/browser/<session> (as the panel does) and waits for the next
frame on the panel's live stream; the fake browser paints a frame after input like Chrome and waits for each
frame's acknowledgement before the next. --delay-ms makes the fake wait before every answer, standing for the hop
through SSH and WSL. Prints the median and the 90th percentile in milliseconds.
"""
import argparse
import http.client
import json
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import fake_credentials, make_app  # noqa: E402
from snaplab.browser_live import LiveBrowsers  # noqa: E402
from snaplab.harnesses import remote  # noqa: E402
from snaplab.server import make_server  # noqa: E402

FAKE = str(Path(__file__).with_name("fake_cdp_worker.py"))
SID = "s-0000abcd"
INPUTS = {
    "tap": [{"t": "tap", "x": 0.5, "y": 0.5}],
    "key": [{"t": "key", "type": "down", "key": "a", "code": "KeyA", "vk": 65, "text": "a"},
            {"t": "key", "type": "up", "key": "a", "code": "KeyA", "vk": 65}],
    "drag": [{"t": "down", "x": 0.1, "y": 0.1, "buttons": 1}] + [{"t": "move", "x": 0.1 + i / 50, "y": 0.1, "buttons": 1}
                                                                 for i in range(8)] + [{"t": "up", "x": 0.3, "y": 0.1}],
}


def measure(delay_ms: float, runs: int) -> dict:
    tmp = tempfile.mkdtemp(prefix="snaplab-latency-")
    log = Path(tmp) / "browser.log"
    fake = [sys.executable, FAKE, str(log), "repaint", f"delay={delay_ms}"]
    with fake_credentials(), \
         patch.object(LiveBrowsers, "connect_config", lambda self_, sid, stack, host: ({"host_addresses": []}, None, None, None)), \
         patch.object(remote, "ssh_command", lambda cfg, a, b: fake):
        app, _, _ = make_app(tmp=tmp, local_mode=True)
        app.store.save_session({"id": SID, "project": "p-00000001", "harness": "codex", "execution_backend": "wsl",
                                "title": "Latency", "status": "done"})
        server = make_server(app, "127.0.0.1", 0)
        port = server.server_port
        app.cfg["listen_port"] = port
        app.public_url = f"http://127.0.0.1:{port}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        app.store.update_settings(onboarded=True)
        token, _ = app.auth.new_pairing("latency", 1)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("POST", "/api/pair", json.dumps({"token": token}),
                     {"Content-Type": "application/json", "X-SnapLab": "1"})
        r = conn.getresponse()
        r.read()
        cookie = r.getheader("Set-Cookie").split(";", 1)[0]
        frames, cond = [], threading.Condition()

        def watch():
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            c.request("GET", f"/api/browser/{SID}/live", headers={"Cookie": cookie})
            resp = c.getresponse()
            for line in resp.fp:
                if line.startswith(b"event: frame"):
                    with cond:
                        frames.append(time.perf_counter())
                        cond.notify_all()
        threading.Thread(target=watch, daemon=True).start()
        with cond:
            cond.wait_for(lambda: len(frames) >= 1, 15)
        time.sleep(0.5)
        post = http.client.HTTPConnection("127.0.0.1", port, timeout=10)   # one kept-alive connection, like a browser
        out = {}
        for name, events in INPUTS.items():
            times = []
            for _ in range(runs):
                with cond:
                    seen = len(frames)
                t0 = time.perf_counter()
                post.request("POST", f"/api/browser/{SID}", json.dumps({"action": "input", "events": events}),
                             {"Content-Type": "application/json", "X-SnapLab": "1", "Cookie": cookie,
                              "Origin": app.public_url})
                resp = post.getresponse()
                resp.read()
                with cond:
                    cond.wait_for(lambda: len(frames) > seen, 5)
                    if len(frames) > seen:
                        times.append((frames[seen] - t0) * 1000)
                time.sleep(0.15)              # a person's pace: the last frame is acknowledged meanwhile
            out[name] = (statistics.median(times), sorted(times)[int(len(times) * 0.9) - 1], len(times))
        app.browsers.close_all()
        server.shutdown()
        server.server_close()
        app.archive.close()
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)            # a throwaway installation: nothing is left behind
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=60)
    ap.add_argument("--delay-ms", default="0,3")
    a = ap.parse_args()
    for d in [float(x) for x in a.delay_ms.split(",")]:
        res = measure(d, a.runs)
        print(f"delay {d:g} ms per answer: " + "; ".join(
            f"{k} median {m:.1f} ms, p90 {p:.1f} ms (n={n})" for k, (m, p, n) in res.items()), flush=True)


if __name__ == "__main__":
    main()
