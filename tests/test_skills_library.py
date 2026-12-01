"""Skills (SnapLab 1.3, skills.py): the SKILL.md format, the shared library, the bot tools, what bots are told, scheduled
tasks and SnapCode sessions that use a skill, and the copies in a SnapCode workspace (Codex and Pi)."""
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from helpers import make_app, onboard, wait_until  # noqa: F401  (helpers sets sys.path)

from snaplab import skills as skills_mod
from snaplab.harnesses import adapters
from snaplab.harnesses.base import Harness, TurnResult
from snaplab.tools import Toolbox

WEEKLY = """---
name: weekly-report
description: "Write the weekly report: what changed, what is blocked. Use when the user asks for the weekly report."
metadata:
  author: Marlin
  version: "1.0"
license: MIT
---

## When to use
Every Friday, or when the user asks for the weekly report.

## Steps
1. Read the projects.
2. Write three sections.

## Output requirements
- At most ten lines.
"""


def call(box, tool, **args):
    return box(tool, args, "c1")


class FormatTest(unittest.TestCase):
    def test_parse_and_render_round_trip(self):
        meta, body = skills_mod.parse(WEEKLY)
        self.assertEqual(meta["name"], "weekly-report")
        self.assertIn("what changed, what is blocked", meta["description"])
        self.assertEqual(meta["metadata"], {"author": "Marlin", "version": "1.0"})
        self.assertEqual(meta["license"], "MIT")
        self.assertTrue(body.startswith("## When to use"))
        again, body2 = skills_mod.parse(skills_mod.render(meta, body))
        self.assertEqual(again, meta)
        self.assertEqual(body2, body)

    def test_block_scalars_and_lists(self):
        meta, _ = skills_mod.parse("---\nname: a\ndescription: >\n  Folded\n  text\nnotes: |\n  one\n  two\n"
                                   "allowed-tools:\n  - Bash\n  - Read\n---\nbody")
        self.assertEqual(meta["description"], "Folded text")
        self.assertEqual(meta["notes"], "one\ntwo")
        self.assertEqual(meta["allowed-tools"], ["Bash", "Read"])

    def test_names(self):
        self.assertEqual(skills_mod.clean_name("Weekly Report!"), "weekly-report")
        self.assertEqual(skills_mod.clean_name("pdf-tools"), "pdf-tools")
        with self.assertRaises(ValueError):
            skills_mod.clean_name("週報")
        for bad in ("../x", "a/../../b", ".hidden/x", "C:/x"):
            with self.assertRaises(ValueError):
                skills_mod.check_rel(bad)


class LibraryTest(unittest.TestCase):
    def setUp(self):
        self.app, self.llm, _ = make_app()
        self.addCleanup(self.app.archive.close)
        self.lead = onboard(self.app)["bot"]
        self.room = self.app.store.dm_room(self.lead["id"])
        self.box = Toolbox(self.app, self.lead, room=self.room, lang="en")

    def test_save_list_read_and_versions_in_the_archive(self):
        lib = self.app.skills
        s = lib.save("weekly-report", text=WEEKLY, files={"scripts/count.py": "print(1)\n"}, by="you")
        self.assertEqual(s["files"], ["scripts/count.py"])
        self.assertTrue((self.app.store.path("skills", "weekly-report", "SKILL.md")).is_file())
        lib.save("weekly-report", description="Weekly report, changed.", by="Marlin")
        got = lib.get("weekly-report")
        self.assertEqual(got["description"], "Weekly report, changed.")
        self.assertIn("## Steps", got["body"])                         # the body stays when only the description changes
        self.assertEqual(got["files"], ["scripts/count.py"])           # and so do the bundled files
        self.assertEqual(got["meta"]["metadata"]["author"], "Marlin")
        versions = [r for f in self.app.store.path("archive").glob("*/*.jsonl")
                    for r in self.app.store.read_jsonl(f) if r.get("key") == "skill:weekly-report"]
        self.assertEqual(len(versions), 2)
        self.assertEqual([x["name"] for x in lib.list()], ["weekly-report"])
        with self.assertRaises(ValueError):
            lib.save("empty", description="", body="steps")
        with self.assertRaises(ValueError):
            lib.save("no-body", description="d", body="")

    def test_delete_keeps_a_copy_and_drops_pins(self):
        lib = self.app.skills
        lib.save("weekly-report", text=WEEKLY)
        lib.pin(self.lead["id"], "weekly-report")
        out = lib.delete("weekly-report")
        self.assertIsNone(lib.get("weekly-report"))
        self.assertTrue((self.app.store.path(out["kept"]) / "SKILL.md").is_file())
        self.assertEqual(lib.pinned(self.lead["id"]), [])

    def test_bot_tools(self):
        res = call(self.box, "save_skill", name="Trip Plan", description="Plan a trip. Use when the user plans travel.",
                   body="## Steps\n1. Ask dates.", files={"references/checklist.md": "- passport"}, pin=True)
        out = json.loads(res.content)
        self.assertEqual(out["name"], "trip-plan")
        self.assertTrue(out["new"] and out["pinned_for_you"])
        listed = json.loads(call(self.box, "list_skills").content)
        self.assertEqual(listed[0]["name"], "trip-plan")
        self.assertTrue(listed[0]["pinned_for_you"])
        self.assertIn("Use when the user plans travel", call(self.box, "read_skill", name="trip-plan").content)
        self.assertEqual(call(self.box, "read_skill", name="trip-plan", file="references/checklist.md").content, "- passport")
        self.assertIn("trip-plan", call(self.box, "list_skills", query="travel").content)
        self.assertIn("No skills match", call(self.box, "list_skills", query="cooking").content)
        teammate = self.app.create_bot(name="Wi", role="research")
        call(self.box, "pin_skill", name="trip-plan", bot="Wi")
        self.assertEqual(self.app.skills.pinned(teammate["id"]), ["trip-plan"])
        info = self.app.skills.get("trip-plan")
        self.assertEqual(info["updated_by"], "Marlin")
        self.assertEqual(info["origin"]["bot"], self.lead["id"])
        self.assertIn("deleted", call(self.box, "delete_skill", name="trip-plan").content)
        self.assertIn("Error", call(self.box, "read_skill", name="trip-plan").content)

    def test_the_bot_sees_the_list_pinned_skills_and_a_matching_skill(self):
        lib = self.app.skills
        lib.save("weekly-report", text=WEEKLY)
        lib.save("trip-plan", description="Plan a trip with dates, budget and bookings.", body="## Steps\nAsk dates.")
        lib.pin(self.lead["id"], "trip-plan")
        self.app.store.add_message(self.room["id"], {"role": "user", "text": "Please write the weekly report for this week"})
        messages, report = self.app.chat.context.build(self.room, self.lead, "en")
        system = messages[0]["content"]
        self.assertIn("# Skills", system)
        self.assertIn("- weekly-report: Write the weekly report", system)
        self.assertIn("## Pinned skill trip-plan", system)
        last = messages[-1]["content"]
        self.assertIn("# Skill for the latest message: weekly-report", last)
        self.assertIn("## Steps", last)
        self.assertIn("skill", {s["name"] for s in report["sections"]})
        self.app.store.add_message(self.room["id"], {"role": "user", "text": "Good morning, how are you?"})
        messages, _ = self.app.chat.context.build(self.room, self.lead, "en")
        self.assertNotIn("Skill for the latest message", messages[-1]["content"])

    def test_import_a_folder_and_a_zip(self):
        lib = self.app.skills
        names = lib.import_files([("pack/weekly-report/SKILL.md", WEEKLY.encode()),
                                  ("pack/weekly-report/scripts/run.sh", b"echo hi\n"),
                                  ("pack/other/SKILL.md", b"---\nname: other\ndescription: Other things.\n---\nDo it.")])
        self.assertEqual(sorted(names), ["other", "weekly-report"])
        self.assertEqual(lib.get("weekly-report")["files"], ["scripts/run.sh"])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("zipped/SKILL.md", "---\nname: zipped\ndescription: From a zip.\n---\nSteps.")
            z.writestr("zipped/assets/logo.bin", b"\x00\x01\x02")
        self.assertEqual(lib.import_zip(buf.getvalue()), ["zipped"])
        self.assertEqual(lib.read_file("zipped", "assets/logo.bin"), (None, 3))
        with self.assertRaises(ValueError):
            lib.import_files([("notes.txt", b"hello")])
        # one Markdown file under another name, and front matter this parser reads only in part, kept as written
        deep = ("---\nname: deep\ndescription: Deep front matter.\nmetadata:\n  owner:\n    team: docs\n"
                "  tags: [a, b]\n---\n\nBody.\n")
        self.assertEqual(lib.import_files([("my-procedure.md", deep.encode())]), ["deep"])
        self.assertEqual(lib.get("deep")["text"], deep)
        self.assertEqual(lib.import_files([("plain.md", b"---\ndescription: No name.\n---\nDo.")]), ["plain"])

    def test_web_api(self):
        from snaplab import teamwork_api
        out = teamwork_api.post(self.app, "/api/skills", {"action": "save", "name": "weekly-report", "text": WEEKLY})
        self.assertEqual(out["skill"]["name"], "weekly-report")
        import base64
        teamwork_api.post(self.app, "/api/skills", {"action": "import", "files": [
            {"path": "SKILL.md", "data": base64.b64encode(b"---\nname: single\ndescription: One file.\n---\nGo.").decode()}]})
        status, view = teamwork_api.get(self.app, "/api/skills", {})
        self.assertEqual(status, 200)
        self.assertEqual(sorted(s["name"] for s in view["skills"]), ["single", "weekly-report"])
        teamwork_api.post(self.app, "/api/skills", {"action": "pin", "name": "single", "bot": self.lead["id"]})
        self.assertEqual(teamwork_api.get(self.app, "/api/skills", {})[1]["bots"][self.lead["id"]], ["single"])
        self.assertEqual(teamwork_api.get(self.app, "/api/skills/single", {})[1]["skill"]["body"], "Go.")
        self.assertEqual(teamwork_api.get(self.app, "/api/skills/nothing", {})[0], 404)
        teamwork_api.post(self.app, "/api/skills", {"action": "delete", "name": "single"})
        self.assertEqual(teamwork_api.get(self.app, "/api/skills/single", {})[0], 404)

    def test_a_secret_never_lands_in_a_skill(self):
        self.app.guard.add("sk-test-secret-value-123456")
        s = self.app.skills.save("leaky", description="d", body="key sk-test-secret-value-123456",
                                 files={"x.txt": "sk-test-secret-value-123456"})
        self.assertNotIn("sk-test-secret-value-123456", s["text"])
        self.assertNotIn("sk-test-secret-value-123456", self.app.skills.read_file("leaky", "x.txt")[0])


class TaskAndSessionTest(unittest.TestCase):
    def setUp(self):
        self.app, self.llm, _ = make_app()
        self.addCleanup(self.app.archive.close)
        self.lead = onboard(self.app)["bot"]
        self.room = self.app.store.dm_room(self.lead["id"])
        self.box = Toolbox(self.app, self.lead, room=self.room, lang="en")
        self.app.skills.save("weekly-report", text=WEEKLY)

    def test_a_scheduled_task_follows_its_skill(self):
        out = json.loads(call(self.box, "schedule_task", title="Weekly", prompt="Send the report", kind="weekly",
                              time="09:00", days=["fri"], skill="weekly-report").content)
        t = self.app.tasks.get(out["task_id"])
        self.assertEqual(t["skill"], "weekly-report")
        with patch.object(self.app.chat, "_enqueue"):
            m = self.app.tasks.run(t["id"])
        self.assertIn("Follow the skill weekly-report", m["text"])
        self.assertIn("## Steps", m["text"])
        self.assertIn("Error", call(self.box, "schedule_task", title="x", prompt="y", kind="daily", time="08:00",
                                    skill="missing").content)

    def test_start_session_names_skills(self):
        p = self.app.create_project(name="Reports", bot=self.lead["id"])
        seen = {}

        def create(project, harness, prompt, **kw):
            seen["prompt"] = prompt
            return {"id": "s-00000001", "status": "queued", "harness": "pi", "worktree": None}
        with patch.object(self.app.sessions, "create", side_effect=create):
            call(self.box, "start_session", project=p["id"], prompt="Write it", skills=["weekly-report"])
        self.assertIn(".agents/skills/snaplab/weekly-report/SKILL.md", seen["prompt"])
        res = call(self.box, "start_session", project=p["id"], prompt="Write it", skills=["nope"])
        self.assertIn("no skill named nope", res.content)
        self.assertIn("## Steps", skills_mod.prompt_for(self.app, ["weekly-report"], "bot"))


class FakePi(Harness):
    """Stands in for Pi: records its instruction and writes a new skill into the workspace's library folder."""
    id = "pi"
    runs_code = True
    sandboxed = True
    prompts: list = []

    def available(self):
        return True, ""

    def run_turn(self, session, folder, prompt, ctl, first):
        FakePi.prompts.append(prompt)
        root = Path(folder, ".agents", "skills", "snaplab")
        FakePi.seen = sorted(p.name for p in root.iterdir()) if root.is_dir() else []
        new = root / "deploy-site"
        new.mkdir(parents=True, exist_ok=True)
        (new / "SKILL.md").write_text("---\nname: deploy-site\ndescription: Deploy the site. Use after a release.\n---\n"
                                      "## Steps\n1. Build.\n", encoding="utf-8")
        (new / "scripts").mkdir(exist_ok=True)
        (new / "scripts" / "deploy.sh").write_text("npm run build\n", encoding="utf-8")
        (root / "weekly-report" / "SKILL.md").unlink()                # removing a copy does not delete the skill
        return TurnResult(ok=True, last_message="Saved the procedure as a skill.")


class SnapCodeTest(unittest.TestCase):
    def setUp(self):
        self.app, self.llm, _ = make_app(sessions={"report_by_bot": False})
        self.addCleanup(self.app.archive.close)
        self.lead = onboard(self.app)["bot"]
        self.app.skills.save("weekly-report", text=WEEKLY, files={"scripts/count.py": "print(1)\n"})

    def test_the_library_goes_to_the_workspace_and_new_skills_come_back(self):
        FakePi.prompts = []
        self.app.sessions.harnesses["pi"] = FakePi(self.app)
        p = self.app.create_project(name="Site", bot=self.lead["id"])
        with patch("snaplab.harnesses.remote.model_ready", return_value=(True, "")):
            s = self.app.sessions.create(p, "pi", "Deploy and save it as a skill", bot=self.lead["id"],
                                         started_by=self.lead["id"])
        done = wait_until(lambda: (self.app.store.session(s["id"]) or {}).get("status") in ("done", "review", "failed"), 20)
        self.assertTrue(done)
        self.assertEqual(self.app.store.session(s["id"])["status"], "done", self.app.store.session(s["id"]).get("error"))
        self.assertEqual(FakePi.seen, ["weekly-report"])
        self.assertIn("Skills: SnapLab's skill library (1 skill) is in .agents/skills/snaplab", FakePi.prompts[0])
        got = self.app.skills.get("deploy-site")
        self.assertIsNotNone(got)
        self.assertEqual(got["files"], ["scripts/deploy.sh"])
        self.assertEqual(got["origin"]["session"], s["id"])
        self.assertTrue(got["web_material"])
        self.assertIsNotNone(self.app.skills.get("weekly-report"))
        evs = [e for e in self.app.store.session_events(s["id"], 0) if e.get("key") == "ev.skills.saved"]
        self.assertEqual([e["vars"]["name"] for e in evs], ["deploy-site"])
        folder = self.app.sessions.workdir(self.app.store.session(s["id"]), p)
        if self.app.store.session(s["id"]).get("worktree"):
            from snaplab import gitops
            exclude = (gitops.git_dir(self.app.sessions.folder(p)) / "info" / "exclude").read_text(encoding="utf-8")
            self.assertIn("/.agents/skills/snaplab/", exclude)
            self.assertNotIn(".agents/skills/snaplab/deploy-site/SKILL.md",
                             [c["path"] for c in self.app.store.session(s["id"]).get("changed_files") or []])
        # the next turn starts from the whole library again (the copy the agent removed comes back)
        self.app.skills.to_workspace(self.app.store.session(s["id"]), folder)
        self.assertTrue((folder / ".agents/skills/snaplab/weekly-report/SKILL.md").is_file())
        self.assertTrue((folder / ".agents/skills/snaplab/deploy-site/scripts/deploy.sh").is_file())

    def test_a_deleted_skill_leaves_the_workspace(self):
        folder = Path(tempfile.mkdtemp())
        session = {"id": "s-0000abcd", "project": None}
        self.app.skills.to_workspace(session, folder)
        self.app.skills.delete("weekly-report")
        self.app.skills.to_workspace(session, folder)
        self.assertFalse((folder / ".agents/skills/snaplab/weekly-report").exists())

    def test_pi_gets_each_skill_folder_and_codex_reads_skills(self):
        folder = Path(tempfile.mkdtemp())
        self.app.skills.to_workspace({"id": "s-0000abce", "project": None}, folder)
        own = folder / ".agents/skills/project-own"
        own.mkdir(parents=True)
        (own / "SKILL.md").write_text("---\nname: project-own\ndescription: d\n---\nx", encoding="utf-8")
        hidden = folder / ".agents/skills/.cache/SKILL.md"
        hidden.parent.mkdir(parents=True)
        hidden.write_text("x", encoding="utf-8")
        dirs = adapters.skill_dirs(folder)
        self.assertEqual([Path(d).name for d in dirs], ["project-own", "weekly-report"])
        config = Path(tempfile.mkdtemp())
        req = {"harness": "pi", "pi_config": {}, "mcp_url": "http://127.0.0.1:1/mcp/s", "model": "m", "effort": "low",
               "instructions": "x"}
        cmd = adapters.launch(req, Path(tempfile.mkdtemp()), folder, config)
        self.assertNotIn("--no-skills", cmd)
        self.assertEqual([cmd[i + 1] for i, a in enumerate(cmd) if a == "--skill"], dirs)
        self.assertIn("--no-approve", cmd)
        from snaplab.harnesses import remote
        self.assertIn("[skills]\ninclude_instructions = true", remote.config_text(self.app, None, 30000, sid="s-1"))
        from snaplab.harnesses import codex
        with patch("snaplab.harnesses.codex.base_instructions", return_value="base"):
            self.assertTrue(codex.model_catalog(self.app)["models"][0]["include_skills_usage_instructions"])


if __name__ == "__main__":
    unittest.main()
