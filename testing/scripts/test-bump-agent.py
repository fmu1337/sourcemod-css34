#!/usr/bin/env python3
"""builder/scripts/bump-agent.py and the Gemini jobs of upstream-bump.yml."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
AGENT = ROOT / "builder/scripts/bump-agent.py"
WORKFLOW = ROOT / ".github/workflows/upstream-bump.yml"
OLD, NEW = "b" * 40, "e" * 40
GEMINI_ACTION = re.compile(r"uses: google-github-actions/run-gemini-cli@[0-9a-f]{40} # v\d")


def run(*args, cwd=None, check=True):
    res = subprocess.run([sys.executable, str(AGENT), *args], capture_output=True, text=True,
                         cwd=cwd, timeout=60)
    if check and res.returncode != 0:
        raise AssertionError(res.stdout + res.stderr)
    return res


class PromptTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def prompt(self, kind, context=None):
        args = ["prompt", kind, "--target", "sm13-latest", "--old", OLD, "--new", NEW, "--rev", "7484"]
        if context:
            args += ["--context", str(context)]
        return run(*args).stdout

    def test_review_prompt_is_read_only_and_names_the_bump(self):
        text = self.prompt("review")
        self.assertIn("read-only review", text)
        self.assertIn("Do NOT modify any file of the repository", text)
        self.assertIn("`SM_LATEST_13` moves from alliedmodders/sourcemod {} to {}".format(OLD, NEW), text)
        self.assertIn("builder/patches/series/sm13-latest/", text)
        self.assertIn("Never change .github/, testing/, builder/scripts/", text)
        self.assertIn("Do not run git commit, git push, gh", text)

    def test_fix_prompt_limits_the_files_and_carries_the_log(self):
        log = self.tmp / "apply.log"
        log.write_text("FAIL: 0003-cstrike-episode1.patch does not apply\n")
        text = self.prompt("fix", log)
        self.assertIn("pins.SM_LATEST_13.commit = " + NEW, text)
        self.assertIn("patch-series.sh refresh <series> .gemini-work/<series> for sm13-latest", text)
        self.assertIn("Only builder/lines.json, builder/patches/series/**", text)
        self.assertIn("0003-cstrike-episode1.patch does not apply", text)
        self.assertIn("never weaken, skip or delete a check", text)

    def test_the_work_dir_is_ignored_by_git(self):
        for rel in (".gemini-work/x", ".gemini/settings.json", "gemini-artifacts/stdout.log"):
            ignored = subprocess.run(["git", "check-ignore", "-q", rel], cwd=ROOT)
            self.assertEqual(ignored.returncode, 0, rel)


class CheckPathsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        git = lambda *a: subprocess.run(["git", *a], cwd=self.repo, check=True, capture_output=True)
        self.git = git
        git("init", "-q")
        git("config", "user.email", "t@example.com")
        git("config", "user.name", "t")
        for rel in ("builder/lines.json", "builder/patches/series/sm13-latest/0001-a.patch",
                    "builder/scripts/upstream-bump.py", "README.md", "docs/CHANGES.md"):
            path = self.repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x\n")
        git("add", "-A")
        git("commit", "-q", "-m", "base")

    def write(self, rel, text="y\n"):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_allowed_changes_pass(self):
        self.write("builder/lines.json")
        self.write("builder/patches/series/sm13-latest/0002-new.patch")
        self.write("builder/generated/ci-matrix.json")
        self.write("README.md")
        self.git("add", "-A")
        res = run("check-paths", cwd=self.repo)
        self.assertIn("builder/patches/series/sm13-latest/0002-new.patch", res.stdout)
        self.assertNotIn("FORBIDDEN", res.stdout)

    def test_scripts_ci_and_tests_are_refused(self):
        for rel in ("builder/scripts/upstream-bump.py", ".github/workflows/x.yml", "testing/scripts/t.py",
                    "builder/lines.py", "builder/patches/series/sm11-oldstable/0001.patch"):
            with self.subTest(rel=rel):
                self.write(rel)
                res = run("check-paths", cwd=self.repo, check=False)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn("FORBIDDEN " + rel, res.stdout)
                self.git("checkout", "-q", "--", ".")
                self.git("clean", "-fdq")

    def test_a_rename_out_of_an_allowed_dir_is_refused(self):
        self.git("mv", "builder/patches/series/sm13-latest/0001-a.patch", "builder/scripts/a.patch")
        res = run("check-paths", cwd=self.repo, check=False)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("FORBIDDEN builder/scripts/a.patch", res.stdout)


class ReportTest(unittest.TestCase):
    def test_review_carries_the_marker(self):
        with tempfile.NamedTemporaryFile("w", suffix=".md") as fh:
            fh.write("## What changed\nnothing to change\n")
            fh.flush()
            out = run("report", "review", "--summary", fh.name, "--target", "sm13-latest", "--new", NEW).stdout
        mark = run("marker", "--target", "sm13-latest", "--new", NEW).stdout.strip()
        self.assertTrue(out.startswith(mark + "\n"))
        self.assertIn("nothing to change", out)

    def test_empty_answer_and_long_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp) / "a.md"
            empty.write_text("")
            self.assertIn("Gemini gave no notes", run("report", "fix", "--summary", str(empty)).stdout)
            empty.write_text("x" * 70000)
            out = run("report", "fix", "--summary", str(empty)).stdout
            self.assertLess(len(out), 65536)
            self.assertIn("truncated", out)


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        text = WORKFLOW.read_text()
        self.text = text
        self.bump = text.split("\n  bump:\n", 1)[1].split("\n  agent:\n", 1)[0]
        self.agent = text.split("\n  agent:\n", 1)[1].split("\n  agent-publish:\n", 1)[0]
        self.publish = text.split("\n  agent-publish:\n", 1)[1].split("\n  release:\n", 1)[0]

    @staticmethod
    def step(job, name):
        return job.split("      - name: " + name, 1)[1].split("\n      - name: ", 1)[0]

    def test_jules_is_gone(self):
        self.assertNotIn("JULES_API_KEY", self.text)
        self.assertNotIn("jules.py", self.text)
        self.assertFalse((ROOT / "builder/scripts/jules.py").exists())

    def test_gemini_runs_only_in_the_agent_job_pinned_by_sha(self):
        self.assertEqual(len(GEMINI_ACTION.findall(self.text)), 2)
        self.assertRegex(self.step(self.agent, "Gemini\n"), GEMINI_ACTION)
        self.assertEqual(len(set(GEMINI_ACTION.findall(self.text))), 1, "agent and smoke use one pin")
        steps = self.text.split("\n      - name: ")
        with_key = [s.split("\n", 1)[0] for s in steps if "secrets.GEMINI_API_KEY }}" in s]
        self.assertEqual(with_key, ["Gemini", "Gemini"])
        self.assertEqual(self.text.count("GEMINI_CLI_TRUST_WORKSPACE: 'true'"), 2)

    def test_the_smoke_run_skips_the_bump_and_has_no_token(self):
        smoke = self.text.split("\n  gemini-smoke:\n", 1)[1].split("\n  weekly-ci:\n", 1)[0]
        self.assertIn("inputs.gemini_smoke", smoke)
        self.assertNotIn("BUMP_APP", smoke)
        self.assertIn("persist-credentials: false", smoke)
        plan = self.text.split("\n  plan:\n", 1)[1].split("\n    steps:", 1)[0]
        self.assertIn("!inputs.gemini_smoke", plan)

    def test_the_agent_job_has_no_github_write_token(self):
        self.assertNotIn("BUMP_APP_KEY", self.agent)
        self.assertNotIn("steps.app.outputs.token", self.agent)
        self.assertNotIn("GH_TOKEN", self.agent)
        self.assertNotIn("github.token", self.agent)
        self.assertIn("persist-credentials: false", self.step(self.agent, "Checkout the task's tree"))
        self.assertIn("continue-on-error: true", self.step(self.agent, "Gemini\n"))

    def test_the_task_is_handed_over_for_a_review_or_a_failed_apply(self):
        step = self.step(self.bump, "Gemini task")
        self.assertIn("steps.pr.outcome == 'success' || steps.apply.outcome == 'failure'", step)
        self.assertIn("continue-on-error: true", step)
        self.assertIn("bump-agent.py marker", step)
        self.assertIn("prompt review", step)
        self.assertIn("prompt fix", step)

    def test_publish_trusts_only_its_own_task_and_checks_the_fix(self):
        self.assertIn("name: gemini-task-${{ matrix.target }}", self.step(self.publish, "Download the Gemini task"))
        read = self.step(self.publish, "Read the result")
        self.assertIn('task="$RUNNER_TEMP/gemini-task/task.json"', read)
        self.assertNotIn("gemini-result/task.json", self.publish)
        self.assertIn("persist-credentials: false", self.step(self.publish, "Checkout"))
        fix = self.step(self.publish, "Check the Gemini fix and open its PR")
        copy = fix.index('cp builder/scripts/bump-agent.py "$RUNNER_TEMP/bump-agent.py"')
        apply = fix.index("git apply")
        check = fix.index('python3 "$RUNNER_TEMP/bump-agent.py" check-paths')
        self.assertLess(copy, apply)
        self.assertLess(apply, check)
        self.assertLess(check, fix.index("python3 builder/lines.py check"))
        self.assertLess(fix.index("python3 builder/lines.py check"), fix.index("git push"))
        self.assertIn('branch="gemini-fix/${TARGET}"', fix)
        self.assertIn("gh pr create --base master", fix)


if __name__ == "__main__":
    unittest.main()
