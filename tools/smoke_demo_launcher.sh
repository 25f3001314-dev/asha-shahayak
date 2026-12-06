#!/usr/bin/env bash
# End-to-end smoke test of scripts/run_demo.sh in a scratch directory (real server, curl checks).
#   bash tools/smoke_demo_launcher.sh
set -u
cd "$(dirname "$0")/.."
ROOT=$PWD
D=$(mktemp -d)/demo_run
P=${SMOKE_PORT:-8765}
URL=http://127.0.0.1:$P
fail=0
check() { if eval "$2"; then echo "PASS $1"; else echo "FAIL $1"; fail=1; fi; }

start() {
  # a clean environment: nothing exported by hand, as in a brand-new terminal
  env -i PATH="$PATH" HOME=/tmp bash scripts/run_demo.sh --dir "$D" --port "$P" >"$D.log" 2>&1 &
  PID=$!
  for _ in $(seq 1 60); do curl -s -o /dev/null "$URL/dashboard/login" && return; sleep 1; done
}
stop() { kill "$PID" 2>/dev/null; wait "$PID" 2>/dev/null; }

start
PW=$(grep ASHA_DEMO_LOGIN_PASSWORD "$D/.env.demo" | cut -d= -f2)
PAGE=$(curl -s "$URL/dashboard/login")
check "sign-in page has the demo username prefilled" 'echo "$PAGE" | grep -q "value=\"demo-moic\""'
check "sign-in page has the password prefilled" 'echo "$PAGE" | grep -q "value=\"$PW\""'
check "no 'not set up' message" '! echo "$PAGE" | grep -q "not set up"'
CODE=$(curl -s -c "$D.jar" -o /dev/null -w "%{http_code}" -d "username=demo-moic&password=$PW" "$URL/dashboard/login")
check "sign in with the prefilled credentials gives 303" '[ "$CODE" = 303 ]'
DASH=$(curl -s -b "$D.jar" -w "\n%{http_code}" "$URL/dashboard")
check "dashboard returns 200 after sign-in" '[ "$(echo "$DASH" | tail -1)" = 200 ]'
check "dashboard says MOIC Portal and not Block Officer" 'echo "$DASH" | grep -q "MOIC Portal" && ! echo "$DASH" | grep -qi "block officer"'
check "wrong password is refused" '[ "$(curl -s -o /dev/null -w "%{http_code}" -d "username=demo-moic&password=wrong" "$URL/dashboard/login")" = 401 ]'
check "demo ANM account can sign in" '[ "$(curl -s -o /dev/null -w "%{http_code}" -d "username=demo-anm&password=$PW" "$URL/dashboard/login")" = 303 ]'
check "claim review page answers 404 for an unknown claim" '[ "$(curl -s -b "$D.jar" -o /dev/null -w "%{http_code}" "$URL/dashboard/claims/00000000-0000-0000-0000-000000000000")" = 404 ]'
check "claim photo needs a sign-in" '[ "$(curl -s -o /dev/null -w "%{http_code}" "$URL/dashboard/claims/00000000-0000-0000-0000-000000000000/photo")" = 401 ]'
check "the launcher says photo claims are on" 'grep -q "Photo claims : ON" "$D.log"'
check "demo secrets file is private" '[ "$(stat -c %a "$D/.env.demo")" = 600 ]'
check "startup logs the prefill warning" 'grep -q "DEMO LOGIN PREFILL IS ACTIVE" "$D.log"'
check "the launcher printed the login details" 'grep -q "Username     : demo-moic" "$D.log"'
stop

cp "$D/.env.demo" "$D.env.before"
start
check "restart reuses the same settings file" 'cmp -s "$D/.env.demo" "$D.env.before"'
CODE=$(curl -s -o /dev/null -w "%{http_code}" -d "username=demo-moic&password=$PW" "$URL/dashboard/login")
check "sign in still works after a restart" '[ "$CODE" = 303 ]'
stop

# the same server without the launcher: no settings at all
env -i PATH="$PATH" HOME=/tmp ASHA_DATABASE_PATH="$D.plain.sqlite3" "$ROOT/.venv/bin/python" -m uvicorn asha_shahayak.api:app --port "$P" >"$D.plain.log" 2>&1 &
PID=$!
for _ in $(seq 1 60); do curl -s -o /dev/null "$URL/dashboard/login" && break; sleep 1; done
PLAIN=$(curl -s "$URL/dashboard/login")
check "without settings the page names the fix" 'echo "$PLAIN" | grep -q "scripts/run_demo.sh"'
check "without settings nothing is prefilled" '! echo "$PLAIN" | grep -q "demo-moic"'
ERR=$(curl -s -d "username=a&password=b" "$URL/dashboard/login")
check "failed sign-in names the fix too" 'echo "$ERR" | grep -q "not configured. Run bash scripts/run_demo.sh"'
stop
exit $fail
