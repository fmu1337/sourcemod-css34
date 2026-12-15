#!/usr/bin/env python3
"""Merge master into open bump/* PR branches after master's pins move (bump-refresh.yml).

Two bump PRs from the same week (say sm12-latest and sm13-latest) both rewrite the
generated pin copies (README.md, builder/generated/tag-map.sh, ...), which list every
line. Once one merges, the other conflicts on adjacent lines. This script, for each
branch:

  * already contains master            -> nothing to do;
  * merges cleanly                     -> runs lines.py gen; pushes only if that changed
                                          a generated file (GitHub merges the rest itself);
  * conflicts only in generated files  -> takes master's copy of them, runs lines.py gen,
     that the branch changed only by     checks, commits the merge and pushes it;
     regenerating them
  * any other conflict                 -> pushes nothing and comments on the PR once per
                                          master commit.

Pushes are plain fast-forwards (never --force): a branch that moved meanwhile is left
for the next run. Code from the PR branch (its lines.py) runs without GH_TOKEN.

Usage:
  bump-refresh.py [--dry-run] [--branch bump/<target> ...]
Without --branch, the open PRs from bump/* in GITHUB_REPOSITORY are listed with
`gh api`. --dry-run leaves every result in local branches refresh/<branch> and
neither pushes nor comments.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

GENERATED = (
    "builder/versions.env",
    "builder/generated/ci-matrix.json",
    "builder/generated/tag-map.sh",
    "README.md",
)
MASTER = "origin/master"
MARKER = "<!-- bump-refresh:{} -->"


def run(args, cwd=None, check=True, env=None, capture=True):
    result = subprocess.run(args, cwd=cwd, env=env, text=True,
                            stdout=subprocess.PIPE if capture else None,
                            stderr=subprocess.STDOUT if capture else None)
    if check and result.returncode != 0:
        raise RuntimeError("{} failed ({}):\n{}".format(" ".join(args), result.returncode,
                                                        result.stdout or ""))
    return result


def git(*args, check=True, cwd=None):
    return run(["git"] + list(args), cwd=cwd, check=check)


def untrusted_env():
    """Environment for code from the PR branch: no GitHub token."""
    return {k: v for k, v in os.environ.items() if k not in {"GH_TOKEN", "GITHUB_TOKEN"}}


def lines_py(command, cwd):
    return run([sys.executable, "-I", "builder/lines.py", command], cwd=cwd, check=False,
               env=untrusted_env())


def regenerates_only(branch_sha, base_sha, path):
    """True if the branch's copy of `path` is exactly lines.py gen applied to the
    merge base's copy with the branch's lines.json, i.e. the branch made no manual edit."""
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / "wt"
        git("worktree", "add", "--detach", str(tree), branch_sha)
        try:
            if git("cat-file", "-e", "{}:{}".format(base_sha, path), check=False).returncode == 0:
                git("checkout", base_sha, "--", path, cwd=tree)
            result = lines_py("gen", tree)
            if result.returncode != 0:
                print(result.stdout)
                return False
            branch_text = git("show", "{}:{}".format(branch_sha, path)).stdout
            return (tree / path).read_text(encoding="utf-8") == branch_text
        finally:
            git("worktree", "remove", "--force", str(tree), check=False)


def refresh(branch, master_sha):
    """Merge master into origin/<branch> in a local branch refresh/<branch>.

    Returns (status, detail): status is one of up-to-date, clean, push, conflict."""
    remote = "origin/" + branch
    head = git("rev-parse", remote).stdout.strip()
    if git("merge-base", "--is-ancestor", master_sha, head, check=False).returncode == 0:
        return "up-to-date", "already contains master " + master_sha[:12]
    base = git("merge-base", master_sha, head).stdout.strip()
    git("checkout", "-q", "-B", "refresh/" + branch, head)
    merge = git("merge", "--no-ff", "--no-edit", "-m",
                "Merge master ({}) into {}".format(master_sha[:12], branch), master_sha, check=False)
    if merge.returncode != 0:
        unmerged = git("diff", "--name-only", "--diff-filter=U").stdout.split()
        if not unmerged:
            git("merge", "--abort", check=False)
            return "conflict", "git merge failed:\n" + merge.stdout
        other = [p for p in unmerged if p not in GENERATED]
        manual = [p for p in unmerged if p in GENERATED and not regenerates_only(head, base, p)]
        if other or manual:
            git("merge", "--abort")
            detail = []
            if other:
                detail.append("conflicts outside the generated files: " + ", ".join(other))
            if manual:
                detail.append("the branch edits these generated files by hand: " + ", ".join(manual))
            return "conflict", "; ".join(detail)
        git("checkout", "--theirs", "--", *unmerged)
        gen = lines_py("gen", ".")
        if gen.returncode != 0:
            git("merge", "--abort")
            return "conflict", "lines.py gen failed after the merge:\n" + gen.stdout
        git("add", "--", *GENERATED)
        git("commit", "-q", "--no-edit")
        status, detail = "push", "resolved {} with lines.py gen".format(", ".join(unmerged))
    else:
        gen = lines_py("gen", ".")
        if gen.returncode != 0:
            return "conflict", "lines.py gen failed after the merge:\n" + gen.stdout
        if not git("status", "--porcelain", "--", *GENERATED).stdout.strip():
            git("checkout", "-q", "--detach")
            return "clean", "merges cleanly; generated files already current, nothing to push"
        git("add", "--", *GENERATED)
        git("commit", "-q", "--amend", "--no-edit")
        status, detail = "push", "merged cleanly; refreshed stale generated files"
    check = lines_py("check", ".")
    if check.returncode != 0:
        return "conflict", "lines.py check fails on the merge:\n" + check.stdout
    return status, detail


def gh_api(*args, data=None):
    result = subprocess.run(["gh", "api"] + list(args), text=True, input=data,
                            stdout=subprocess.PIPE, check=True)
    return json.loads(result.stdout) if result.stdout.strip() else None


def open_bump_prs(repo):
    prs, page = [], 1
    while True:
        batch = gh_api("repos/{}/pulls?state=open&per_page=100&page={}".format(repo, page))
        prs += batch
        if len(batch) < 100:
            break
        page += 1
    return {pr["head"]["ref"]: pr["number"] for pr in prs
            if pr["head"]["ref"].startswith("bump/")
            and (pr["head"]["repo"] or {}).get("full_name") == repo}


def comment_once(repo, number, master_sha, body):
    marker = MARKER.format(master_sha)
    page = 1
    while True:
        batch = gh_api("repos/{}/issues/{}/comments?per_page=100&page={}".format(repo, number, page))
        if any(marker in (c.get("body") or "") for c in batch):
            return
        if len(batch) < 100:
            break
        page += 1
    gh_api("repos/{}/issues/{}/comments".format(repo, number), "--input", "-",
           data=json.dumps({"body": marker + "\n" + body}))


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--branch", action="append", default=[], help="bump/<target> (repeatable)")
    parser.add_argument("--dry-run", action="store_true", help="no push, no comment")
    args = parser.parse_args()
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if args.branch:
        prs = {b: None for b in args.branch}
    else:
        if not repo:
            parser.error("GITHUB_REPOSITORY is not set; pass --branch")
        prs = open_bump_prs(repo)
    if not prs:
        print("No open bump/* PRs.")
        return 0
    git("fetch", "-q", "origin", "master", *["+refs/heads/{0}:refs/remotes/origin/{0}".format(b)
                                            for b in prs])
    master_sha = git("rev-parse", MASTER).stdout.strip()
    failed = False
    for branch, number in sorted(prs.items()):
        label = branch + (" (#{})".format(number) if number else "")
        try:
            status, detail = refresh(branch, master_sha)
        except RuntimeError as error:
            status, detail = "error", str(error)
            git("merge", "--abort", check=False)
        print("::group::{}: {}".format(label, status))
        print(detail)
        print("::endgroup::")
        if args.dry_run:
            continue
        if status == "push":
            token = os.environ.get("GH_TOKEN", "")
            url = "https://x-access-token:{}@github.com/{}.git".format(token, repo)
            push = run(["git", "push", url, "HEAD:refs/heads/" + branch], check=False)
            if push.returncode != 0:
                # Usually the branch moved (a fresh bump) since the fetch; next run retries.
                print("::warning::{}: push refused, left as is:\n{}".format(
                    label, push.stdout.replace(token, "***") if token else push.stdout))
            else:
                print("::notice::{}: {}".format(label, detail))
        elif status in {"conflict", "error"}:
            failed = failed or status == "error"
            print("::warning::{}: {}".format(label, detail.splitlines()[0]))
            if number:
                comment_once(repo, number, master_sha, (
                    "Master moved to {sha} and this bump no longer merges by regenerating "
                    "the pin copies (`lines.py gen`). Nothing was pushed.\n\n```\n{detail}\n```\n\n"
                    "Merge master by hand, resolve, run `python3 builder/lines.py gen`, push. "
                    "(bump-refresh.yml)").format(sha=master_sha[:12], detail=detail.strip()[:3000]))
    git("checkout", "-q", "--detach", MASTER, check=False)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
