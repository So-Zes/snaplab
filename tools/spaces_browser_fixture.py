"""A SnapLab with a scripted model and three sample spaces, for the Spaces browser check (tests/spaces_browser.py).

    python tools/spaces_browser_fixture.py --data <empty folder> --port 18560 [--lang en|ja]

No API calls. Requests must carry `Tailscale-User-Login: demo@example.com`. Prints `PAIR <link>` when ready.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from snaplab import config, server  # noqa: E402
from snaplab.app import App  # noqa: E402
from demo_server import DemoLLM, DemoSearch  # noqa: E402


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--data", required=True)
    p.add_argument("--port", type=int, default=18560)
    p.add_argument("--lang", choices=["en", "ja", "ru"], default="en")
    a = p.parse_args()
    for name in ("SNAPLAB_DATA", "SNAPLAB_CONFIG", "SNAPLAB_PORT"):
        os.environ.pop(name, None)
    over = {"data_dir": a.data, "listen_port": a.port, "owner_login": "demo@example.com",
            "projects_dir": str(Path(a.data).resolve() / "projects"), "slots": {"dir": str(Path(a.data).resolve() / "locks")},
            "proxy": {"port": a.port + 1}, "public_url": f"http://127.0.0.1:{a.port}", "updates": {"mode": "off"}}
    with tempfile.TemporaryDirectory(prefix="snaplab-spaces-config-") as root:
        cfg = config.load(path=Path(root) / "none.json", overrides=over)
    app = App(cfg, llm=DemoLLM(0.005), searcher=DemoSearch(), owner="demo@example.com", start_translator=False)
    if not app.store.settings().get("onboarded"):
        app.onboard(lang=a.lang, name="Marlin", color="#2F6FED", tone="friendly", tone_custom="", call_user="Sam")
        app.store.update_settings(tour_done=True)
        lead = app.store.bots()[0]["id"]
        sp = app.spaces
        today = dt.date.today()
        t = sp.create(name="Okinawa trip" if a.lang != "ja" else "沖縄旅行の貯金", by="Marlin", bot=lead, template="tracker",
                      pins=["home", "dashboard"], lang=a.lang)
        sp.write_data(t["id"], by="you", ops=[
            {"op": "append", "path": "entries", "value": {"id": "e1", "amount": 300, "note": "Bonus", "date": (today - dt.timedelta(days=9)).isoformat()}},
            {"op": "append", "path": "entries", "value": {"id": "e2", "amount": 120, "note": "Side job", "date": (today - dt.timedelta(days=2)).isoformat()}}])
        pl = sp.create(name="Family week" if a.lang != "ja" else "家族の一週間", by="Marlin", bot=lead, template="planner", pins=["home"], lang=a.lang)
        sp.write_data(pl["id"], by="you", ops=[
            {"op": "append", "path": "people", "value": {"id": "p2", "name": "Kai", "color": "#12A37F"}},
            {"op": "append", "path": "events", "value": {"id": "v1", "title": "Swimming", "date": today.isoformat(), "time": "17:00", "when": today.isoformat() + " 17:00", "person": "p2", "done": False}},
            {"op": "append", "path": "events", "value": {"id": "v2", "title": "Groceries", "date": (today + dt.timedelta(days=1)).isoformat(), "time": "", "when": (today + dt.timedelta(days=1)).isoformat(), "person": "p1", "done": False}}])
        b = sp.create(name="Kitchen renovation" if a.lang != "ja" else "キッチンの改装", by="Marlin", bot=lead, template="board", pins=["dashboard"], lang=a.lang)
        sp.write_data(b["id"], by="you", ops=[
            {"op": "set", "path": "budget", "value": 5000},
            {"op": "append", "path": "cards", "value": {"id": "c1", "title": "Pick tiles", "note": "Matte, light grey", "cost": 420, "col": "done"}},
            {"op": "append", "path": "cards", "value": {"id": "c2", "title": "New sink", "note": "", "cost": 380, "col": "doing"}},
            {"op": "append", "path": "cards", "value": {"id": "c3", "title": "Paint the walls", "note": "", "cost": 0, "col": "todo"}}])
        app.update_dashboard("upsert", [{"id": "groceries", "type": "list", "title": "Groceries",
                                         "items": [{"text": "Milk", "done": False}, {"text": "Rice", "done": True}]}], None, by="Marlin")
    token, _ = app.auth.new_pairing("browser check")
    print(f"PAIR http://127.0.0.1:{a.port}/pair/{token}", flush=True)
    server.serve_forever(app, "127.0.0.1", a.port)


if __name__ == "__main__":
    main()
