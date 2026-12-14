#!/usr/bin/env python3
"""Gemini CLI for the upstream bump (T4.4): review every bump, propose a fix when one fails.

    bump-agent.py prompt review|fix --target T --old SHA --new SHA --rev N [--context FILE]
        The prompt for a read-only review of a bump PR, or for a minimal fix of a bump
        that could not be applied (the conflict/check log goes in --context).
    bump-agent.py check-paths [--base REF]
        Fail if the working tree of the repository in the current directory (against
        REF, default HEAD, untracked files included) changes anything outside what a
        fix may touch. Prints the changed paths.
    bump-agent.py report review|fix --summary FILE [--target T --new SHA] [--out FILE]
        The markdown posted for Gemini's answer (PR comment or fix PR body), with the
        marker the workflow uses to review each target commit only once.

The agent (google-github-actions/run-gemini-cli, job `agent` of upstream-bump.yml) runs
with a free Google AI Studio key and no GitHub write token: it can neither push nor
comment. Job `agent-publish` takes only its answer and diff, checks the diff with a copy
of this script taken before applying it (check-paths) and lines.py check, then pushes
gemini-fix/<target> and opens the PR; nothing merges automatically.
"""
import argparse
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
COMMENT_LIMIT = 60000  # GitHub comments and PR bodies are capped at 65536 characters
WORKDIR = ".gemini-work"  # ignored by git; patch-series.sh conflicts are left here

# What a fix may change (prefixes, or exact files without a trailing slash).
FIX_ALLOWED = (
    "builder/lines.json",
    "builder/patches/series/",
    "builder/assets/gamedata/",
    "docs/CHANGES.md",
    # written by `python3 builder/lines.py gen` (lines.py GENERATED)
    "builder/versions.env",
    "builder/generated/",
    "README.md",
)
# Never, whatever else matches: frozen/archived series stay as published.
FIX_FORBIDDEN = (
    "builder/patches/series/sm11-oldstable/",
    "builder/patches/series/sm13-mm20",
)

SAFETY = """Hard rules (a human merges everything; CI must stay meaningful):
- Never change .github/, testing/, builder/scripts/, builder/lines.py, or any check,
  test or CI step, and never weaken, skip or delete a check to make something pass.
- Never touch frozen or archived lines (sm11-oldstable, sm13-mm20*), release tags or
  the published releases.
- Do not run git commit, git push, gh or any command that talks to GitHub; you have no
  credentials for it. The workflow checks and publishes your working-tree changes.
- Keep changes minimal and explain each one. If you are not sure a change is right,
  do not make it: describe it in your answer instead."""


def bump_spec(target):
    import importlib.util
    spec = importlib.util.spec_from_file_location("upstream_bump", ROOT / "builder/scripts/upstream-bump.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.TARGETS[target]


def prompt(kind, target, old, new, rev, context):
    spec = bump_spec(target)
    repo = spec["repo"]
    series = ", ".join("builder/patches/series/{}/".format(s) for s in spec["series"])
    compare = "https://github.com/alliedmodders/{}/compare/{}...{}".format(repo, old, new)
    head = (
        "Repository fmu1337/sourcemod-css34 (your working directory) builds SourceMod and Metamod:Source "
        "for Counter-Strike: Source v34 (legacy Source engine, SDK episode1, 32-bit Linux and Windows). "
        "Upstream code is patched by git patch series ({series}) applied to the exact pinned upstream "
        "commit; pins live in builder/lines.json. Read docs/MAINTAINING.md and docs/CHANGES.md first.\n\n"
        "This is an upstream bump of `{target}`: lines.json pin `{pin}` moves from alliedmodders/{repo} "
        "{old} to {new} (rev {rev}, branch {branch}). Upstream diff: {compare}\n"
        "To read upstream code, clone it with git into {workdir}/ (ignored by git), e.g. "
        "`git clone --filter=blob:none https://github.com/alliedmodders/{repo} {workdir}/{repo}`.\n"
    ).format(series=series, target=target, pin=spec["pin"], repo=repo, old=old, new=new, rev=rev,
             branch=spec["branch"], compare=compare, workdir=WORKDIR)
    ctx = ""
    if context:
        ctx = "\nContext from the bump workflow:\n\n" + Path(context).read_text(errors="replace")[-30000:] + "\n"
    if kind == "review":
        task = (
            "\nTASK (read-only review): the checked-out tree already carries the bump; CI runs on its PR. "
            "Do NOT modify any file of the repository (cloning into {workdir}/ is fine). Study the upstream "
            "changes between the two commits and how they meet this repository:\n"
            "1. files our patch series touch (diff --git headers in the .patch files);\n"
            "2. gamedata lookups (GetOffset/GetMemSig/GetKeyValue/GetAddress) against "
            "builder/assets/gamedata/ and testing/scripts/check-css34-gamedata.py;\n"
            "3. engine/SDK bindings that differ on episode1 (core/, extensions/sdktools, sdkhooks, cstrike);\n"
            "4. build changes (AMBuildScript, configure.py, submodule bumps such as sourcepawn, hl2sdk-manifests).\n"
            "Your final answer is posted as the PR comment. Answer with a short report in this shape:\n"
            "## What changed upstream that matters for CS:S v34\n"
            "## Risks and what to check on a test server\n"
            "## Changes needed in this repository (file and what), or \"nothing to change\"\n"
        ).format(workdir=WORKDIR)
    else:
        task = (
            "\nTASK (fix): the automated bump could not be applied; the workflow log is below. The working "
            "tree is a clean checkout of master. Make the smallest change that lets the bump through, "
            "directly in the working tree (the workflow commits it and opens a PR):\n"
            "1. set pins.{pin}.commit = {new} and pins.{pin}.rev = {rev} in builder/lines.json;\n"
            "2. run builder/scripts/patch-series.sh refresh <series> {workdir}/<series> for {series_list}; "
            "where a patch no longer applies, the conflict is left in {workdir}/<series>: adapt that patch "
            "file to the new upstream code (keep what it is for, see docs/CHANGES.md), then rerun the "
            "refresh until it passes;\n"
            "3. if gamedata lookups changed, extend builder/assets/gamedata/ with CS:S v34 values only when "
            "you can justify them; otherwise leave it and report;\n"
            "4. run python3 builder/lines.py gen and python3 builder/lines.py check.\n"
            "Only builder/lines.json, builder/patches/series/**, the files lines.py gen writes, "
            "builder/assets/gamedata/** and docs/CHANGES.md may change; anything else makes the workflow "
            "discard your work. Your final answer becomes the PR description: list every patch you changed "
            "and why, and the result of lines.py check. If you cannot fix it safely, revert your changes "
            "and explain what blocks it.\n"
        ).format(pin=spec["pin"], new=new, rev=rev, workdir=WORKDIR, series_list=", ".join(spec["series"]))
    return head + task + "\n" + SAFETY + "\n" + ctx


def changed_paths(base):
    # The repository in the current directory: the workflow runs a copy of this
    # script from outside the tree, so the diff under check cannot change it.
    out = subprocess.run(["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
                         check=True, capture_output=True, text=True).stdout
    paths, entries = [], out.split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if not entry:
            continue
        status, path = entry[:2], entry[3:]
        paths.append(path)
        if "R" in status or "C" in status:  # rename/copy: the source path follows
            paths.append(entries[i])
            i += 1
    if base != "HEAD":
        diff = subprocess.run(["git", "diff", "--name-only", "-z", base, "HEAD"], check=True,
                              capture_output=True, text=True).stdout
        paths.extend(p for p in diff.split("\0") if p)
    return sorted(set(paths))


def allowed(path):
    if any(path.startswith(p) for p in FIX_FORBIDDEN):
        return False
    return any(path == p or (p.endswith("/") and path.startswith(p)) for p in FIX_ALLOWED)


def check_paths(base):
    paths = changed_paths(base)
    bad = [p for p in paths if not allowed(p)]
    for p in paths:
        print(("FORBIDDEN " if p in bad else "") + p)
    if bad:
        raise SystemExit("FAIL: the fix changes files it may not touch: " + ", ".join(bad))
    return paths


def marker(target, new):
    return "<!-- css34-gemini-review {} {} -->".format(target, new)


def report(kind, summary, target=None, new=None):
    text = summary.strip() if summary else ""
    if kind == "review":
        head = "**Gemini review** of this bump (read-only, `google-github-actions/run-gemini-cli`):"
        lines = [marker(target, new)] if target and new else []
        lines += [head, "", text or "_Gemini gave no answer; see the workflow run._"]
    else:
        lines = [
            "Proposed by Gemini CLI after the automated bump could not be applied "
            "(`.github/workflows/upstream-bump.yml`). The workflow checked that only allowed files "
            "changed and that `lines.py check` passes; review it like any PR, nothing merges automatically.",
            "", "## Gemini's notes", "", text or "_Gemini gave no notes; see the workflow run._",
        ]
    out = "\n".join(lines) + "\n"
    if len(out) > COMMENT_LIMIT:
        out = out[:COMMENT_LIMIT] + "\n\n… (truncated; full answer in the workflow run summary)\n"
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prompt")
    p.add_argument("kind", choices=("review", "fix"))
    p.add_argument("--target", required=True)
    p.add_argument("--old", required=True)
    p.add_argument("--new", required=True)
    p.add_argument("--rev", required=True)
    p.add_argument("--context")
    p = sub.add_parser("check-paths")
    p.add_argument("--base", default="HEAD")
    p = sub.add_parser("report")
    p.add_argument("kind", choices=("review", "fix"))
    p.add_argument("--summary", type=Path, required=True)
    p.add_argument("--target")
    p.add_argument("--new")
    p.add_argument("--out", type=Path)
    p = sub.add_parser("marker")
    p.add_argument("--target", required=True)
    p.add_argument("--new", required=True)
    args = parser.parse_args()
    if args.cmd == "prompt":
        sys.stdout.write(prompt(args.kind, args.target, args.old, args.new, args.rev, args.context))
    elif args.cmd == "check-paths":
        check_paths(args.base)
    elif args.cmd == "marker":
        print(marker(args.target, args.new))
    else:
        summary = args.summary.read_text(errors="replace") if args.summary.exists() else ""
        text = report(args.kind, summary, args.target, args.new)
        if args.out:
            args.out.write_text(text)
        else:
            sys.stdout.write(text)


if __name__ == "__main__":
    main()
