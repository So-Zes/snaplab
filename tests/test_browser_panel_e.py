"""The browser panel's server side in 1.3 (snaplab/browser_live.py against tests/fake_cdp_worker.py): input in one go,
what has the focus, copy, a select box's options, the driver's layout and picture, shortcuts and AltGr, and use without
a viewer (a login fill)."""
import unittest

from test_browser_live import Base, SID
from helpers import wait_until
from snaplab.browser_live import PROFILES, BrowserError


class PanelInputTest(Base):
    def test_a_batch_is_sent_in_one_go_and_says_what_has_the_focus(self):
        lb = self.open()
        before = len(self.sent())
        out = lb.input_ex([{"t": "tap", "x": 0.5, "y": 0.5}, {"t": "tap", "x": 0.5, "y": 0.5, "count": 2, "last": True}],
                          want_focus=True)
        self.assertEqual(out["done"], 2)
        self.assertEqual(out["focus"]["type"], "email")
        mouse = [m for m in self.sent()[before:] if m.get("method") == "Input.dispatchMouseEvent"]
        self.assertEqual([(m["params"]["type"], m["params"].get("clickCount")) for m in mouse],
                         [("mouseMoved", None), ("mousePressed", 1), ("mouseReleased", 1),
                          ("mouseMoved", None), ("mousePressed", 2), ("mouseReleased", 2)])
        self.assertEqual(len({m["id"] for m in mouse}), 6, "every command has its own id")
        self.assertNotIn("focus", lb.input_ex([{"t": "wheel", "x": 0.1, "y": 0.1, "dy": 40}], want_focus=True))

    def test_keys_shortcuts_and_altgr(self):
        lb = self.open()
        before = len(self.sent())
        lb.input([{"t": "key", "type": "down", "key": "a", "code": "KeyA", "vk": 65, "text": "a", "mods": 2},
                  {"t": "key", "type": "down", "key": "@", "code": "KeyQ", "vk": 81, "text": "@", "mods": 3},
                  {"t": "key", "type": "down", "key": "x", "code": "KeyX", "vk": 88, "text": "x", "repeat": True},
                  {"t": "key", "type": "down", "key": "F5", "code": "F5", "vk": 116}])
        keys = [m["params"] for m in self.sent()[before:] if m.get("method") == "Input.dispatchKeyEvent"]
        self.assertEqual((keys[0]["type"], keys[0].get("commands"), "text" in keys[0]), ("rawKeyDown", ["selectAll"], False))
        self.assertEqual((keys[1]["type"], keys[1].get("text"), keys[1].get("commands")), ("keyDown", "@", None))
        self.assertEqual((keys[2]["type"], keys[2]["text"], keys[2]["autoRepeat"]), ("keyDown", "x", True))
        self.assertEqual((keys[3]["type"], keys[3]["windowsVirtualKeyCode"]), ("rawKeyDown", 116))

    def test_copy_and_a_select_box(self):
        lb = self.open()
        self.assertEqual(lb.copy(), "copied words")
        lb.pick(3)
        self.assertTrue(any("selectedIndex = i" in (m.get("params") or {}).get("expression", "") and "(3)" in m["params"]["expression"]
                            for m in self.sent()))
        with self.assertRaises(BrowserError):
            lb.pick("x")

    def test_the_drivers_layout_and_picture(self):
        self.app.browsers.before_turn(SID)
        lb = self.open()
        lb.set_view(layout="panel", w=1180, h=640, dpr=1)
        self.assertNotIn("Emulation.setDeviceMetricsOverride", self.methods(), "the agent drives: its own size")
        lb.control("user")
        self.assertTrue(wait_until(lambda: "Emulation.setDeviceMetricsOverride" in self.methods(), 5))
        lb.set_view(layout="panel", w=1180, h=640, dpr=1)
        over = [m["params"] for m in self.sent() if m.get("method") == "Emulation.setDeviceMetricsOverride"][-1]
        self.assertEqual((over["width"], over["height"], over["mobile"], over["deviceScaleFactor"]), (1180, 640, False, 1))
        lb.set_view(layout="phone", w=390, h=600, dpr=3)
        over = [m["params"] for m in self.sent() if m.get("method") == "Emulation.setDeviceMetricsOverride"][-1]
        self.assertEqual((over["width"], over["mobile"], over["deviceScaleFactor"]), (390, True, 3))
        touch = [m["params"] for m in self.sent() if m.get("method") == "Emulation.setTouchEmulationEnabled"][-1]
        self.assertTrue(touch["enabled"])
        self.assertEqual(lb.view()["layout"], "phone")
        lb.set_view(quality="data")
        self.assertEqual(lb.view()["quality"], "data")
        casts = [m["params"] for m in self.sent() if m.get("method") == "Page.startScreencast"]
        self.assertEqual((casts[-1]["quality"], casts[-1]["maxWidth"]), (PROFILES["data"]["quality"], PROFILES["data"]["max"]))
        for bad in ({"layout": "tv"}, {"quality": "ultra"}):
            with self.assertRaises(BrowserError):
                lb.set_view(**bad)
        lb.control("agent")             # hand back: the window's own size, and the driver's choice ends
        self.assertTrue(wait_until(lambda: "Emulation.clearDeviceMetricsOverride" in self.methods(), 5))
        self.assertIsNone(lb.layout)

    def test_a_viewer_on_mobile_data_and_a_sharp_pc(self):
        lb = self.app.browsers.get(SID)
        lb.add_viewer(None, "data")
        self.assertTrue(wait_until(lambda: lb.view()["status"] == "ready" and lb.casting, 10))
        self.assertEqual(lb.view()["quality"], "data")
        lb.add_viewer(None, "sharp")
        self.assertEqual(lb.view()["quality"], "sharp", "the sharpest viewer wins")
        lb.remove_viewer(None, "sharp")
        lb.remove_viewer(None, "data")
        self.assertEqual(lb.qualities, [])

    def test_borrowing_the_browser_without_a_viewer(self):
        lb = self.app.browsers.get(SID)
        with lb.borrow() as b:
            self.assertEqual(b.view()["status"], "ready")
            self.assertEqual(b.evaluate("location.href"), "https://example.com/")
            self.assertFalse(b.casting, "no frames are made for SnapLab's own use")
        self.assertEqual(lb.users, 0)


if __name__ == "__main__":
    unittest.main()
