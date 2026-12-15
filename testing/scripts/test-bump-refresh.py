#!/usr/bin/env python3
"""builder/scripts/bump-refresh.py on a scratch copy of the repository.

Recreates the #237/#238 case: master and a bump/* branch each move a different
SourceMod pin from the same base, so README.md and tag-map.sh conflict on adjacent
lines. Also: a hand edit inside a generated file, a conflict in lines.json, a clean
merge, and a branch that already contains master. Runs with --dry-run (no push, no gh).
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "builder/scripts/bump-refresh.py"
WORKFLOW = ROOT / ".github/workflows/bump-refresh.yml"
ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
           GIT_COMMITTER_EMAIL="t@t", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")


def sh(*args, cwd, check=True):
    res = subprocess.run(list(args), cwd=cwd, env=ENV, capture_output=True, text=True, timeout=300)
    if check and res.returncode != 0:
        raise AssertionError("{}\n{}{}".format(args, res.stdout, res.stderr))
    return res


class BumpRefreshTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.tmp.name) / "base"
        files = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True,
                               check=True).stdout.decode().split("\0")
        for rel in filter(None, files):
            src = ROOT / rel
            if src.is_file():
                dst = cls.base / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        sh("git", "init", "-q", "-b", "master", cwd=cls.base)
        sh("git", "add", "-A", cwd=cls.base)
        sh("git", "commit", "-q", "-m", "base", cwd=cls.base)
        sh(sys.executable, "-I", "builder/lines.py", "check", cwd=cls.base)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.origin = Path(tmp.name) / "origin.git"
        self.work = Path(tmp.name) / "work"
        sh("git", "clone", "-q", "--bare", str(self.base), str(self.origin), cwd=tmp.name)
        sh("git", "clone", "-q", str(self.origin), str(self.work), cwd=tmp.name)

    # SM_LATEST/SM_LATEST_13 move with a fake commit; patch series follow (lines.py check).
    def move_pin(self, pin, rev, fill):
        lines = self.work / "builder/lines.json"
        data = json.loads(lines.read_text())
        old = data["pins"][pin]["commit"]
        data["pins"][pin]["rev"] = rev
        data["pins"][pin]["commit"] = fill * 40
        text = lines.read_text().replace('"commit": "{}"'.format(old), '"commit": "{}"'.format(fill * 40))
        text = re.sub(r'("commit": "{}",\s*"rev": )\d+'.format(fill * 40), r"\g<1>{}".format(rev), text)
        lines.write_text(text)
        self.assertEqual(json.loads(text), data)
        for series in (self.work / "builder/patches/series").glob("*/series.json"):
            series.write_text(series.read_text().replace(old, fill * 40))
        sh(sys.executable, "-I", "builder/lines.py", "gen", cwd=self.work)

    def commit(self, msg):
        sh("git", "add", "-A", cwd=self.work)
        sh("git", "commit", "-q", "--allow-empty", "-m", msg, cwd=self.work)

    def branch_and_master(self, branch_edit, master_edit):
        sh("git", "checkout", "-q", "-b", "bump/x", cwd=self.work)
        branch_edit()
        self.commit("branch")
        sh("git", "push", "-q", "origin", "bump/x", cwd=self.work)
        sh("git", "checkout", "-q", "master", cwd=self.work)
        master_edit()
        self.commit("master")
        sh("git", "push", "-q", "origin", "master", cwd=self.work)

    def refresh(self):
        res = sh(sys.executable, "-I", str(SCRIPT), "--dry-run", "--branch", "bump/x",
                 cwd=self.work, check=False)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        status = re.search(r"::group::bump/x: (\S+)", res.stdout)
        self.assertTrue(status, res.stdout)
        return status.group(1), res.stdout

    def show(self, ref, path):
        return sh("git", "show", "{}:{}".format(ref, path), cwd=self.work).stdout

    def test_generated_conflict_is_regenerated(self):
        self.branch_and_master(lambda: self.move_pin("SM_LATEST_13", 9013, "d"),
                               lambda: self.move_pin("SM_LATEST", 9012, "c"))
        status, out = self.refresh()
        self.assertEqual(status, "push", out)
        self.assertIn("tag-map.sh", out)
        ref = "refresh/bump/x"
        tags = self.show(ref, "builder/generated/tag-map.sh")
        self.assertIn("1.12.0.9012-", tags)
        self.assertIn("1.13.0.9013-", tags)
        readme = self.show(ref, "README.md")
        self.assertIn("1.12.0.9012", readme)
        self.assertIn("1.13.0.9013", readme)
        self.assertNotIn("<<<<<<<", readme + tags)
        # A merge commit with both parents, which then passes lines.py check as is.
        parents = sh("git", "rev-list", "--parents", "-n1", ref, cwd=self.work).stdout.split()
        self.assertEqual(parents[1:], [sh("git", "rev-parse", "origin/bump/x", cwd=self.work).stdout.strip(),
                                       sh("git", "rev-parse", "origin/master", cwd=self.work).stdout.strip()])
        sh("git", "checkout", "-q", ref, cwd=self.work)
        sh(sys.executable, "-I", "builder/lines.py", "check", cwd=self.work)

    def test_hand_edit_in_generated_file_is_left_alone(self):
        def branch_edit():
            self.move_pin("SM_LATEST_13", 9013, "d")
            readme = self.work / "README.md"
            text = readme.read_text()
            end = "<!-- lines-install:end -->"
            readme.write_text(text.replace(end, end + "\nhand-written note\n", 1))
        self.branch_and_master(branch_edit, lambda: self.move_pin("SM_LATEST", 9012, "c"))
        status, out = self.refresh()
        self.assertEqual(status, "conflict", out)
        self.assertIn("by hand: README.md", out)

    def test_other_conflict_is_reported(self):
        def edit(text):
            def apply():
                path = self.work / "docs/MAINTAINING.md"
                path.write_text(text + path.read_text())
            return apply
        self.branch_and_master(edit("branch line\n"), edit("master line\n"))
        status, out = self.refresh()
        self.assertEqual(status, "conflict", out)
        self.assertIn("docs/MAINTAINING.md", out)
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.work).stdout, "")

    def test_clean_merge_needs_no_push(self):
        def edit(path):
            return lambda: (self.work / path).write_text((self.work / path).read_text() + "\n")
        self.branch_and_master(edit("docs/CHANGES.md"), edit("docs/MAINTAINING.md"))
        status, out = self.refresh()
        self.assertEqual(status, "clean", out)

    def test_up_to_date(self):
        self.branch_and_master(lambda: None, lambda: None)
        sh("git", "checkout", "-q", "bump/x", cwd=self.work)
        sh("git", "merge", "-q", "--no-edit", "master", cwd=self.work)
        sh("git", "push", "-q", "origin", "bump/x", cwd=self.work)
        status, _ = self.refresh()
        self.assertEqual(status, "up-to-date")


class WorkflowTest(unittest.TestCase):
    def test_triggers_and_token(self):
        text = WORKFLOW.read_text()
        for path in ("builder/lines.json", "builder/versions.env", "builder/generated/**", "README.md"):
            self.assertIn("- '{}'".format(path), text)
        self.assertIn("branches: [master]", text)
        self.assertIn("persist-credentials: false", text)
        self.assertIn("secrets.BUMP_APP_KEY", text)
        self.assertIn("python3 -I builder/scripts/bump-refresh.py", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
