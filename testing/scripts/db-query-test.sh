#!/usr/bin/env bash
# Real queries through dbi.sqlite, dbi.pgsql and dbi.mysql, inside a smoke image
# with SourceMod installed and the servers of testing/scripts/mysql-tls-server.sh
# reachable as css34-pgsql (PostgreSQL 17) and css34-mariadb (MariaDB 11.8).
# The smoke test only loads the extensions; this runs css34_db_probe.sp in srcds:
#   - for each driver, a round trip on the main thread (SQL_Connect, DROP /
#     CREATE TABLE, INSERT of a value with a quote and UTF-8 through Escape,
#     SELECT it back, UPDATE, DROP; affected and row counts checked), and the
#     same as one Transaction after a threaded Database.Connect;
#   - pgsql with an md5 password, and with a SCRAM-SHA-256 one: libpq 10+ (sm13)
#     logs in, sm12's libpq 9.6 must refuse it with its own message;
#   - pgsql with a wrong password: the server's error reaches the plugin.
#
#   SERVER_DIR=... db-query-test.sh
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SERVER_DIR="${SERVER_DIR:?SERVER_DIR is required}"
sm="${SERVER_DIR}/cstrike/addons/sourcemod"
session="${DB_QUERY_LOG:-${SERVER_DIR}/db-query.log}"
pg_host="${DB_QUERY_PGSQL_HOST:-css34-pgsql}"
mdb_host="${DB_QUERY_MARIADB_HOST:-css34-mariadb}"
fail=0

die() { echo "FAIL: $*" >&2; exit 1; }

for ext in dbi.sqlite.ext.so dbi.pgsql.ext.so dbi.mysql.ext.so; do
  [[ -f "${sm}/extensions/${ext}" ]] || die "${sm}/extensions/${ext} missing: install the SourceMod package first"
done
# DB_QUERY_SCRAM=1/0; unset: from the package (sm13+ builds libpq 10+).
expect_scram="${DB_QUERY_SCRAM:-}"
if [[ -z "${expect_scram}" ]]; then
  sm_product="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["sm_product_version"])' \
    "${sm}/css34-package.json" 2>/dev/null || true)"
  case "${sm_product}" in
    1.1[3-9].*|1.[2-9][0-9].*) expect_scram=1 ;;
    1.*) expect_scram=0 ;;
    *) die "cannot read sm_product_version from ${sm}/css34-package.json; set DB_QUERY_SCRAM" ;;
  esac
fi

spcomp="${sm}/scripting/spcomp"
[[ -x "${spcomp}" ]] || chmod +x "${spcomp}" 2>/dev/null || true
[[ -x "${spcomp}" ]] || die "spcomp missing in ${sm}/scripting"
"${spcomp}" -i"${sm}/scripting/include" -o"${sm}/plugins/css34_db_probe.smx" \
  "${root}/testing/plugins/css34_db_probe/css34_db_probe.sp" >"${session}.spcomp" 2>&1 ||
  { cat "${session}.spcomp"; die "spcomp failed for css34_db_probe.sp"; }

databases="${sm}/configs/databases.cfg"
sqlite_file="${sm}/data/sqlite/css34_db_probe.sq3"
cp -p "${databases}" "${databases}.db-query"
cleanup() {
  [[ -n "${srcds_pid:-}" ]] && kill "${srcds_pid}" 2>/dev/null || true
  mv -f "${databases}.db-query" "${databases}"
  rm -f "${sm}/plugins/css34_db_probe.smx" "${sqlite_file}"
}
trap cleanup EXIT
rm -f "${sqlite_file}"

# name driver host port database user pass -> one databases.cfg entry
entries=""
entry() {
  entries+=$'\t"'"$1"$'"\n\t{\n\t\t"driver"\t\t"'"$2"$'"\n'
  if [[ -n "$3" ]]; then
    entries+=$'\t\t"host"\t\t"'"$3"$'"\n\t\t"port"\t\t"'"$4"$'"\n'
    entries+=$'\t\t"user"\t\t"'"$6"$'"\n\t\t"pass"\t\t"'"$7"$'"\n'
  fi
  entries+=$'\t\t"database"\t\t"'"$5"$'"\n\t}\n'
}
entry css34_db_sqlite sqlite "" "" css34_db_probe "" ""
entry css34_db_pg_md5 pgsql "${pg_host}" 5432 css34_md5 css34_md5 css34-pg-md5
entry css34_db_pg_scram pgsql "${pg_host}" 5432 css34_scram css34_scram css34-pg-scram
entry css34_db_pg_badpass pgsql "${pg_host}" 5432 css34_md5 css34_md5 not-the-password
entry css34_db_mysql mysql "${mdb_host}" 3306 css34_query css34_plain css34-plain-probe
# Before the closing brace of "Databases" (CRLF line ends, mawk 1.3.3: see
# mysql-tls-test.sh).
ENTRIES="${entries}" awk '
  { lines[NR] = $0 }
  END {
    last = 0
    for (i = NR; i > 0; i--) if (lines[i] ~ /^[ \t\r]*}[ \t\r]*$/) { last = i; break }
    if (!last) exit 1
    for (i = 1; i < last; i++) print lines[i]
    printf "%s", ENVIRON["ENTRIES"]
    for (i = last; i <= NR; i++) print lines[i]
  }' "${databases}.db-query" >"${databases}" || die "cannot add the probe entries to ${databases}"

ok() { echo "ok driver=$1 id=42 name=match"; }
if [[ "${expect_scram}" == 1 ]]; then
  scram="$(ok pgsql)"
else
  scram="FAIL connect css34_db_pg_scram: .*SCRAM authentication requires libpq version 10 or above"
fi
# label | server command | expected result (regex after "[css34_db_probe] <label> ")
cases=(
  "sqlite|css34_db_probe sqlite css34_db_sqlite|$(ok sqlite)"
  "sqlite_async|css34_db_probe_async sqlite_async css34_db_sqlite|$(ok sqlite)"
  "pg_md5|css34_db_probe pg_md5 css34_db_pg_md5|$(ok pgsql)"
  "pg_md5_async|css34_db_probe_async pg_md5_async css34_db_pg_md5|$(ok pgsql)"
  "pg_scram|css34_db_probe pg_scram css34_db_pg_scram|${scram}"
  "pg_badpass|css34_db_probe pg_badpass css34_db_pg_badpass|FAIL connect css34_db_pg_badpass: .*password authentication failed for user \"css34_md5\""
  "mysql|css34_db_probe mysql css34_db_mysql|$(ok mysql)"
  "mysql_async|css34_db_probe_async mysql_async css34_db_mysql|$(ok mysql)"
)
commands=()
for c in "${cases[@]}"; do
  IFS='|' read -r _ command _ <<<"${c}"
  commands+=("${command}")
done

rcon_pw="css34dbquery"
rcon() { python3 "${root}/testing/scripts/rcon.py" 127.0.0.1 "${rcon_pw}" "$@"; }
(
  cd "${SERVER_DIR}"
  export LD_LIBRARY_PATH=".:bin:${LD_LIBRARY_PATH:-}"
  exec "${SRCDS_BINARY:-./srcds_i686}" -game cstrike -console -nohltv -nomaster -localcser -tickrate 66 \
    -ip 127.0.0.1 -port 27015 +ip 127.0.0.1 +sv_lan 1 +maxplayers 4 +rcon_password "${rcon_pw}" +map de_dust2
) </dev/null >"${session}.console" 2>&1 &
srcds_pid=$!
deadline=$((SECONDS + ${DB_QUERY_TIMEOUT:-120}))
until rcon "echo css34-db-up" 2>/dev/null | grep -q css34-db-up; do
  kill -0 "${srcds_pid}" 2>/dev/null || { tail -n 30 "${session}.console"; die "srcds exited during boot"; }
  (( SECONDS < deadline )) || { tail -n 30 "${session}.console"; die "srcds did not answer RCON"; }
  sleep 3
done
{
  # The threaded connects and transactions answer on later frames.
  rcon "sm plugins list" "${commands[@]}" "sleep 5" "sm exts list"
  rcon "quit" || true
} >"${session}" 2>&1
sleep 3
cat "${session}.console" >>"${session}"
passed=0
for c in "${cases[@]}"; do
  IFS='|' read -r label _ expect <<<"${c}"
  result="$(grep -h "\[css34_db_probe\] ${label} " "${sm}"/logs/L*.log 2>/dev/null | tail -n1 || true)"
  result="${result#*\[css34_db_probe\] ${label} }"
  result="${result%$'\r'}"
  if [[ -n "${result}" && "${result}" =~ ^${expect} ]]; then
    echo "OK   ${label}: ${result}"
    passed=$((passed + 1))
  else
    echo "FAIL ${label}: ${result:-"(no result line in ${sm}/logs)"}" >&2
    echo "     expected: ${expect}" >&2
    fail=1
  fi
done
echo "==> ${passed}/${#cases[@]} database cases as expected"
if [[ "${fail}" -ne 0 ]]; then
  grep -E 'css34_db_probe|SQL|dbi\.' "${session}" | tail -n 40 >&2 || true
fi

[[ "${fail}" -eq 0 ]] && echo "Database query probe PASSED"
exit "${fail}"
