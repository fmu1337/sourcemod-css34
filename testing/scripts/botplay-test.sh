#!/usr/bin/env bash
# Built or released packages + SMAC + botplay recording session.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SERVER_DIR="${SERVER_DIR:?SERVER_DIR is required}"

BOTPLAY_PROFILE="${BOTPLAY_PROFILE:-built}"
MAP="${MAP:-de_dust2}"
PORT="${PORT:-27015}"
RECORD_SECS="${RECORD_SECS:-600}"
TIMEOUT_SECS="${TIMEOUT_SECS:-$((RECORD_SECS + 180))}"
BOTPLAY_CFG="${BOTPLAY_CFG:-botplay-stress.cfg}"
BOTPLAY_MAPS="${BOTPLAY_MAPS:-de_dust2,de_inferno,de_nuke}"
INSTALL_BOTPLAY_PLUGINS="${INSTALL_BOTPLAY_PLUGINS:-1}"
LOG_FILE="${LOG_FILE:-${SERVER_DIR}/botplay-run.log}"
BOTPLAY_LOG="${BOTPLAY_LOG:-${SERVER_DIR}/botplay.log}"
REPORT_JSON="${REPORT_JSON:-${SERVER_DIR}/botplay-report.json}"
REPORT_TXT="${REPORT_TXT:-${SERVER_DIR}/botplay-report.txt}"
SRCDS_BINARY="${SRCDS_BINARY:-./srcds_i686}"
SMOKE_VERBOSE="${SMOKE_VERBOSE:-1}"
SMOKE_CONDEBUG="${SMOKE_CONDEBUG:-1}"
ENGINE_CONSOLE_LOG="${SERVER_DIR}/cstrike/console.log"
SM_LOG_DIR="${SERVER_DIR}/cstrike/addons/sourcemod/logs"

case "${BOTPLAY_PROFILE}" in
  built|release)
    # "built" = CI artifacts or local tarballs; "release" = same install path
    # (pass SM_PACKAGE + MM_PACKAGE from a GitHub Release tag).
    if [[ -z "${MM_VERSION_EXPECT:-}" || -z "${SM_VERSION_EXPECT:-}" ]]; then
      if [[ -f "${ROOT}/builder/resolve-version.sh" ]]; then
        eval "$(
          CSS34_LINE="${CSS34_LINE:-sm13-latest}" bash -c "
            source '${ROOT}/builder/resolve-version.sh' >/dev/null 2>&1
            echo \"RESOLVED_SM_REV='\${SOURCEMOD_GIT_REV}'\"
            echo \"RESOLVED_SM_MAJOR='\${SOURCEMOD_MAJOR}'\"
            echo \"RESOLVED_MM_MODE='\${MMS_MODE}'\"
          "
        )"
        if [[ -n "${RESOLVED_SM_REV:-}" ]]; then
          SM_VERSION_EXPECT="${SM_VERSION_EXPECT:-1.${RESOLVED_SM_MAJOR}.0.${RESOLVED_SM_REV}}"
          if [[ -z "${MM_VERSION_EXPECT:-}" ]]; then
            case "${RESOLVED_MM_MODE:-}" in
              1.10) MM_VERSION_EXPECT="1.10.7" ;;
              1.12) MM_VERSION_EXPECT="1.12.0" ;;
              2.0)  MM_VERSION_EXPECT="2.0.0" ;;
              *)    MM_VERSION_EXPECT="1.12.0" ;;
            esac
          fi
        fi
      fi
    fi
    MM_VERSION_EXPECT="${MM_VERSION_EXPECT:-1.10.7}"
    SM_VERSION_EXPECT="${SM_VERSION_EXPECT:-1.11.0.6970}"
    BOTPLAY_PROFILE=built
    ;;
  *)
    echo "Unknown BOTPLAY_PROFILE=${BOTPLAY_PROFILE} (use built or release)" >&2
    exit 1
    ;;
esac

MIN_ROUND_START="${MIN_ROUND_START:-3}"
MIN_ROUND_END="${MIN_ROUND_END:-3}"
MIN_PLAYER_DEATH="${MIN_PLAYER_DEATH:-8}"
MIN_SMAC_RUNNING="${MIN_SMAC_RUNNING:-14}"
MIN_ABI_PROBE_CLEAN="${MIN_ABI_PROBE_CLEAN:-3}"
MIN_ABI_PROBE_FAIL="${MIN_ABI_PROBE_FAIL:-0}"
MIN_OTD_HITS="${MIN_OTD_HITS:-1}"
MIN_MAP_ROTATIONS="${MIN_MAP_ROTATIONS:-1}"
MIN_SM_PROBE_OK="${MIN_SM_PROBE_OK:-75}"
MIN_SM_PROBE_FAIL="${MIN_SM_PROBE_FAIL:-0}"
# css34_cstrike_forward_probe counters (last "[css34_cs_probe] round=" line).
MIN_CS_TERMINATE="${MIN_CS_TERMINATE:-1}"
MIN_CS_BUY="${MIN_CS_BUY:-1}"
MIN_CS_PRICE="${MIN_CS_PRICE:-1}"
MIN_CS_NATIVES="${MIN_CS_NATIVES:-1}"

cd "${SERVER_DIR}"
export LD_LIBRARY_PATH=".:bin:${LD_LIBRARY_PATH:-}"

rm -f "${LOG_FILE}" "${BOTPLAY_LOG}" "${REPORT_JSON}" "${REPORT_TXT}"
# errors_*.log too: the SM log gate scans every *.log, and a file left by an
# earlier run in this SERVER_DIR would fail this one.
rm -f "${SM_LOG_DIR}"/L*.log "${SM_LOG_DIR}"/errors_*.log 2>/dev/null || true
mkdir -p "${SM_LOG_DIR}"

if [[ ! -x "${SRCDS_BINARY}" ]]; then
  if [[ -x ./srcds_i486 ]]; then
    SRCDS_BINARY=./srcds_i486
  else
    echo "No srcds_i686/i486 binary found" >&2
    exit 1
  fi
fi

if ! command -v expect >/dev/null 2>&1; then
  echo "expect is required for botplay recording" >&2
  exit 1
fi

if [[ "${SKIP_INSTALL_ADDONS:-0}" != "1" ]]; then
  case "${BOTPLAY_PROFILE}" in
    built)
      if [[ -z "${SM_PACKAGE:-}" || -z "${MM_PACKAGE:-}" ]]; then
        echo "built profile requires SM_PACKAGE and MM_PACKAGE" >&2
        exit 1
      fi
      export SM_PACKAGE MM_PACKAGE SERVER_DIR
      "${ROOT}/testing/scripts/install-addons.sh"
      ;;
  esac
fi

# SM 1.12+ geoip.ext needs a *.mmdb under configs/geoip (packages do not ship it).
# Without it SMAC core fails: Required extension "GeoIP" not running.
if [[ "${INSTALL_GEOIP2_DB:-1}" == "1" ]]; then
  export SERVER_DIR CACHE_DIR="${CACHE_DIR:-${ROOT}/.ci-cache}"
  "${ROOT}/testing/scripts/install-geoip2-db.sh"
fi

mkdir -p "${SERVER_DIR}/cstrike/cfg"
cp -f "${ROOT}/testing/cfg/botplay-server.cfg" "${SERVER_DIR}/cstrike/cfg/botplay-server.cfg"
if [[ -f "${ROOT}/testing/cfg/${BOTPLAY_CFG}" ]]; then
  cp -f "${ROOT}/testing/cfg/${BOTPLAY_CFG}" "${SERVER_DIR}/cstrike/cfg/${BOTPLAY_CFG}"
fi

if [[ -n "${BOTPLAY_MAPS}" ]]; then
  KEEP_MAPS="${BOTPLAY_MAPS}" SERVER_DIR="${SERVER_DIR}" "${ROOT}/testing/scripts/trim-server-maps.sh"
fi

export SERVER_DIR BOTPLAY_PROFILE MM_VERSION_EXPECT SM_VERSION_EXPECT
if [[ "${INSTALL_BOTPLAY_PLUGINS}" == "1" ]]; then
  "${ROOT}/testing/scripts/install-botplay-plugins.sh"
fi
if [[ "${INSTALL_SMAC:-1}" == "1" ]]; then
  "${ROOT}/testing/scripts/install-smac.sh"
  if [[ "${SMAC_SET:-all}" != "all" || "${DISABLE_STOCK_PLUGINS:-0}" == "1" ]]; then
    "${ROOT}/testing/scripts/prepare-botplay-plugins.sh"
  fi
elif [[ "${DISABLE_STOCK_PLUGINS:-0}" == "1" ]]; then
  SM_DISABLED="${SERVER_DIR}/cstrike/addons/sourcemod/plugins-disabled"
  SM_PLUGINS="${SERVER_DIR}/cstrike/addons/sourcemod/plugins"
  mkdir -p "${SM_DISABLED}"
  shopt -s nullglob
  for smx in "${SM_PLUGINS}"/*.smx; do mv -f "${smx}" "${SM_DISABLED}/"; done
  shopt -u nullglob
fi

echo "Starting ${BOTPLAY_PROFILE} botplay recording (binary=${SRCDS_BINARY}, map=${MAP}, cfg=${BOTPLAY_CFG}, record=${RECORD_SECS}s)"
export SERVER_DIR MAP PORT SRCDS_BINARY BOTPLAY_LOG RECORD_SECS BOTPLAY_CFG
export CONSOLE_PROBE_TIMEOUT="${TIMEOUT_SECS}"
export SMOKE_VERBOSE SMOKE_CONDEBUG
rm -f "${ENGINE_CONSOLE_LOG}"

record_rc=0
/usr/bin/expect "${ROOT}/testing/scripts/botplay-record.exp" >"${LOG_FILE}" 2>&1 || {
  record_rc=$?
  echo "Botplay recording failed (exit=${record_rc}, see ${LOG_FILE})" >&2
  tail -n 120 "${LOG_FILE}" >&2 || true
  if [[ -f "${BOTPLAY_LOG}" ]]; then
    echo "----- botplay.log (last 120) -----" >&2
    tail -n 120 "${BOTPLAY_LOG}" >&2 || true
  fi
  if [[ -f "${ENGINE_CONSOLE_LOG}" ]]; then
    echo "----- cstrike/console.log (last 120) -----" >&2
    tail -n 120 "${ENGINE_CONSOLE_LOG}" >&2 || true
  fi
}

export RECORD_SECS MAP BOTPLAY_PROFILE MM_VERSION_EXPECT SM_VERSION_EXPECT BOTPLAY_CFG
chmod +x "${ROOT}/testing/scripts/parse-botplay-logs.sh"
if [[ -f "${ENGINE_CONSOLE_LOG}" || -f "${BOTPLAY_LOG}" ]]; then
  "${ROOT}/testing/scripts/parse-botplay-logs.sh" "${SERVER_DIR}" "${REPORT_JSON}" "${REPORT_TXT}" || true
fi

record_failed=0
require_min() {
  local label="$1" actual="$2" min="$3"
  if [[ "${actual}" -ge "${min}" ]]; then
    echo "OK: ${label} (${actual} >= ${min})"
  else
    echo "FAIL: ${label} (${actual} < ${min})" >&2
    record_failed=1
  fi
}

json_events_field() {
  local file="$1" key="$2"
  awk -v key="${key}" '
    $0 ~ "\"events\"" { in_events=1; next }
    in_events && $0 ~ "\"" key "\"" {
      for (i = 1; i <= NF; i++) {
        if ($i ~ /^[0-9]+,?$/ || $i ~ /^[0-9]+$/) {
          gsub(/,/, "", $i)
          print $i
          exit
        }
      }
    }
    in_events && $0 ~ /^\s*\}/ { in_events=0 }
  ' "${file}"
}

json_nested_field() {
  local file="$1" section="$2" key="$3"
  awk -v section="${section}" -v key="${key}" '
    $0 ~ "\"" section "\"" { in_section=1; next }
    in_section && $0 ~ "\"" key "\"" {
      for (i = 1; i <= NF; i++) {
        if ($i ~ /^[0-9]+,?$/ || $i ~ /^[0-9]+$/ || $i ~ /^true,?$/ || $i ~ /^false,?$/) {
          gsub(/,/, "", $i)
          print $i
          exit
        }
      }
    }
    in_section && $0 ~ /^\s*\}/ { in_section=0 }
  ' "${file}"
}

round_start="$(json_events_field "${REPORT_JSON}" round_start)"
round_end="$(json_events_field "${REPORT_JSON}" round_end)"
player_death="$(json_events_field "${REPORT_JSON}" player_death)"
smac_running="$(json_nested_field "${REPORT_JSON}" smac running_plugins)"
crash="$(json_nested_field "${REPORT_JSON}" stability crash)"

round_start="${round_start:-0}"
round_end="${round_end:-0}"
player_death="${player_death:-0}"
smac_running="${smac_running:-0}"

if [[ "${record_rc}" -ne 0 ]]; then
  echo "FAIL: botplay recording exited with status ${record_rc}" >&2
  record_failed=1
fi

require_min "round_start events" "${round_start}" "${MIN_ROUND_START}"
require_min "round_end events" "${round_end}" "${MIN_ROUND_END}"
require_min "player_death events" "${player_death}" "${MIN_PLAYER_DEATH}"
require_min "SMAC running plugins" "${smac_running}" "${MIN_SMAC_RUNNING}"
smac_failed="$(json_nested_field "${REPORT_JSON}" smac failed_plugins)"
if [[ "${smac_failed:-0}" -gt 0 ]]; then
  echo "FAIL: SMAC plugins in <Failed> state (${smac_failed})" >&2
  record_failed=1
else
  echo "OK: no failed SMAC plugins"
fi

# The same SourceMod error-log gate as smoke: a plugin throwing native errors
# all session used to pass (#194).
if bash "${ROOT}/testing/scripts/check-sm-logs.sh" "${SM_LOG_DIR}"; then
  :
else
  record_failed=1
fi

if [[ "${crash}" == "True" || "${crash}" == "true" ]]; then
  echo "FAIL: crash marker in botplay logs" >&2
  record_failed=1
else
  echo "OK: no crash marker"
fi

# Anchored to the `meta version` / `sm version` replies: a bare substring
# 1.12.0 was satisfied by "SourceMod Version: 1.12.0.x" (#194).
if grep -Fq "Metamod:Source version ${MM_VERSION_EXPECT}" "${BOTPLAY_LOG}" 2>/dev/null; then
  echo "OK: Metamod version ${MM_VERSION_EXPECT}"
else
  echo "FAIL: Metamod version ${MM_VERSION_EXPECT} not found in botplay log" >&2
  record_failed=1
fi
if grep -Fq "SourceMod Version: ${SM_VERSION_EXPECT}" "${BOTPLAY_LOG}" 2>/dev/null; then
  echo "OK: SourceMod version ${SM_VERSION_EXPECT}"
else
  echo "FAIL: SourceMod version ${SM_VERSION_EXPECT} not found in botplay log" >&2
  record_failed=1
fi

# SDK Tools / SDK Hooks must be listed after forced sdkhooks load (see botplay-record.exp).
# Only `sm exts list` rows count ("[NN] SDK Tools (1.13...)"), not any mention.
for required_ext in 'BinTools' 'SDK Tools' 'CS Tools' 'SDK Hooks'; do
  if grep -Eq "^[[:space:]]*\[[0-9]+\] ${required_ext} \(" "${BOTPLAY_LOG}" 2>/dev/null; then
    echo "OK: required extension (${required_ext}) in botplay log"
  else
    echo "FAIL: required extension (${required_ext}) missing from botplay log" >&2
    record_failed=1
  fi
done

if grep -Eiq '<FAILED>' "${BOTPLAY_LOG}" 2>/dev/null; then
  echo "FAIL: failed extension(s) in botplay sm exts list" >&2
  grep -Ei '<FAILED>' "${BOTPLAY_LOG}" >&2 || true
  record_failed=1
else
  echo "OK: no <FAILED> extensions in botplay log"
fi

# css34 OnTakeDamage vtables must be the packaged overlay (linux 61).
sdkhooks_gd="${SERVER_DIR}/cstrike/addons/sourcemod/gamedata/sdkhooks.games/game.cstrike.txt"
if [[ -f "${sdkhooks_gd}" ]]; then
  if ! grep -A4 -E '^[[:space:]]*"OnTakeDamage"[[:space:]]*$' "${sdkhooks_gd}" \
      | grep -qE '"linux"[[:space:]]+"61"'; then
    echo "FAIL: sdkhooks OnTakeDamage linux offset is not css34 61 in ${sdkhooks_gd}" >&2
    grep -A5 -E '^[[:space:]]*"OnTakeDamage"[[:space:]]*$' "${sdkhooks_gd}" >&2 || true
    record_failed=1
  else
    echo "OK: sdkhooks OnTakeDamage linux offset is 61 (css34)"
  fi
else
  echo "FAIL: missing sdkhooks gamedata ${sdkhooks_gd}" >&2
  record_failed=1
fi

abi_probe_clean="$(json_nested_field "${REPORT_JSON}" stress abi_probe_clean_rounds)"
abi_probe_fail="$(json_nested_field "${REPORT_JSON}" stress abi_probe_fail_rounds)"
map_rotations="$(json_nested_field "${REPORT_JSON}" stress map_rotations)"
otd_hits="$(json_nested_field "${REPORT_JSON}" stress on_take_damage_log_lines)"
abi_probe_clean="${abi_probe_clean:-0}"
abi_probe_fail="${abi_probe_fail:-0}"
map_rotations="${map_rotations:-0}"
otd_hits="${otd_hits:-0}"

require_min "abi_probe clean rounds" "${abi_probe_clean}" "${MIN_ABI_PROBE_CLEAN}"
if [[ "${abi_probe_fail}" -gt "${MIN_ABI_PROBE_FAIL}" ]]; then
  echo "FAIL: abi_probe fail rounds (${abi_probe_fail} > ${MIN_ABI_PROBE_FAIL})" >&2
  record_failed=1
else
  echo "OK: abi_probe fail rounds (${abi_probe_fail} <= ${MIN_ABI_PROBE_FAIL})"
fi
require_min "map rotations" "${map_rotations}" "${MIN_MAP_ROTATIONS}"
require_min "OnTakeDamage hook hits (logged)" "${otd_hits}" "${MIN_OTD_HITS}"

sm_probe_round_ok=0
sm_probe_round_fail=0
sm_probe_sources=()
if compgen -G "${SM_LOG_DIR}"/*.log >/dev/null; then
  while IFS= read -r -d '' f; do
    sm_probe_sources+=("${f}")
  done < <(find "${SM_LOG_DIR}" -maxdepth 1 -name '*.log' -print0 2>/dev/null)
fi
[[ -f "${ENGINE_CONSOLE_LOG}" ]] && sm_probe_sources+=("${ENGINE_CONSOLE_LOG}")
[[ -f "${BOTPLAY_LOG}" ]] && sm_probe_sources+=("${BOTPLAY_LOG}")
if [[ ${#sm_probe_sources[@]} -gt 0 ]]; then
  sm_probe_round_ok="$(
    grep '\[css34_sm_probe\] summary ' "${sm_probe_sources[@]}" 2>/dev/null \
      | tail -n1 \
      | grep -Eo ' ok=[0-9]+' \
      | tail -n1 \
      | grep -Eo '[0-9]+' || true
  )"
  sm_probe_round_fail="$(
    grep '\[css34_sm_probe\] summary ' "${sm_probe_sources[@]}" 2>/dev/null \
      | tail -n1 \
      | grep -Eo ' fail=[0-9]+' \
      | tail -n1 \
      | grep -Eo '[0-9]+' || true
  )"
fi
sm_probe_round_ok="${sm_probe_round_ok:-0}"
sm_probe_round_fail="${sm_probe_round_fail:-0}"
if [[ "${sm_probe_round_ok}" -lt "${MIN_SM_PROBE_OK}" ]]; then
  echo "DEBUG: API probe summary not found (ok=${sm_probe_round_ok}); recent probe lines:" >&2
  if [[ ${#sm_probe_sources[@]} -gt 0 ]]; then
    grep '\[css34_sm_probe\]' "${sm_probe_sources[@]}" 2>/dev/null | tail -n 20 >&2 || true
  fi
fi
require_min "SM API probe round ok" "${sm_probe_round_ok}" "${MIN_SM_PROBE_OK}"
if [[ "${sm_probe_round_fail}" -gt "${MIN_SM_PROBE_FAIL}" ]]; then
  echo "DEBUG: API probe failures (fail=${sm_probe_round_fail}); probes with ok=0:" >&2
  if [[ ${#sm_probe_sources[@]} -gt 0 ]]; then
    grep '\[css34_sm_probe\].*ok=0' "${sm_probe_sources[@]}" 2>/dev/null | tail -n 20 >&2 || true
  fi
  echo "FAIL: SM API probe round failures (${sm_probe_round_fail} > ${MIN_SM_PROBE_FAIL})" >&2
  record_failed=1
else
  echo "OK: SM API probe round failures (${sm_probe_round_fail} <= ${MIN_SM_PROBE_FAIL})"
fi

# cstrike.ext detours (buy / price / TerminateRound) and weapon natives
# (GetPlayerWeaponSlot, CS_DropWeapon, GivePlayerItem) must actually run.
cs_probe_line=""
if [[ ${#sm_probe_sources[@]} -gt 0 ]]; then
  cs_probe_line="$(grep -h '\[css34_cs_probe\] round=' "${sm_probe_sources[@]}" 2>/dev/null | tail -n1 || true)"
fi
cs_probe_field() {
  local v
  v="$(printf '%s\n' "${cs_probe_line}" | grep -Eo " $1=[0-9]+" | grep -Eo '[0-9]+' | tail -n1 || true)"
  echo "${v:-0}"
}
if [[ -z "${cs_probe_line}" ]]; then
  echo "DEBUG: no [css34_cs_probe] round= line in SM logs" >&2
fi
require_min "cstrike TerminateRound detour hits" "$(cs_probe_field terminate)" "${MIN_CS_TERMINATE}"
require_min "cstrike HandleCommand_Buy detour hits" "$(cs_probe_field buy)" "${MIN_CS_BUY}"
require_min "cstrike GetWeaponPrice detour hits" "$(cs_probe_field price)" "${MIN_CS_PRICE}"
require_min "cstrike/sdktools weapon native rounds" "$(cs_probe_field natives)" "${MIN_CS_NATIVES}"

# css34_cstrike_values_probe: offset-based cstrike/sdktools values must match
# their independent sources (team score, attachment index, default prices).
values_probe_check() {
  local check="$1" field="$2" label="$3" line v
  line=""
  if [[ ${#sm_probe_sources[@]} -gt 0 ]]; then
    line="$(grep -h "\[css34_values_probe\] check=${check} " "${sm_probe_sources[@]}" 2>/dev/null | tail -n1 || true)"
  fi
  echo "DEBUG: ${line:-no [css34_values_probe] check=${check} line}"
  v="$(printf '%s\n' "${line}" | grep -Eo " ${field}=[0-9]+" | grep -Eo '[0-9]+' | tail -n1 || true)"
  if [[ "${v}" == "1" ]]; then
    echo "OK: ${label}"
  else
    echo "FAIL: ${label} (${check} ${field}=${v:-missing})" >&2
    record_failed=1
  fi
}
values_probe_check teamscore match "CS_GetTeamScore matches GetTeamScore"
values_probe_check attachment found "LookupEntityAttachment finds a player model attachment"
values_probe_check price match "CS_GetWeaponPrice returns v34 default prices"

# css34_dhooks_probe: when dhooks.ext is present, its virtual hook and dynamic
# detour must install and fire. Lines without DHooks log available=0.
dh_probe_line=""
if [[ ${#sm_probe_sources[@]} -gt 0 ]]; then
  # Counters restart when the probe reloads (DHOOKS_UNLOAD_TEST): take the
  # DHooks session line with the most virtual hook hits
  dh_probe_line="$(grep -h '\[css34_dhooks_probe\] round=' "${sm_probe_sources[@]}" 2>/dev/null | grep ' available=1 ' \
    | awk '{ n = 0; if (match($0, / vhook=[0-9]+/)) n = substr($0, RSTART + 7, RLENGTH - 7) + 0; if (best == "" || n >= max) { max = n; best = $0 } } END { if (best != "") print best }' || true)"
  if [[ -z "${dh_probe_line}" ]]; then
    dh_probe_line="$(grep -h '\[css34_dhooks_probe\] round=' "${sm_probe_sources[@]}" 2>/dev/null | tail -n1 || true)"
  fi
fi
dh_probe_field() {
  local v
  v="$(printf '%s\n' "${dh_probe_line}" | grep -Eo " $1=[0-9]+" | grep -Eo '[0-9]+' | tail -n1 || true)"
  echo "${v:-0}"
}
# BOTPLAY_EXPECT_DHOOKS=1/0: the line's core must (not) offer DHooks. Unset keeps
# the old behaviour (probe whatever is available).
case "${BOTPLAY_EXPECT_DHOOKS:-}" in
  ""|0|1) ;;
  *) echo "FAIL: BOTPLAY_EXPECT_DHOOKS must be 0 or 1, got ${BOTPLAY_EXPECT_DHOOKS}" >&2; record_failed=1 ;;
esac
if [[ -n "${dh_probe_line}" && -n "${BOTPLAY_EXPECT_DHOOKS:-}" \
      && "$(dh_probe_field available)" != "${BOTPLAY_EXPECT_DHOOKS}" ]]; then
  echo "FAIL: css34_dhooks_probe available=$(dh_probe_field available), expected ${BOTPLAY_EXPECT_DHOOKS}" >&2
  record_failed=1
fi
if [[ -z "${dh_probe_line}" ]]; then
  echo "FAIL: no [css34_dhooks_probe] round= line in SM logs" >&2
  record_failed=1
elif [[ "$(dh_probe_field available)" == "1" ]]; then
  require_min "DHooks probe setup" "$(dh_probe_field setup)" 1
  require_min "DHooks virtual hook hits (OnTakeDamage)" "$(dh_probe_field vhook)" 1
  require_min "DHooks detour hits (RoundRespawn)" "$(dh_probe_field detour)" 1
  require_min "DHooks Vector return hits (EyePosition)" "$(dh_probe_field eye)" 1
  require_min "DHooks float param + recall hits (PlayStepSound)" "$(dh_probe_field step)" 1
  require_min "DHooks float return hits (CWeaponCSBase::GetMaxSpeed)" "$(dh_probe_field speed)" 1
  for bad in eye_bad step_bad speed_bad; do
    if [[ "$(dh_probe_field "${bad}")" -eq 0 ]]; then
      echo "OK: DHooks probe ${bad} (0)"
    else
      echo "FAIL: DHooks probe ${bad} ($(dh_probe_field "${bad}") > 0)" >&2
      record_failed=1
    fi
  done
  # Every DHooks session (also after a reload) must set up and stay clean
  dh_all="$(grep -h '\[css34_dhooks_probe\] round=' "${sm_probe_sources[@]}" 2>/dev/null | grep ' available=1 ' || true)"
  if grep -Eq ' setup=0 | (eye|step|speed)_bad=[1-9]' <<<"${dh_all}"; then
    echo "FAIL: a DHooks probe session failed to set up or saw bad values:" >&2
    grep -E ' setup=0 | (eye|step|speed)_bad=[1-9]' <<<"${dh_all}" | tail -n 3 >&2
    record_failed=1
  else
    echo "OK: every DHooks probe session set up with clean values"
  fi
else
  echo "SKIP: dhooks.ext not shipped on this line (css34_dhooks_probe available=0)"
fi

# css34_gamedata_probe: "library" "engine" and "server" symbols must resolve
# (SM 1.12+ finds engine_i486.so through CacheGameBinaryInfo, not the factory).
gd_probe_line=""
if [[ ${#sm_probe_sources[@]} -gt 0 ]]; then
  gd_probe_line="$(grep -h '\[css34_gamedata_probe\] engine_sv=' "${sm_probe_sources[@]}" 2>/dev/null | tail -n1 || true)"
  grep -h '\[css34_gamedata_probe\] \(maps\|path\): ' "${sm_probe_sources[@]}" 2>/dev/null | sort -u -t']' -k3 | head -n 12 || true
  # The core's own trace (a module without its own CreateInterface) and
  # gameconf errors (errors_*.log) for the probe's gamedata file.
  grep -h 'css34: .*CreateInterface\|css34_gamedata_probe\.games' "${sm_probe_sources[@]}" 2>/dev/null | sort -u | head -n 20 || true
fi
if [[ -z "${gd_probe_line}" ]]; then
  echo "FAIL: no [css34_gamedata_probe] engine_sv= line in SM logs" >&2
  record_failed=1
else
  for field in engine_sv engine_cmd engine_dlgen server_maxspeed; do
    if grep -Eq " ${field}=1([^0-9]|$)" <<<"${gd_probe_line}"; then
      echo "OK: gamedata probe ${field} resolved"
    else
      echo "FAIL: gamedata probe ${field} did not resolve: ${gd_probe_line}" >&2
      record_failed=1
    fi
  done
fi

# Sound Plugin_Changed (#2586), entity output cleanup (#2589), userid lookup (#2577).
if [[ ${#sm_probe_sources[@]} -eq 0 ]]; then
  echo "FAIL: upstream probe has no SM logs" >&2
  record_failed=1
elif ! "${ROOT}/testing/scripts/check-upstream-probe.sh" --sm-version "${SM_VERSION_EXPECT}" "${sm_probe_sources[@]}"; then
  record_failed=1
fi

# Plugins built by spcomp 1.7.3 / 1.11 (testing/plugins/legacy-smx/) must load
# and run, and no plugin may fail to load, miss a native or hit a forward
# argument error.
if [[ "${INSTALL_BOTPLAY_PLUGINS}" == "1" && "${INSTALL_LEGACY_SMX:-1}" == "1" && "${DISABLE_STOCK_PLUGINS:-0}" != "1" ]]; then
  if ! "${ROOT}/testing/scripts/check-legacy-plugins.sh" "${BOTPLAY_LOG}" ${sm_probe_sources[@]+"${sm_probe_sources[@]}"}; then
    record_failed=1
  fi
fi

if [[ "${record_failed}" -ne 0 ]]; then
  echo "Botplay test FAILED"
  exit 1
fi

echo "Botplay test PASSED"
exit 0
