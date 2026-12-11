"""1.3.6: Snapscribe v1.2 serves a 245,760-token window (the Yami endpoint's snapscribe-v1.2; qwen3.8-27b is its
alias). New installs get it from the preset; a Snapscribe model saved with the old 131,072 is raised once
(migrate.snapscribe_245760, a one-time step); any other value the user chose stays."""
import json
import tempfile
import unittest
from pathlib import Path

from helpers import make_app, onboard
from snaplab import config, migrate, presets


def provider_overlay():
    return {
        "providers": {
            "snapscribe-1a2b3c4d": {"base_url": "https://gpu.snapscribeapp.com/yami/v1", "api_key_env": "SNAPLAB_X_1",
                                     "kind": "snapscribe", "label": "Snapscribe", "slots": "shared"},
            "snapscribe-5e6f7a8b": {"base_url": "https://gpu.snapscribeapp.com/yami/v1", "api_key_env": "SNAPLAB_X_2",
                                     "kind": "snapscribe", "label": "Snapscribe", "slots": "shared"},
            "openrouter-9c0d1e2f": {"base_url": "https://openrouter.ai/api/v1", "api_key_env": "SNAPLAB_X_3",
                                     "kind": "openrouter", "label": "OpenRouter", "slots": {"count": 2}},
        },
        "models": {
            "snapscribe-1a2b3c4d": {"provider": "snapscribe-1a2b3c4d", "model": "qwen3.8-27b", "label": "Snapscribe 1",
                                    "effort_style": "chat_template_kwargs", "context_limit": 131072},
            "snapscribe-5e6f7a8b": {"provider": "snapscribe-5e6f7a8b", "model": "qwen3.8-27b", "label": "Snapscribe 1",
                                    "effort_style": "chat_template_kwargs", "context_limit": 65536},
            "openrouter-9c0d1e2f": {"provider": "openrouter-9c0d1e2f", "model": "some/model", "label": "Other",
                                    "effort_style": "none", "context_limit": 131072},
        },
        "routing": {k: "snapscribe-1a2b3c4d" for k in ("default", "chat", "session", "codex", "background")},
        "api": {"base_url": "https://gpu.snapscribeapp.com/yami/v1", "model": "qwen3.8-27b",
                "api_key_env": "SNAPLAB_X_1", "context_limit": 131072},
    }


class PresetTest(unittest.TestCase):
    def test_the_preset_has_the_v12_window_and_keeps_the_fixed_model(self):
        p = presets.BASE["snapscribe"]
        self.assertEqual(p["context_limit"], 245760)
        self.assertEqual(p["model"], "qwen3.8-27b")          # an alias of snapscribe-v1.2 on the endpoint
        self.assertTrue(p["fixed_model"])


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="snaplab-ss12-")
        app, _, _ = make_app(tmp=self.tmp)
        onboard(app)
        app.store.write_json("provider.json", provider_overlay())
        app.store.write_json("schema.json", {"version": 3})      # as left by 1.3.5
        app.archive.close()

    def test_a_saved_131072_becomes_245760_once_and_other_values_stay(self):
        app, _, _ = make_app(tmp=self.tmp)
        self.addCleanup(app.archive.close)
        saved = app.store.read_json("provider.json", {})
        self.assertEqual(saved["models"]["snapscribe-1a2b3c4d"]["context_limit"], 245760)
        self.assertEqual(saved["models"]["snapscribe-5e6f7a8b"]["context_limit"], 65536, "the user's own value")
        self.assertEqual(saved["models"]["openrouter-9c0d1e2f"]["context_limit"], 131072, "not a Snapscribe model")
        self.assertEqual(saved["models"]["snapscribe-1a2b3c4d"]["model"], "qwen3.8-27b", "the fixed model stays")
        self.assertEqual(saved["api"]["context_limit"], 245760)
        self.assertEqual(app.models.spec("snapscribe-1a2b3c4d")["context_limit"], 245760, "used at once")
        self.assertEqual(app.store.read_json("schema.json", {})["version"], 3, "the data version does not change")
        self.assertIn("snapscribe_245760", app.store.read_json("migrations.json", {}))
        backups = list(app.store.path("backup").glob("migrate-once-snapscribe-*/provider.json"))
        self.assertEqual(len(backups), 1)
        self.assertIn("131072", backups[0].read_text(encoding="utf-8"))
        # once: a value the user sets back to 131072 afterwards stays
        saved["models"]["snapscribe-1a2b3c4d"]["context_limit"] = 131072
        app.store.write_json("provider.json", saved)
        app.archive.close()
        app2, _, _ = make_app(tmp=self.tmp)
        self.addCleanup(app2.archive.close)
        self.assertEqual(app2.store.read_json("provider.json", {})["models"]["snapscribe-1a2b3c4d"]["context_limit"], 131072)

    def test_a_value_saved_by_the_setup_page_of_this_version_is_never_changed(self):
        app, _, _ = make_app(tmp=self.tmp)
        self.addCleanup(app.archive.close)
        from snaplab import setup
        models = json.loads(json.dumps(app.cfg["models"]))
        models["snapscribe-1a2b3c4d"]["context_limit"] = 131072          # chosen on 1.3.6
        setup._persist(app, app.cfg["providers"], models, app.cfg["routing"])
        app.store.path("migrations.json").unlink()                       # even if the record were lost before...
        setup._persist(app, app.cfg["providers"], models, app.cfg["routing"])   # ...the next save records it again
        app.archive.close()
        app2, _, _ = make_app(tmp=self.tmp)
        self.addCleanup(app2.archive.close)
        self.assertEqual(app2.store.read_json("provider.json", {})["models"]["snapscribe-1a2b3c4d"]["context_limit"], 131072)

    def test_a_fresh_folder_gets_no_record(self):
        tmp = tempfile.mkdtemp(prefix="snaplab-ss12-fresh-")
        app, _, _ = make_app(tmp=tmp)
        self.addCleanup(app.archive.close)
        self.assertFalse(app.store.path("migrations.json").exists())

    def test_the_rule_alone(self):
        overlay = provider_overlay()
        self.assertEqual(migrate.snapscribe_window(overlay), ["snapscribe-1a2b3c4d"])
        self.assertEqual(migrate.snapscribe_window(overlay), [], "nothing left to change")
        legacy = {"providers": {"snapscribe": {"base_url": "https://x/v1", "api_key_env": "K"}},
                  "models": {"qwen": {"provider": "snapscribe", "model": "qwen3.8-27b", "context_limit": 131072}}}
        self.assertEqual(migrate.snapscribe_window(legacy), ["qwen"])
        self.assertEqual(migrate.snapscribe_window({"models": "broken"}), [])


class LegacyConfigTest(unittest.TestCase):
    def load(self, api):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.json"
            p.write_text(json.dumps({"data_dir": str(Path(tmp) / "data"), "api": api}), encoding="utf-8")
            return config.load(p)

    def test_an_old_config_for_snapscribe_gets_the_new_window(self):
        cfg = self.load({})
        self.assertEqual(cfg["api"]["context_limit"], 245760)
        self.assertEqual(cfg["models"]["qwen"]["context_limit"], 245760)

    def test_a_named_value_or_another_provider_stays(self):
        self.assertEqual(self.load({"context_limit": 100000})["api"]["context_limit"], 100000)
        other = self.load({"base_url": "https://api.other.example/v1", "model": "m"})
        self.assertEqual(other["api"]["context_limit"], 131072)


if __name__ == "__main__":
    unittest.main()
