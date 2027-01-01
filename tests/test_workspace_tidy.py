"""Finished SnapCode copies give their disk space back and lose nothing (1.3.8, snaplab/workspace_tidy.py)."""
import base64
import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from helpers import make_app, onboard, wait_until
from snaplab import gitops, workspace_tidy
from snaplab.harnesses import remote, remote_worker as worker


def remove_tree(path):
    def writable(func, p, _):
        os.chmod(p, 0o700)
        func(p)
    shutil.rmtree(path, onerror=writable)


def link_folder(link: Path, target: Path):
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


def tree(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*")
            if p.is_file() and ".snaplab" not in p.parts and p.name != ".git"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="snaplab-tidy-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)      # the app keeps its database open
        self.app, self.llm, _ = make_app(tmp=str(self.tmp / "app"))
        onboard(self.app)
        self.project = self.app.create_project(name="Daily", description="a daily job")
        self.folder = Path(self.app.cfg["projects_dir"]) / self.project["slug"]
        self.tidy = self.app.workspaces
        self.n = 0

    def session(self, files=None, *, days=10, status="done", commit=True, **more):
        self.n += 1
        sid = f"s-{self.n:08x}"
        wt, branch, base = gitops.add_worktree(self.folder, sid)
        gitops.exclude(self.folder, ".snaplab/")
        for name, raw in (files or {"data/big.bin": os.urandom(5000), "index.html": b"<p>\r\n", "買い物.csv": b"a,b\n"}).items():
            (wt / name).parent.mkdir(parents=True, exist_ok=True)
            (wt / name).write_bytes(raw)
        (wt / ".snaplab").mkdir()
        (wt / ".snaplab" / "PLAN.md").write_text("- [x] done", encoding="utf-8")
        if commit:
            gitops.commit_all(wt, "turn 1")
        ended = (dt.datetime.now().astimezone() - dt.timedelta(days=days)).isoformat(timespec="seconds")
        s = {"id": sid, "project": self.project["id"], "harness": "bot", "title": sid, "status": status, "created": ended,
             "ended": ended, "started_by": "user", "room": None, "bot": None, "elapsed_s": 0, "turns": 1, "calls": 0,
             "tokens": {"input": 0, "output": 0}, "worktree": str(wt), "branch": branch, "base": base,
             "git_dir": str(self.folder / ".git"), "goal": "g", "last_prompt": "g", "last_message": "", **more}
        self.app.store.save_session(s)
        return s, wt

    def newest(self, n=2):
        """Newer sessions, so that the ones under test are not among the project's newest."""
        return [self.session({"x.txt": b"x"}, days=0) for _ in range(n)]

    def reason(self, s):
        return {r["id"]: r["why"] for r in self.tidy.preview()}[s["id"]]


class TidyTest(Base):
    def test_a_finished_copy_gives_its_space_back_and_comes_back_the_same(self):
        s, wt = self.session()
        self.newest()
        before, commit = tree(wt), gitops.head(wt)
        out = self.tidy.run()
        self.assertEqual(out["tidied"], [s["id"]])
        self.assertGreaterEqual(out["freed"], 5000)
        self.assertEqual(tree(wt), {})
        self.assertFalse((wt / "data").exists())
        self.assertTrue((wt / ".snaplab" / "PLAN.md").exists())
        self.assertIn(s["branch"], (wt / ".snaplab" / workspace_tidy.NOTE).read_text(encoding="utf-8"))
        self.assertEqual(gitops.run(self.folder, "rev-parse", s["branch"]).stdout.strip(), commit)
        self.assertEqual(self.app.store.session(s["id"]), self.app.store.session(s["id"]) | {"status": "done", "turns": 1})
        self.assertEqual(self.tidy.run()["tidied"], [])            # nothing to do the next day
        self.assertTrue(self.tidy.ensure(s["id"]))
        self.assertEqual(tree(wt), before)
        self.assertEqual(gitops.run(wt, "status", "--porcelain").stdout, "")
        self.assertFalse((wt / ".snaplab" / workspace_tidy.NOTE).exists())
        self.assertFalse(self.tidy.ensure(s["id"]))

    def test_a_commit_made_while_the_files_are_away_deletes_nothing(self):
        # An older SnapLab (after going back a version) does not know about tidied copies.
        s, wt = self.session()
        self.newest()
        before = tree(wt)
        self.tidy.run()
        self.assertIsNone(gitops.commit_all(wt, "nothing"))
        (wt / "new.txt").write_text("new", encoding="utf-8")
        gitops.commit_all(wt, "one new file")
        names = gitops.run(wt, "diff", "--name-status", "HEAD~1", "HEAD").stdout.split()
        self.assertEqual(names, ["A", "new.txt"])
        self.tidy.ensure(s["id"])
        self.assertEqual(tree(wt), {**before, "new.txt": b"new"})

    def test_what_git_does_not_have_keeps_the_copy_whole(self):
        edited, a = self.session()
        (a / "index.html").write_bytes(b"edited after the turn")
        extra, b = self.session()
        (b / "notes.txt").write_bytes(b"never committed")
        gone, c = self.session()
        (c / "index.html").unlink()
        staged, d = self.session()
        (d / "staged.txt").write_bytes(b"s")
        gitops.run(d, "add", "staged.txt")
        self.newest()
        trees = [tree(x) for x in (a, b, c, d)]
        self.assertEqual(self.tidy.run()["tidied"], [])
        for s in (edited, extra, gone, staged):
            self.assertEqual(self.reason(s), "changes that are not committed")
        self.assertEqual([tree(x) for x in (a, b, c, d)], trees)

    def test_ignored_files_stay_and_only_remade_caches_go(self):
        s, wt = self.session({".gitignore": b".env\ndist/\nnode_modules/\n__pycache__/\n", "app.js": b"1"})
        for name in (".env", "dist/out.js", "node_modules/m/index.js", "src/__pycache__/a.pyc"):
            (wt / name).parent.mkdir(parents=True, exist_ok=True)
            (wt / name).write_bytes(b"data")
        self.newest()
        self.assertEqual(self.tidy.run()["tidied"], [s["id"]])
        self.assertEqual(sorted(tree(wt)), [".env", "dist/out.js", "node_modules/m/index.js"])
        self.tidy.ensure(s["id"])
        self.assertEqual(sorted(tree(wt)), [".env", ".gitignore", "AGENTS.md", "BRIEF.md", "app.js", "dist/out.js",
                                            "node_modules/m/index.js"])

    def test_a_cache_folder_that_git_tracks_is_not_a_cache(self):
        s, wt = self.session({"node_modules/mine.js": b"written by hand"})
        self.newest()
        before = tree(wt)
        self.tidy.run()
        self.tidy.ensure(s["id"])
        self.assertEqual(tree(wt), before)

    def test_a_repository_inside_the_copy_keeps_it_whole(self):
        s, wt = self.session()
        inner = wt / "cloned"
        inner.mkdir()
        gitops.init_repo(inner, {"only-here.txt": "not in the project's git"})
        gitops.commit_all(wt, "the link to the repository")
        self.newest()
        self.assertEqual(gitops.run(wt, "status", "--porcelain").stdout, "")
        self.assertEqual(self.tidy.run()["tidied"], [])
        self.assertEqual(self.reason(s), "it holds another repository")
        self.assertTrue((inner / "only-here.txt").exists())

    def test_nothing_behind_a_link_is_touched(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "mine.txt").write_bytes(b"mine")
        tracked, a = self.session()
        link_folder(a / "linked", outside)
        gitops.commit_all(a, "files behind a link")
        cache, b = self.session({".gitignore": b"__pycache__/\n"})
        (b / "__pycache__").mkdir()
        (b / "__pycache__" / "real.js").write_bytes(b"1")
        link_folder(b / "__pycache__" / "pkg", outside)
        whole, c = self.session()
        moved = self.tmp / "moved"
        shutil.move(str(c), str(moved))
        link_folder(c, moved)
        self.newest()
        self.tidy.run()
        self.assertEqual((outside / "mine.txt").read_bytes(), b"mine")
        self.assertTrue((b / "__pycache__" / "pkg" / "mine.txt").exists())
        self.assertFalse((b / "__pycache__" / "real.js").exists())
        self.assertTrue((moved / "index.html").exists())
        self.assertIsNone(self.tidy.record(whole["id"]))

    def test_a_linked_project_folder_works(self):
        s, wt = self.session()
        self.newest()
        before = tree(wt)
        moved = self.tmp / "other-drive"
        shutil.move(str(self.folder), str(moved))
        link_folder(self.folder, moved)
        self.assertEqual(self.tidy.run()["tidied"], [s["id"]])
        self.tidy.ensure(s["id"])
        self.assertEqual(tree(wt), before)

    def test_sessions_that_are_not_over_stay_whole(self):
        rows = {st: self.session(status=st)[0] for st in ("running", "queued", "waiting", "review")}
        rows["recent"] = self.session(days=1)[0]
        rows["open"] = self.session()[0]
        rows["server"] = self.session()[0]
        rows["endless"] = self.session()[0]
        rows["endless"].update(ended="?")
        self.app.store.save_session(rows["endless"])
        old_review = self.session(status="review", days=20)[0]
        self.newest()
        self.app.sessions.controls[rows["open"]["id"]] = object()
        self.app.store.write_json("mcp_servers.json", {"mine": {"cwd": rows["server"]["worktree"]}})
        self.assertEqual(self.tidy.run()["tidied"], [old_review["id"]])
        self.assertEqual(self.reason(rows["waiting"]), "not finished")
        self.assertEqual(self.reason(rows["recent"]), "recent")
        self.assertEqual(self.reason(rows["open"]), "in use")
        self.assertEqual(self.reason(rows["server"]), "in use")

    def test_the_newest_copies_of_a_project_stay_whole(self):
        made = [self.session(days=10 - i)[0]["id"] for i in range(5)]
        self.assertEqual(sorted(self.tidy.run()["tidied"]), sorted(made[:3]))

    def test_another_branch_or_hidden_changes_keep_the_copy_whole(self):
        other, a = self.session()
        gitops.run(a, "checkout", "-q", "--detach")
        hidden, b = self.session()
        gitops.run(b, "update-index", "--assume-unchanged", "index.html")
        (b / "index.html").write_bytes(b"git does not see this")
        busy, c = self.session()
        private = Path(gitops.run(c, "rev-parse", "--path-format=absolute", "--git-dir").stdout.strip())
        (private / "MERGE_HEAD").write_text("x")
        no_branch, d = self.session(branch="snaplab/gone")
        self.newest()
        self.assertEqual(self.tidy.run()["tidied"], [])
        self.assertEqual((b / "index.html").read_bytes(), b"git does not see this")

    def test_a_missing_object_keeps_the_copy_whole(self):
        s, wt = self.session()
        self.newest()
        blob = gitops.run(wt, "rev-parse", "HEAD:index.html").stdout.strip()
        broken = self.folder / ".git" / "objects" / blob[:2] / blob[2:]
        os.chmod(broken, 0o600)
        broken.unlink()
        self.assertEqual(self.tidy.run()["tidied"], [])
        self.assertTrue((wt / "index.html").exists())

    def test_stopped_half_way_everything_still_comes_back(self):
        s, wt = self.session({f"f{i}.txt": bytes([i]) * 10 for i in range(20)})
        self.newest()
        before, real, calls = tree(wt), workspace_tidy._unlink, []

        def dies(path, info):
            calls.append(path)
            if len(calls) > 7:
                raise KeyboardInterrupt
            real(path, info)
        with patch.object(workspace_tidy, "_unlink", dies), self.assertRaises(KeyboardInterrupt):
            self.tidy.tidy(s, self.folder)
        self.assertEqual(len(tree(wt)), len(before) - 7)
        self.assertEqual(self.tidy.run()["tidied"], [s["id"]])       # the next day it is finished
        self.assertEqual(tree(wt), {})
        self.assertTrue(self.tidy.ensure(s["id"]))
        self.assertEqual(tree(wt), before)

    def test_a_file_written_meanwhile_is_not_overwritten(self):
        s, wt = self.session()
        self.newest()
        self.tidy.run()
        (wt / "index.html").write_bytes(b"newer")
        self.tidy.ensure(s["id"])
        self.assertEqual((wt / "index.html").read_bytes(), b"newer")
        self.assertTrue((wt / "data" / "big.bin").exists())

    def test_a_copy_deleted_by_hand_is_made_again(self):
        s, wt = self.session()
        self.newest()
        before = tree(wt)
        self.tidy.run()
        remove_tree(wt)
        self.tidy.ensure(s["id"])
        self.assertEqual(tree(wt), before)

    def test_a_full_disk_is_said_in_words_and_changes_nothing(self):
        s, wt = self.session()
        self.newest()
        self.tidy.run()
        full = SimpleNamespace(free=1000)
        with patch.object(workspace_tidy.shutil, "disk_usage", return_value=full):
            with self.assertRaisesRegex(ValueError, "not enough disk space"):
                self.tidy.ensure(s["id"])
            with self.assertRaisesRegex(ValueError, "not enough disk space for this session's copy"):
                self.app.sessions.create(self.project, "bot", "go")
        self.assertIsNotNone(self.tidy.record(s["id"]))
        self.assertTrue(self.tidy.ensure(s["id"]))

    def test_the_next_turn_starts_with_the_files(self):
        s, wt = self.session()
        self.newest()
        before = tree(wt)
        self.tidy.run()
        seen = []

        def turn(session, folder, prompt, ctl, first):
            from snaplab.harnesses.base import TurnResult
            seen.append(tree(Path(folder)))
            return TurnResult(ok=True, last_message="done")
        with patch.object(self.app.sessions.harnesses["bot"], "run_turn", turn):
            self.app.sessions.send(s["id"], "go on")
            self.assertTrue(wait_until(lambda: self.app.store.session(s["id"])["turns"] == 2))
        self.assertEqual(seen, [before])
        self.assertEqual(self.app.store.session(s["id"])["diff"]["deletions"], 0)

    def test_the_preview_changes_nothing(self):
        s, wt = self.session()
        self.newest()
        index = Path(gitops.run(wt, "rev-parse", "--path-format=absolute", "--git-dir").stdout.strip()) / "index"
        before, stamp = tree(wt), (index.read_bytes(), index.stat().st_mtime_ns)
        row = next(r for r in self.tidy.preview() if r["id"] == s["id"])
        self.assertEqual((row["why"], row["files"]), ("", len(before)))
        self.assertEqual((tree(wt), (index.read_bytes(), index.stat().st_mtime_ns)), (before, stamp))
        self.assertIsNone(self.tidy.record(s["id"]))

    def test_files_whose_bytes_are_not_in_git_stay_although_git_says_unchanged(self):
        # a clean filter (notebooks), line endings, binary data under a text rule, an edit with the same size and time
        gitops.run(self.folder, "config", "filter.strip.clean", "sed -e /OUTPUT/d")
        gitops.run(self.folder, "config", "filter.strip.smudge", "cat")
        s, wt = self.session({".gitattributes": b"*.nb filter=strip\n*.dat text eol=lf\n*.sh text=auto\n*.txt text=auto\n",
                              "a.nb": b"cell\nOUTPUT=3 hours\n", "b.dat": b"x\r\ny\0" * 9, "run.sh": b"#!/bin/sh\necho\n",
                              "mix.txt": b"a\r\nb\nc\r\n", "same.py": b"old-old", "big.bin": bytes(range(256)) * 50})
        if os.name == "nt":                     # elsewhere git sees the edit by the inode's change time
            os.utime(wt / "same.py", (1_700_000_000, 1_700_000_000))    # older than the index: git trusts the time
            gitops.run(wt, "update-index", "--refresh")
            info = os.stat(wt / "same.py")
            (wt / "same.py").write_bytes(b"NEW-NEW")
            os.utime(wt / "same.py", ns=(info.st_atime_ns, info.st_mtime_ns))
        self.newest()
        before = tree(wt)
        self.assertEqual(self.tidy.run()["tidied"], [s["id"]])
        left = tree(wt)
        differ = ["a.nb", "b.dat", "mix.txt"] + ["same.py"] * (os.name == "nt")
        self.assertEqual({n: left.get(n) for n in differ},
                         {n: before[n] for n in differ})
        self.assertNotIn("big.bin", left)
        self.assertTrue(self.tidy.ensure(s["id"]))
        self.assertEqual(tree(wt), before)

    def test_a_stop_while_files_come_back_leaves_no_part_of_a_file(self):
        s, wt = self.session({"big.bin": os.urandom(3 << 20), "a.txt": b"a"})
        self.newest()
        before = tree(wt)
        self.tidy.run()
        with patch.object(gitops.os, "replace", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.tidy.ensure(s["id"])
        self.assertEqual(tree(wt), {})
        (wt / gitops.PART).write_bytes(b"cut off by a power cut")
        self.assertTrue(self.tidy.ensure(s["id"]))
        self.assertEqual(tree(wt), before)
        self.assertEqual(gitops.run(wt, "status", "--porcelain").stdout, "")

    def test_a_cache_that_holds_a_repository_stays(self):
        s, wt = self.session({".gitignore": b"__pycache__/\n", "app.js": b"1"})
        (wt / "__pycache__" / "mine").mkdir(parents=True)
        gitops.init_repo(wt / "__pycache__" / "mine", {"fix.py": "never pushed"})
        self.newest()
        self.assertEqual(self.tidy.run()["tidied"], [s["id"]])
        self.assertTrue((wt / "__pycache__" / "mine" / "fix.py").exists())

    def test_an_instruction_that_cannot_start_is_shown_as_failed(self):
        s, _ = self.session()
        self.newest()
        self.tidy.run()
        with patch.object(workspace_tidy.shutil, "disk_usage", return_value=SimpleNamespace(free=1000)):
            self.app.sessions.send(s["id"], "go on")
            self.assertTrue(wait_until(lambda: self.app.store.session(s["id"])["status"] == "failed"))
        self.assertIn("not enough disk space", self.app.store.session(s["id"])["error"])

    def test_a_lock_left_by_a_power_cut_does_not_block_the_session(self):
        s, wt = self.session()
        self.newest()
        before = tree(wt)
        self.tidy.run()
        lock = Path(gitops.run(wt, "rev-parse", "--path-format=absolute", "--git-path", "index.lock").stdout.strip())
        lock.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "index.lock"):
            self.tidy.ensure(s["id"])
        os.utime(lock, (1, 1))
        self.assertTrue(self.tidy.ensure(s["id"]))
        self.assertEqual(tree(wt), before)

    def test_files_that_are_all_there_need_no_room(self):
        s, wt = self.session()
        self.app.store.write_json(self.tidy._path(s["id"]), {"at": "x", "files": 3, "bytes": 10**12})
        with patch.object(workspace_tidy.shutil, "disk_usage", return_value=SimpleNamespace(free=1000)):
            self.assertTrue(self.tidy.ensure(s["id"]))

    def test_a_copy_that_was_brought_back_stays_for_the_days_again(self):
        s, wt = self.session()
        self.newest()
        self.tidy.run()
        self.tidy.ensure(s["id"])
        self.assertEqual(self.tidy.run()["tidied"], [])
        self.assertEqual(self.reason(s), "brought back a short time ago")
        self.app.store.write_json(self.tidy._path(s["id"]), {"restored": s["ended"]})
        self.assertEqual(self.tidy.run()["tidied"], [s["id"]])

    def test_restoring_from_another_process_waits_for_the_tidy(self):
        s, wt = self.session({f"f{i}.txt": bytes([i]) * 10 for i in range(30)})
        self.newest()
        before, real, half = tree(wt), workspace_tidy._unlink, threading.Event()
        other = workspace_tidy.WorkspaceTidy(self.app)           # shares no lock in memory, like another process

        def slow(path, info):
            real(path, info)
            if len(tree(wt)) < 20:
                half.set()
                time.sleep(0.02)
        with patch.object(workspace_tidy, "_unlink", slow):
            t = threading.Thread(target=self.tidy.tidy, args=(s, self.folder))
            t.start()
            self.assertTrue(half.wait(60))
            self.assertTrue(other.ensure(s["id"]))
            t.join()
        self.assertEqual(tree(wt), before)
        self.assertIsNone(gitops.commit_all(wt, "nothing is missing"))

    def test_making_a_deleted_copy_again_can_be_cut_off(self):
        s, wt = self.session()
        self.newest()
        before = tree(wt)
        self.tidy.run()
        remove_tree(wt)
        gitops.run(self.folder, "worktree", "prune")
        gitops.run(self.folder, "worktree", "add", "--no-checkout", "-q", str(wt), s["branch"])
        (wt / "index.html").write_bytes(before["index.html"])      # git was ended here: some files, no index, its lock
        lock = Path(gitops.run(wt, "rev-parse", "--path-format=absolute", "--git-path", "index.lock").stdout.strip())
        lock.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "index.lock"):
            self.tidy.ensure(s["id"])
        self.assertIsNotNone(self.tidy.record(s["id"]))
        os.utime(lock, (1, 1))
        self.assertTrue(self.tidy.ensure(s["id"]))
        self.assertEqual(tree(wt), before)
        self.assertEqual(gitops.run(wt, "status", "--porcelain").stdout, "")

    def test_a_nearly_full_disk_does_not_wait_for_the_days(self):
        old, a = self.session(days=2)
        review, b = self.session(days=1, status="review")
        edited, c = self.session(days=1.5)
        (c / "index.html").write_bytes(b"edited after the turn")
        asked, d = self.session(days=5, status="waiting")
        just_now, e = self.session(days=0)
        before = tree(a)
        self.assertEqual(self.tidy.run()["tidied"], [])
        with patch.object(self.tidy, "low", return_value=True):
            self.assertEqual(self.tidy.run()["tidied"], [old["id"], review["id"]])     # oldest first
        for x in (c, d, e):
            self.assertTrue((x / "index.html").exists())
        self.tidy.ensure(old["id"])
        self.assertEqual(tree(a), before)

    def test_on_a_nearly_full_disk_it_stops_once_there_is_room(self):
        old, _ = self.session(days=2)
        newer, b = self.session(days=1)
        with patch.object(self.tidy, "low", side_effect=[True, True, False]):
            self.assertEqual(self.tidy.run()["tidied"], [old["id"]])
        self.assertTrue((b / "index.html").exists())

    def test_big_loose_objects_are_packed_and_nothing_leaves_git(self):
        rows = [f"{i},{os.urandom(8).hex()}\n" for i in range(20000)]
        s, wt = self.session({"data.csv": "".join(rows).encode()})
        for turn in range(6):
            rows.append(f"new,{turn}\n")
            (wt / "data.csv").write_bytes("".join(rows).encode())
            gitops.commit_all(wt, f"turn {turn}")
        lost = gitops._feed(self.folder, ["in no branch"], "hash-object", "-w", "--stdin").stdout.strip()
        loose = gitops.loose_bytes(self.folder)
        with patch.object(workspace_tidy, "PACK_LOOSE", 500_000):
            self.app.store.save_session({**s, "status": "running"})
            self.assertEqual(self.tidy.pack(), {})
            self.app.store.save_session(s)
            self.assertLess(self.tidy.pack()[self.project["slug"]], loose / 10)
        self.assertEqual(gitops.run(self.folder, "cat-file", "-p", lost).stdout, "in no branch")
        self.assertEqual(gitops.run(self.folder, "fsck", "--full").returncode, 0)
        self.assertEqual(gitops.run(wt, "status", "--porcelain").stdout, "")

    def test_when_it_runs(self):
        self.assertFalse(self.tidy.is_due())                     # SnapLab has just started
        self.tidy._started -= workspace_tidy.START_DELAY_S
        self.assertTrue(self.tidy.is_due())
        self.tidy.run()
        self.assertFalse(self.tidy.is_due())
        self.app.cfg["workspace_tidy"] = {"enabled": False}
        (self.app.store.dir / "workspace_tidy.json").unlink()
        self.assertFalse(self.tidy.is_due())

    @unittest.skipUnless(os.name == "nt", "260 characters is a Windows limit")
    def test_paths_longer_than_windows_allows(self):
        gitops.run(self.folder, "config", "core.longpaths", "true")
        s, wt = self.session({"a.txt": b"a"})
        deep = "/".join(["folder-with-a-long-name-" + "x" * 30] * 5) + "/file.txt"
        os.makedirs(gitops.long_path(wt / deep.rpartition("/")[0]))
        with open(gitops.long_path(wt / deep), "wb") as f:
            f.write(b"deep")
        gitops.commit_all(wt, "deep")
        self.newest()
        self.assertEqual(self.tidy.run()["tidied"], [s["id"]])
        self.assertFalse(os.path.lexists(gitops.long_path(wt / deep.split("/")[0])))
        self.tidy.ensure(s["id"])
        with open(gitops.long_path(wt / deep), "rb") as f:
            self.assertEqual(f.read(), b"deep")


class WorkerListTest(Base):
    def test_only_tidied_jobs_outside_the_newest_are_sent_with_their_contents(self):
        old = [self.session({"a.txt": b"abc", ".gitignore": b".env\nout/\n"}, execution_backend="wsl") for _ in range(2)]
        for _, wt in old:
            (wt / "out").mkdir()
            (wt / "out" / "made.txt").write_bytes(b"made")
            (wt / ".env").write_bytes(b"KEY=1")
        recent = [self.session({"x": b"x"}, days=0, execution_backend="wsl")[0] for _ in range(4)]
        self.assertEqual(self.tidy.worker_jobs(recent[0]), [])
        self.tidy.run()
        jobs = self.tidy.worker_jobs(recent[0])
        self.assertEqual({j["sid"] for j in jobs}, {s["id"] for s, _ in old})
        want = lambda raw: hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()  # noqa: E731
        self.assertEqual(jobs[0]["files"]["a.txt"], want(b"abc"))
        self.assertEqual(jobs[0]["files"]["out/made.txt"], want(b"made"))
        self.assertNotIn(".env", jobs[0]["files"])
        self.tidy.worker_done({"sid": jobs[0]["sid"], "bytes": 3})
        self.tidy.worker_done({"sid": jobs[1]["sid"], "kept": "busy"})
        self.assertEqual([j["sid"] for j in self.tidy.worker_jobs(recent[0])], [jobs[1]["sid"]])
        self.assertEqual(self.tidy.worker_jobs({**recent[0], "execution_backend": "ssh"}), [])

    def test_a_failure_never_ends_the_turn(self):
        with patch.object(self.tidy, "worker_jobs", side_effect=RuntimeError("x")):
            self.assertEqual(remote.tidy_jobs(self.app, {"id": "s-1"}), [])


class WorkerTidyTest(unittest.TestCase):
    """The worker's side, on real folders (the lock is a stand-in where there is no fcntl)."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="snaplab-worker-"))
        self.addCleanup(remove_tree, self.home)
        (self.home / "jobs").mkdir()
        (self.home / ".local" / "state" / "snaplab-locks").mkdir(parents=True)
        self.busy = False

        def flock(*_):
            if self.busy:
                raise BlockingIOError
        fake = types.SimpleNamespace(flock=flock, LOCK_EX=2, LOCK_NB=4)
        p = patch.dict(sys.modules, {"fcntl": fake})
        p.start()
        self.addCleanup(p.stop)

    def job(self, files):
        folder = self.home / "jobs" / "s-1"
        for n, raw in files.items():
            (folder / n).parent.mkdir(parents=True, exist_ok=True)
            (folder / n).write_bytes(raw)
        return folder

    def item(self, files):
        return {"sid": "s-1", "files": {n: hashlib.sha1(b"blob %d\0" % len(r) + r).hexdigest() for n, r in files.items()}}

    def tidy(self, item):
        return worker.tidy_job(self.home, self.home / "jobs", item, threading.Event())

    def test_returned_files_and_caches_go_and_the_rest_stays(self):
        files = {"a.txt": b"aaaa", "src/b.js": b"bb"}
        folder = self.job({**files, ".snaplab/browser-profile/Cookies": b"c", ".env": b"K=1",
                           "node_modules/m/i.js": b"1", "src/__pycache__/x.pyc": b"1"})
        self.assertEqual(self.tidy(self.item(files)), {"bytes": 6})
        left = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
        self.assertEqual(left, [".env", ".snaplab/browser-profile/Cookies"])
        self.assertEqual(self.tidy({"sid": "s-none", "files": {}}), {"bytes": 0})

    def test_work_that_is_not_at_home_keeps_the_whole_job(self):
        files = {"a.txt": b"aaaa"}
        folder = self.job({**files, "only-here.txt": b"x", "node_modules/m.js": b"1"})
        self.assertEqual(self.tidy(self.item(files)), {"kept": "unreturned"})
        (folder / "only-here.txt").unlink()
        (folder / "a.txt").write_bytes(b"newer")
        self.assertEqual(self.tidy(self.item(files)), {"kept": "unreturned"})
        self.assertTrue((folder / "node_modules" / "m.js").exists())
        (folder / "a.txt").write_bytes(b"aaaa")
        self.busy = True
        self.assertEqual(self.tidy(self.item(files)), {"kept": "busy"})
        self.assertTrue((folder / "a.txt").exists())

    def test_the_next_turn_gets_every_file_again_and_deletes_none(self):
        files = {"a.txt": b"aaaa", "b.txt": b"b"}
        folder = self.job(files)
        digests = {n: hashlib.sha256(r).hexdigest() for n, r in files.items()}
        worker.save_cache(self.home, "s-1", digests, "base.json")
        self.tidy(self.item(files))
        events = []

        class Wire:
            lines = None

            def readline(self, limit=-1):
                if self.lines is None:
                    need = next(e for e in events if e["kind"] == "need")["paths"]
                    self.lines = [json.dumps({"path": n, "data": base64.b64encode(files[n]).decode()}).encode() + b"\n"
                                  for n in need] + [b'{"kind":"start"}\n']
                return self.lines.pop(0)
        with patch.object(worker.sys, "stdin", SimpleNamespace(buffer=Wire())), \
                patch.object(worker, "emit", side_effect=events.append):
            worker.sync({"sid": "s-1", "manifest": digests, "seeds": []}, folder, self.home)
        self.assertEqual({n: (folder / n).read_bytes() for n in files}, files)
        self.assertEqual([e["kind"] for e in events], ["need"])

    def test_it_ends_before_the_turn_reports_complete(self):
        folder = self.job({"a.txt": b"aaaa"})
        events, reached, go = [], threading.Event(), threading.Event()
        real = worker.blob_id

        def slow(root, name, like, stop):
            reached.set()
            stop.wait(5)
            return real(root, name, like, stop)
        req = {"sid": "s-2", "tidy": [self.item({"a.txt": b"aaaa"}), {"sid": "s-2", "files": {}}]}
        with patch.object(worker, "blob_id", slow), patch.object(worker, "emit", side_effect=events.append):
            with worker.tidying(req, self.home, self.home / "jobs") as end:
                self.assertTrue(reached.wait(5))
                end()
                worker.emit({"kind": "complete"})
        self.assertEqual(events, [{"kind": "complete"}])
        self.assertTrue((folder / "a.txt").exists())


class CutLineTest(Base):
    def test_a_record_cut_off_in_the_middle_of_a_letter_costs_only_itself(self):
        store = self.app.store
        store.append_jsonl("messages/r-cut.jsonl", {"text": "一つ目"})
        path = store.path("messages/r-cut.jsonl")
        with open(path, "ab") as f:
            f.write('{"text": "途中'.encode()[:-1])
        self.assertEqual([x["text"] for x in store.read_jsonl("messages/r-cut.jsonl")], ["一つ目"])
        store.append_jsonl("messages/r-cut.jsonl", {"text": "次"})
        for limit in (None, 10):
            self.assertEqual([x["text"] for x in store.read_jsonl("messages/r-cut.jsonl", limit)], ["一つ目", "次"])


if __name__ == "__main__":
    unittest.main()
