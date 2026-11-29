#!/usr/bin/env bash
# Switch the per-line pointer release (tag line-<line>) to a smoke-tested build.
#
#   update-line-pointer.sh <line> <source-tag> <sm.tar.gz> <mm.tar.gz>
#
# Stable asset URLs (never renamed, never drafted):
#   releases/download/line-<line>/sourcemod-css34-linux.tar.gz
#   releases/download/line-<line>/mmsource-css34-linux.tar.gz
#   releases/download/line-<line>/SHA256SUMS
#   releases/download/line-<line>/VERSIONS.txt    key=value: versions, the original
#     asset names of the served tag and their sha256 (builder/scripts/release-versions.py)
#   releases/download/line-<line>/mmsource-legacy-css34-linux.tar.gz  (dual-core lines:
#     the MM 1.10.7 package, optional 5th argument; T2.6)
#   releases/download/line-<line>/lines.json      {"<line>": {...}} — this line only
#   releases/download/lines-index/lines.json      {"<line>": {...}, ...} — all lines
#
# Concurrency: release.yml serializes runs per line, so line-<line> has one
# writer. Different lines run in parallel, so lines-index/lines.json is never
# read-modify-written: it is rebuilt from every line-*/lines.json and checked
# again after upload (see publish_index).
#
# Swap (#199): every file of the set (packages, SHA256SUMS, VERSIONS.txt,
# lines.json) is uploaded as "<name>.next-<run>" first. Then, per file, the live
# "<name>" is renamed aside to "<name>.prev-<run>" and the upload renamed in. If
# any rename fails, the whole set is rolled back to the .prev files, so the
# pointer never stays on a mix of old and new files; the .prev files are deleted
# once the set is in. GitHub cannot replace an asset atomically: while the set
# is switched (two back-to-back API calls per file), a download can get a 404
# or one file of each generation. Clients retry on both, as release-smoke.sh
# does (a SHA256SUMS mismatch means: download the set again).
#
# The release title and notes are rewritten on every run (builder/scripts/pointer-notes.py):
# GitHub shows a pointer's first publication date, so the page itself says what it
# serves now, since when, and the sha256 of each file.
#
# Requires: gh (GH_TOKEN), python3, GITHUB_REPOSITORY. SMOKE=pass|fail: with
# fail, packages are left alone and only lines.json[line].candidate records it.
set -euo pipefail

LINE="${1:?line required}"
SRC_TAG="${2:?source tag required}"
SM_PKG="${3:?sm package required}"
MM_PKG="${4:?mm package required}"
LEGACY_MM_PKG="${5:-}"
SMOKE="${SMOKE:-pass}"
REPO="${GITHUB_REPOSITORY:?GITHUB_REPOSITORY required}"
PTR_TAG="line-${LINE}"
INDEX_TAG="lines-index"
TARGET="${TARGET:-${GITHUB_SHA:-$(git rev-parse HEAD)}}"
# Unique per run: parallel runs must never touch each other's temp assets.
RUN_KEY="${GITHUB_RUN_ID:-$$}-${GITHUB_RUN_ATTEMPT:-0}"
# Commit time of the tagged commit: when two tags of one line finish out of
# order, the older one must not switch the pointer back.
SRC_TIME="${SRC_TIME:-$(git show -s --format=%ct "$TARGET" 2>/dev/null || echo 0)}"
FORCE_REPOINT="${FORCE_REPOINT:-0}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

ensure_release() {
  local tag="$1" title="$2" notes="$3"
  if ! gh release view "$tag" --repo "$REPO" >/dev/null 2>&1; then
    # A parallel run (another line, for lines-index) may create it first.
    gh release create "$tag" --repo "$REPO" --target "$TARGET" \
      --title "$title" --notes "$notes" --latest=false \
      || gh release view "$tag" --repo "$REPO" >/dev/null
  fi
  # A pointer must never be a draft (draft asset URLs 404).
  if [[ "$(gh release view "$tag" --repo "$REPO" --json isDraft -q .isDraft)" == "true" ]]; then
    gh release edit "$tag" --repo "$REPO" --draft=false --latest=false
  fi
}

asset_id() {
  local tag="$1" name="$2"
  gh api "repos/${REPO}/releases/tags/${tag}" \
    -q ".assets[] | select(.name == \"${name}\") | .id" 2>/dev/null || true
}

# Not `gh … | grep -q`: under pipefail an early grep exit can SIGPIPE gh.
has_asset() {
  local names
  names="$(gh release view "$1" --repo "$REPO" --json assets -q '.assets[].name')"
  grep -qxF "$2" <<<"$names"
}

# Two phases (#199): stage_asset uploads <name>.next-<run> (retried);
# commit_set renames every staged file in, or rolls the set back.
stage_asset() {
  local tag="$1" src="$2" name="$3"
  local tmp_name="${name}.next-${RUN_KEY}"
  local next="${work}/upload/${tmp_name}"
  mkdir -p "${work}/upload"
  cp -f "$src" "$next"
  local stale attempt
  for attempt in 1 2 3 4; do
    stale="$(asset_id "$tag" "$tmp_name")"
    if [[ -n "$stale" ]]; then
      gh api -X DELETE "repos/${REPO}/releases/assets/${stale}" >/dev/null 2>&1 || true
    fi
    if gh release upload "$tag" --repo "$REPO" "$next" && [[ -n "$(asset_id "$tag" "$tmp_name")" ]]; then
      return 0
    fi
    echo "upload of ${tmp_name} failed (attempt ${attempt}); retrying" >&2
    sleep $((attempt * 5))
  done
  echo "upload of ${tmp_name} did not appear" >&2
  exit 1
}

# Live <name> aside to <name>.prev-<run>, the staged upload in. Returns 1 on
# failure (commit_set rolls back). line-<line> has a single writer.
commit_asset() {
  local tag="$1" name="$2"
  local tmp_name="${name}.next-${RUN_KEY}" prev_name="${name}.prev-${RUN_KEY}"
  local new_id old_id attempt
  new_id="$(asset_id "$tag" "$tmp_name")"
  [[ -n "$new_id" ]] || { echo "staged ${tmp_name} is missing" >&2; return 1; }
  for attempt in 1 2 3 4 5; do
    old_id="$(asset_id "$tag" "$name")"
    if [[ -n "$old_id" ]] && ! gh api -X PATCH "repos/${REPO}/releases/assets/${old_id}" -f name="$prev_name" >/dev/null; then
      sleep "$attempt"
      continue
    fi
    if gh api -X PATCH "repos/${REPO}/releases/assets/${new_id}" -f name="$name" >/dev/null; then
      echo "==> ${tag}/${name} ← ${tmp_name}"
      return 0
    fi
    sleep "$attempt"
  done
  echo "could not rename ${tag}/${tmp_name} → ${name}" >&2
  return 1
}

# Put <name>.prev-<run> back as <name> (the new file, if in, is deleted).
restore_asset() {
  local tag="$1" name="$2" prev_id cur_id attempt
  prev_id="$(asset_id "$tag" "${name}.prev-${RUN_KEY}")"
  [[ -n "$prev_id" ]] || return 0
  for attempt in 1 2 3 4 5; do
    cur_id="$(asset_id "$tag" "$name")"
    if [[ -n "$cur_id" ]]; then
      gh api -X DELETE "repos/${REPO}/releases/assets/${cur_id}" >/dev/null 2>&1 || true
    fi
    if gh api -X PATCH "repos/${REPO}/releases/assets/${prev_id}" -f name="$name" >/dev/null; then
      echo "==> ${tag}/${name} rolled back" >&2
      return 0
    fi
    sleep "$attempt"
  done
  echo "could not roll back ${tag}/${name} (left as ${name}.prev-${RUN_KEY})" >&2
  return 1
}

# commit_set <tag> <name>...: all staged files in, or all of them back out.
commit_set() {
  local tag="$1" name back id
  shift
  for name in "$@"; do
    if ! commit_asset "$tag" "$name"; then
      echo "==> switching ${tag} failed at ${name}; rolling back $*" >&2
      for back in "$@"; do
        restore_asset "$tag" "$back" || true
      done
      exit 1
    fi
  done
  for name in "$@"; do
    id="$(asset_id "$tag" "${name}.prev-${RUN_KEY}")"
    if [[ -n "$id" ]]; then
      gh api -X DELETE "repos/${REPO}/releases/assets/${id}" >/dev/null 2>&1 || true
    fi
  done
}

# lines-index/lines.json has a writer per line (parallel runs): its staged
# upload replaces whatever is live, and publish_index rebuilds and checks it
# afterwards, so a lost write is redone by the last writer.
replace_asset() {
  local tag="$1" src="$2" name="$3"
  local tmp_name="${name}.next-${RUN_KEY}"
  local new_id old_id attempt
  stage_asset "$tag" "$src" "$name"
  new_id="$(asset_id "$tag" "$tmp_name")"
  [[ -n "$new_id" ]] || { echo "staged ${tmp_name} is missing" >&2; exit 1; }
  for attempt in 1 2 3 4 5; do
    old_id="$(asset_id "$tag" "$name")"
    if [[ -n "$old_id" ]]; then
      # Tolerate a concurrent run having deleted it already.
      gh api -X DELETE "repos/${REPO}/releases/assets/${old_id}" >/dev/null 2>&1 || true
    fi
    # Fails (422) if a concurrent run renamed its upload in between: retry.
    if gh api -X PATCH "repos/${REPO}/releases/assets/${new_id}" -f name="$name" >/dev/null; then
      echo "==> ${tag}/${name} ← $(basename "$src")"
      return 0
    fi
    sleep "$attempt"
  done
  echo "could not rename ${tag}/${tmp_name} → ${name}" >&2
  exit 1
}

# Files a failed earlier run left on the pointer (one writer per line-<line>,
# so none of them belongs to a running job): staged <name>.next-<run> uploads
# are deleted; a <name>.prev-<run> goes back to <name> if that is missing (the
# run died between its two renames), else it is deleted.
drop_stale_staged() {
  local tag="$1" id name base
  while read -r id name; do
    [[ -n "$id" ]] || continue
    if [[ "$name" == *.prev-* ]]; then
      base="${name%.prev-*}"
      if [[ -z "$(asset_id "$tag" "$base")" ]] &&
          gh api -X PATCH "repos/${REPO}/releases/assets/${id}" -f name="$base" >/dev/null; then
        echo "==> ${tag}/${base} restored from ${name}" >&2
        continue
      fi
    fi
    gh api -X DELETE "repos/${REPO}/releases/assets/${id}" >/dev/null 2>&1 || true
  done < <(gh api "repos/${REPO}/releases/tags/${tag}" \
    -q ".assets[] | select((.name | test(\"[.](next|prev)-[0-9]+-[0-9]+$\")) and (.name | endswith(\"-${RUN_KEY}\") | not)) | \"\\(.id) \\(.name)\"" 2>/dev/null || true)
}

# Merge every published line-*/lines.json into one {line: entry} document.
build_index() {
  local out="$1" dir="${work}/index-src"
  rm -rf "$dir"
  mkdir -p "$dir"
  local tag
  while IFS= read -r tag; do
    [[ -n "$tag" ]] || continue
    mkdir -p "${dir}/${tag}"
    if has_asset "$tag" lines.json; then
      gh release download "$tag" --repo "$REPO" -p lines.json -D "${dir}/${tag}"
    fi
  done < <(gh api --paginate "repos/${REPO}/releases?per_page=100" \
    -q '.[] | select(.draft == false and (.tag_name | startswith("line-"))) | .tag_name')
  python3 - "$dir" "$out" <<'PY'
import json, pathlib, sys
src, out = pathlib.Path(sys.argv[1]), sys.argv[2]
index = {}
for f in sorted(src.glob("*/lines.json")):
    index.update(json.loads(f.read_text()))
with open(out, "w") as fh:
    json.dump(dict(sorted(index.items())), fh, indent=2)
    fh.write("\n")
PY
}

# Upload the rebuilt index, then rebuild again from the sources. Any run whose
# upload missed a line written in between sees the difference and re-uploads,
# so the last writer always leaves a complete index.
publish_index() {
  local attempt
  for attempt in 1 2 3 4 5; do
    build_index "${work}/index.json"
    replace_asset "$INDEX_TAG" "${work}/index.json" lines.json
    sleep $((5 + RANDOM % 10))
    build_index "${work}/index.check.json"
    if cmp -s "${work}/index.json" "${work}/index.check.json"; then
      cat "${work}/index.json"
      return 0
    fi
    echo "==> lines-index changed while publishing (attempt ${attempt}); rebuilding"
  done
  echo "lines-index did not settle after 5 attempts" >&2
  exit 1
}

manifest="$(tar -xzOf "$SM_PKG" addons/sourcemod/css34-package.json)"
mm_manifest="$(tar -xzOf "$MM_PKG" addons/metamod/css34-package.json)"
if [[ -n "$LEGACY_MM_PKG" ]]; then
  legacy_binary="$(tar -xzOf "$LEGACY_MM_PKG" addons/metamod/css34-package.json \
    | python3 -c 'import json,sys; print(json.load(sys.stdin).get("metamod_binary",""))')"
  [[ "$legacy_binary" == metamod.1.ep1 ]] \
    || { echo "legacy MM package $LEGACY_MM_PKG is not a metamod.1.ep1 build ($legacy_binary)" >&2; exit 1; }
fi

ensure_release "$PTR_TAG" "${PTR_TAG} (stable pointer)" \
  "Stable pointer for line \`${LINE}\`: always the latest smoke-passed build. Asset names never change; see lines.json for the source tag."
ensure_release "$INDEX_TAG" "lines-index" \
  "Machine-readable index of css34 line pointers (lines.json). Updated by release.yml."

# This line's own entry (only this line's runs write it).
line_json="${work}/lines.json"
if has_asset "$PTR_TAG" lines.json; then
  gh release download "$PTR_TAG" --repo "$REPO" -p lines.json -D "$work"
else
  echo '{}' > "$line_json"
fi

decision="${work}/decision"
LEGACY_ASSET="${LEGACY_MM_PKG:+1}" python3 - "$line_json" "$LINE" "$SRC_TAG" "$SMOKE" "$manifest" "$mm_manifest" "$PTR_TAG" "$REPO" "$SRC_TIME" "$FORCE_REPOINT" "$decision" <<'PY'
import json, os, re, sys, datetime

path, line, tag, smoke, sm_raw, mm_raw, ptr, repo, src_time, force_repoint, decision = sys.argv[1:12]

try:
    sm = json.loads(sm_raw)
except Exception as e:
    sys.exit(f"Invalid SM package manifest JSON: {e}")

try:
    mm = json.loads(mm_raw)
except Exception as e:
    sys.exit(f"Invalid MM package manifest JSON: {e}")

req_fields = ["sm_version", "sm_commit", "mm_version", "mm_commit", "extension_api", "extension_api_min", "metamod_binary"]
for f in req_fields:
    if f not in sm or sm[f] is None or sm[f] == "":
        sys.exit(f"SM manifest missing required field '{f}'")
    if f in ("sm_version", "sm_commit", "mm_version", "mm_commit", "metamod_binary") and sm[f] in ("null", "custom", "unknown"):
        sys.exit(f"SM manifest field '{f}' has placeholder value {sm[f]!r}")

for f in ("mm_version", "mm_commit", "metamod_binary"):
    if f not in mm or mm[f] is None or mm[f] == "":
        sys.exit(f"MM manifest missing required field '{f}'")
    if mm[f] != sm[f]:
        sys.exit(f"MM and SM manifest mismatch for '{f}': MM={mm[f]!r}, SM={sm[f]!r}")

sha_re = re.compile(r'^[0-9a-fA-F]{7,40}$')
if not sha_re.match(str(sm["sm_commit"])):
    sys.exit(f"Invalid sm_commit format: {sm['sm_commit']!r}")
if not sha_re.match(str(sm["mm_commit"])):
    sys.exit(f"Invalid mm_commit format: {sm['mm_commit']!r}")
src_time = int(src_time or 0)
force = force_repoint == "1"
current = json.load(open(path)).get(line)
now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
served_time = int((current or {}).get("source_commit_time") or 0)
if not force and smoke == "pass" and current and current.get("smoke") == "pass" and served_time > src_time:
    # A newer tag of this line already switched the pointer: leave it.
    open(decision, "w").write("stale")
    print(f"pointer already serves {current['tag']} (commit time {served_time} > {src_time}); not switching",
          file=sys.stderr)
    sys.exit(0)
open(decision, "w").write("switch" if smoke == "pass" else "record")
if smoke == "pass":
    entry = {
        "tag": tag,
        "pointer_tag": ptr,
        "sm_version": sm["sm_version"],
        "sm_commit": sm["sm_commit"],
        "mm_version": mm["mm_version"],
        "mm_commit": mm["mm_commit"],
        "extension_api": sm["extension_api"],
        "extension_api_min": sm["extension_api_min"],
        "metamod_binary": mm["metamod_binary"],
        "smoke": "pass",
        "source_commit_time": src_time,
        "updated": now,
        "sourcemod_url": f"https://github.com/{repo}/releases/download/{ptr}/sourcemod-css34-linux.tar.gz",
        "mmsource_url": f"https://github.com/{repo}/releases/download/{ptr}/mmsource-css34-linux.tar.gz",
    }
    if os.environ.get("LEGACY_ASSET") == "1":
        entry["mmsource_legacy_url"] = (
            f"https://github.com/{repo}/releases/download/{ptr}/mmsource-legacy-css34-linux.tar.gz")
else:
    # The pointer keeps serving the last passing build (if any); only note the
    # failed candidate. A line that never passed has tag=null, smoke=fail.
    entry = current or {"tag": None, "pointer_tag": ptr, "smoke": "fail"}
    entry["candidate"] = {"tag": tag, "smoke": "fail", "updated": now}
with open(path, "w") as fh:
    json.dump({line: entry}, fh, indent=2)
    fh.write("\n")
PY
cat "$line_json"
if [[ "$(cat "$decision")" == "stale" ]]; then
  echo "::notice::line-${LINE} already serves a newer tag than ${SRC_TAG}; pointer unchanged"
  publish_index
  exit 0
fi

if [[ "$SMOKE" == "pass" ]]; then
  cp -f "$SM_PKG" "${work}/sourcemod-css34-linux.tar.gz"
  cp -f "$MM_PKG" "${work}/mmsource-css34-linux.tar.gz"
  sums=(sourcemod-css34-linux.tar.gz mmsource-css34-linux.tar.gz)
  if [[ -n "$LEGACY_MM_PKG" ]]; then
    cp -f "$LEGACY_MM_PKG" "${work}/mmsource-legacy-css34-linux.tar.gz"
    sums+=(mmsource-legacy-css34-linux.tar.gz)
  fi
  (cd "$work" && sha256sum "${sums[@]}" > SHA256SUMS)
  python3 "$HERE/release-versions.py" --repo "$REPO" \
    --tag "$SRC_TAG" --pointer "$PTR_TAG" --sm-linux "$SM_PKG" --mm-linux "$MM_PKG" \
    ${LEGACY_MM_PKG:+--mm-legacy-linux "$LEGACY_MM_PKG"} > "${work}/VERSIONS.txt"
  set_files=("${sums[@]}" SHA256SUMS VERSIONS.txt lines.json)
elif has_asset "$PTR_TAG" SHA256SUMS; then
  gh release download "$PTR_TAG" --repo "$REPO" -p SHA256SUMS -D "$work"
  set_files=()
else
  set_files=()
fi
# A failed smoke only records the candidate in lines.json (${work}/lines.json).
[[ "${#set_files[@]}" -gt 0 ]] || set_files=(lines.json)
drop_stale_staged "$PTR_TAG"
for f in "${set_files[@]}"; do
  stage_asset "$PTR_TAG" "${work}/${f}" "$f"
done
commit_set "$PTR_TAG" "${set_files[@]}"
notes_args=(--repo "$REPO" --line "$LINE" --lines-json "$line_json")
[[ ! -f "${work}/SHA256SUMS" ]] || notes_args+=(--sums "${work}/SHA256SUMS")
python3 "$HERE/pointer-notes.py" "${notes_args[@]}" > "${work}/notes.md"
ptr_title="$(python3 "$HERE/pointer-notes.py" "${notes_args[@]}" --title)"
gh release edit "$PTR_TAG" --repo "$REPO" --title "$ptr_title" --notes-file "${work}/notes.md"
publish_index
