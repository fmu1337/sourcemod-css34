# Maintaining

How pins, patches, releases, pointers, the frozen line and CI work. What we patch and why:
[CHANGES.md](CHANGES.md).

## Pins

`builder/lines.json` is the only source of pins (SourceMod / Metamod commits and revs, line status,
`known_bad` tags, smoke images). `python3 builder/lines.py gen` writes `builder/versions.env`,
`builder/generated/ci-matrix.json`, `builder/generated/tag-map.sh` and the README line table;
`python3 builder/lines.py check` fails on any stale generated file (CI runs it on every PR).

## Patch series

Each buildable line has `builder/patches/series/<line>/` and the Metamod 1.12 pin has
`builder/patches/series/MM_112/`: `<repo>/NNNN-*.patch` per repository (`sourcemod` / `metamod`, or a
submodule such as `sourcepawn`, `hl2sdk-manifests`), applied by `builder/patches/apply-series.sh` with
`git apply --index`. `series.json` holds the upstream commit and the tree each repository must have
afterwards; any other result fails the build. Our own code stays a script: the legacy-plugin bridge
(`apply-mmsource-oldbridge.sh`, `builder/patches/mm-oldbridge/`) and the MM 1.10 core it uses.

- After a pin change: `builder/scripts/patch-series.sh refresh <line | MM_112>` rebases the series
  (`git apply --3way`); on a conflict, fix the `.patch` and refresh again. Then `lines.py gen` and `check`.
- Edit a patch: change the checked-out tree, regenerate with `patch-series.sh refresh`.
- New line: an entry in `lines.json`, its own series, a target in `upstream-bump.py`, and any gamedata
  `check-css34-gamedata.py` asks for.

## Bumps

`.github/workflows/upstream-bump.yml` runs weekly: one PR per lagging target (`bump/sm12-latest`,
`bump/sm13-latest`, `bump/MM_112`) via `builder/scripts/upstream-bump.py` (moves the pin, refreshes the
series, runs `gen` / `check` and the gamedata check, lists upstream commits and risky paths). CI builds,
smokes and botplays the PR. The owner merges; the workflow then pushes the line's next tag. It needs
the owner's GitHub App (`vars.BUMP_APP_ID`, `secrets.BUMP_APP_KEY`).

Bumps of two lines in one week conflict once the first merges: both rewrite the generated pin copies
(`README.md`, `tag-map.sh`, ...), which list every line. `bump-refresh.yml` runs on each master push that
touches the pins or those copies and merges master into every open `bump/*` PR
(`builder/scripts/bump-refresh.py`). If only generated files conflict and the branch changed them only by
regenerating, it takes master's copy, runs `lines.py gen` and `check` and pushes the merge with the same App
token (so CI runs again); a clean merge is pushed only when `gen` changes something. Any other conflict
gets a PR comment and no push. By hand: merge master, `git checkout --theirs` the generated files,
`python3 builder/lines.py gen`.

With `secrets.GEMINI_API_KEY` (a free key from [Google AI Studio](https://aistudio.google.com/apikey)),
Gemini CLI (`google-github-actions/run-gemini-cli`) reviews a bump PR read-only (once per target commit,
posted as a PR comment) and, when a bump does not apply, proposes a minimal fix that the workflow opens as
its own PR from `gemini-fix/<target>`. Gemini runs in a job without any GitHub write token; the publishing
job accepts only its answer and diff, and only if the diff stays inside `lines.json`, the patch series,
gamedata, `docs/CHANGES.md` and the files `lines.py gen` writes, and `lines.py check` passes. Nothing merges
automatically. The free API tier is Flash-only (about 250 requests a day, current limits in AI Studio),
which a few bumps a week fit easily; `vars.GEMINI_MODEL` overrides the default `flash`. After adding or
rotating the key, dispatch Upstream bump with `gemini_smoke` on: one short read-only answer, no bump. On the free tier
Google may use prompts and answers to improve its products: they hold only this public repository's code.
(This replaced Jules, whose API Google shut down at the end of 2026.)

## Releases

- **Tags.** `1.<maj>.0.<SM rev>-mm<MM ver>`; a rebuild of the same pins gets `-r<N>`; tags never move.
  Push them through `release-tag.yml` (dispatch: `line`, master `sha`, optional `expected_tag`; it computes
  the next tag, skipping known-bad `-rN`, and refuses frozen / retired lines, pins whose base tag is known-bad and already tagged commits), or let
  `upstream-bump.yml` do it after a bump merge.
- **`release.yml`** builds the tag into a **prerelease** with generated notes, smokes the public URLs on
  the weekly OS matrix and runs botplay, then promotes it (GitHub *Latest* only for the default line),
  moves `line-<line>` and smokes the pointer. A red smoke leaves the prerelease and the old pointer.
  Windows assets never hold back promotion; `SHA256SUMS` is written last.
- **Assets.** `sourcemod-<ver>-git<rev>-css34-{linux.tar.gz|windows.zip}`,
  `mmsource-<ver>-git<mmrev>-css34-…`, the same files under fixed names
  (`sourcemod-css34-linux.tar.gz`, …), `VERSIONS.txt` (`key=value`: versions, commits, asset names,
  sha256) and `SHA256SUMS`. Every package carries `addons/{sourcemod,metamod}/css34-package.json`.
- **Never delete a release.** Other repositories link to the assets (12 deleted on 2026-11-03 broke
  them). After a pointer move, older releases of the line get a *superseded* note
  (`supersede-releases.py`). A broken build gets `known_bad` in `lines.json`: the base tag blocks its pins (no `-rN` of them is released), an exact `<base>-rN` marks one broken rebuild and *Release Maintenance* →
  `mark-known-bad` (prerelease + banner). *Release Maintenance* also re-publishes drafts; it has no delete.
- **Repoint / roll back a pointer:** Actions → *Release* → *Run workflow* on `master` with the target tag.
  It checks the tag (line, not known-bad, assets present), smokes it, promotes it if needed (never
  *Latest*) and moves the pointer with `FORCE_REPOINT=1`.

## Pointers (installer contract, `fmu1337/v34_server_base`)

```
releases/download/line-<line>/{sourcemod,mmsource}-css34-linux.tar.gz
releases/download/line-<line>/{SHA256SUMS,lines.json,VERSIONS.txt}
releases/download/lines-index/lines.json      # all lines
```

`lines.json` is `{line: {tag, sm_version, sm_commit, mm_version, mm_commit, extension_api,
extension_api_min, metamod_binary, smoke, …}}`. `line-sm11-oldstable` also serves
`mmsource-legacy-css34-linux.tar.gz` (MM 1.10.7). Pointers are Linux-only. Updates are serialized per
line, and an older tag never moves a pointer back. A pointer move uploads the whole new set first
(packages, `SHA256SUMS`, `VERSIONS.txt`, `lines.json`), then renames each old file aside and the new one
in; if a rename fails, every file goes back to the old set. GitHub cannot swap assets atomically, so for the
few seconds of the renames a download can 404 or mix the two sets: an installer retries a 404 and, when
`SHA256SUMS` does not match, downloads the set again (as `release-smoke.sh` does).

## The frozen line (`sm11-oldstable`)

SM 1.11.0.6970 dual-core, MM 1.12 git1227 + MM 1.10.7. Its pointer serves `1.11.0.6970-mm1.12.0-dual-r4`;
`lines.json` `frozen` records the sha256 of every asset. Master no longer has its build code, and the line
gets no upstream commits.

- **Fixes** (r4 added `HintTextPreByte`, #175) are commits on a branch from the current freeze tag
  (`sm11-freeze-r4`, branch `claude/sm11-refreeze-r4`). The owner pushes the next `1.11.0.6970-mm1.12.0-dual-rN`
  and `sm11-freeze-rN` on that commit: the tag runs that branch's `release.yml` (build, smoke, botplay,
  pointer). Then run *Freeze inputs* on `sm11-freeze-rN` with `publish: true` (approval in the
  `frozen-release` environment; it uploads `sm11-freeze-rN-inputs`), and open a master PR that changes only
  the `frozen` block (with `inputs_sha256`, the sha256 of the inputs release's `SHA256SUMS`, which
  the *Freeze inputs* run prints).
- **Rebuild** offline from the freeze tag and its inputs release (git mirrors, pinned downloads, the saved
  build image, `MANIFEST.json`): first check that `sha256sum <assets>/SHA256SUMS` is master's
  `frozen.inputs_sha256` (the r4 script predates the check; later freezes take it as
  `CSS34_INPUTS_SHA256`), then `git checkout sm11-freeze-r4 && builder/freeze/build-offline.sh <assets> <out>`
  (`--network none`). `testing/scripts/compare-package-abi.py` must find the same files, exports,
  `NEEDED` and `SONAME`.
- **Weekly** `frozen-verify.yml` checks the published files against `frozen.assets` and smokes the
  pointer on both Metamod builds.

## CI

- `ci.yml` (PRs, master, weekly): Linux builds in manylinux2014 with static ABI / glibc / import checks,
  Windows builds on `windows-2022` with native smoke, smoke on `centos:7`, `ubuntu:24.04`, `debian:13`
  for every active line, one botplay per line, host tests. Weekly suite: old OS images, botplay on
  `centos:7`, Wine smoke; `upstream-bump.yml` dispatches it every Monday (GitHub never fired a cron in
  `ci.yml`). Doc-only PRs skip build and server jobs; the `gate` job is the required check.
- `release.yml`, `release-tag.yml`, `upstream-bump.yml`, `bump-refresh.yml`: above. `frozen-verify.yml`, `freeze-inputs.yml`:
  the frozen line. `test-images.yml`: prebuilt smoke images (`ghcr.io/fmu1337/css34-test`).
- Packages move between jobs through the Actions cache; failure logs are kept 7 days.
- After workflow edits run `actionlint` (`testing/scripts/install-actionlint.sh`) and
  `bash testing/scripts/run-host-tests.sh`.
