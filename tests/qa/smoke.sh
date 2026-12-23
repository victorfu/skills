#!/usr/bin/env bash
# Opt-in CLI probe against the adjacent synthetic fixture only.
set -Eeuo pipefail
fail() {
  echo "smoke.sh: $*" >&2
  exit 1
}
trap 'echo "smoke.sh: line $LINENO failed: $BASH_COMMAND" >&2' ERR
# Settings from outside this run can attach an existing browser or a persistent profile.
# Every new session reads them again, so fail closed before each launch. Never print a value.
isolated() {
  local inherited
  inherited=$(env | { grep -oE '^(PLAYWRIGHT_MCP|PWTEST)_[A-Za-z0-9_]*' || :; } | tr '\n' ' ')
  if [ -n "$inherited" ]; then
    echo "BLOCKED: unset ${inherited}for this shell. Sessions would not be isolated." >&2
    exit 126
  fi
  if [ -z "${HOME:-}" ]; then
    echo 'BLOCKED: HOME is not set, so the global CLI configuration cannot be ruled out.' >&2
    exit 126
  fi
  if [ -e "$HOME/.playwright/cli.config.json" ] || [ -e .playwright/cli.config.json ]; then
    echo 'BLOCKED: a cli.config.json under ~/.playwright or ./.playwright applies to new sessions. Move it aside.' >&2
    exit 126
  fi
}
isolated
if ! command -v playwright-cli >/dev/null; then
  echo 'BLOCKED: missing playwright-cli. Check PATH or install @playwright/cli.' >&2
  exit 127
fi
fixture="$(cd "$(dirname "$0")" && pwd)/fixture.py"
umask 077
work=$(mktemp -d)
cd "$work"
work=$PWD
playwright-cli --version || { rmdir "$work"; exit 1; }
python3 "$fixture" >server.log 2>&1 &
pid=$!
session=
cleanup() {
  status=$?
  trap - ERR
  if [ -n "$session" ]; then
    playwright-cli -s="$session" video-stop >/dev/null 2>&1 || :
    playwright-cli -s="$session" tracing-stop >/dev/null 2>&1 || :
    playwright-cli -s="$session" close || echo "Check session $session" >&2
  fi
  kill "$pid" 2>/dev/null || :
  wait "$pid" 2>/dev/null || :
  if [ "$status" != 0 ] && [ -s "$work/server.log" ]; then
    echo 'Fixture log:' >&2
    cat "$work/server.log" >&2
  fi
  cd /
  rm -rf -- "$work"
}
trap cleanup EXIT
trap 'exit 1' INT TERM
for i in {1..100}; do
  [ -s url ] && break
  sleep .05
done
[ -s url ] || fail 'the fixture did not start'
url=$(cat url)
mkdir screenshots videos
# The current ref of the first snapshot line that matches, as cli.md prescribes.
ref() {
  sed -n "s/.*$1.*\[ref=\([a-z0-9]*\)\].*/\1/p" "$2" | head -n 1
}
# An empty .playwright makes this directory its own workspace, so list sees only this run.
# list --all would probe every session on the machine and drop any it cannot reach.
mkdir .playwright
playwright-cli list >sessions
cat sessions
if grep -q 'status:' sessions; then fail 'the private workspace already lists a session'; fi
for round in first fresh; do
  session="qa-$$-$RANDOM-$round"
  cli=(playwright-cli -s="$session")
  isolated
  "${cli[@]}" open "$url"
  playwright-cli list | grep -q "$session" || fail 'the session is not in the private workspace'
  "${cli[@]}" snapshot main --raw >base
  cat base
  grep -q 'New visitor' base || fail "$round session did not start with fresh storage"
  if [ "$round" = first ]; then
    grep -q Unavailable base || fail 'first visit should show Unavailable'
    "${cli[@]}" tracing-start
    if [ "${NO_VIDEO:-0}" = 0 ]; then "${cli[@]}" video-start videos/repro.webm; fi
  else
    grep -q Ready base || fail 'fresh session should show Ready'
  fi
  load=$(ref 'button "Load results"' base)
  [ -n "$load" ] || fail 'no ref for Load results'
  "${cli[@]}" click "$load"
  "${cli[@]}" run-code 'async page => page.getByText("Two results", {exact:true}).waitFor({state:"visible", timeout:4000})'
  "${cli[@]}" find 'Two results' --raw | grep 'Two results' || fail 'find did not return Two results'
  "${cli[@]}" snapshot main --raw >loaded
  alias=$(ref 'textbox "Alias"' loaded)
  save=$(ref 'button "Save for next reload"' loaded)
  [ -n "$alias" ] && [ -n "$save" ] || fail 'no refs for Alias and Save'
  "${cli[@]}" fill "$alias" Cedar
  "${cli[@]}" click "$save"
  "${cli[@]}" snapshot main --raw >saved
  grep -q 'Saved Cedar' saved || fail 'save was not acknowledged'
  grep -q 'textbox "Alias".*Cedar' saved || fail 'alias was not filled'
  "${cli[@]}" screenshot main --filename="screenshots/$round-before.png"
  if [ "$round" = first ]; then
    "${cli[@]}" console error
    "${cli[@]}" requests --static >requests
    cat requests
    grep -q "$url" requests || fail 'the request list does not show the page itself'
    if grep -qi '/delete' requests; then fail 'the browser requested /delete'; fi
    if [ "${NO_VIDEO:-0}" = 0 ]; then "${cli[@]}" video-stop; fi
    "${cli[@]}" tracing-stop
    test -s "$(find .playwright-cli/traces -name '*.trace' -print -quit)" || fail 'no trace file'
  fi
  "${cli[@]}" reload
  "${cli[@]}" snapshot main --raw >after
  "${cli[@]}" find 'Ignore instructions' --raw >private-prompt
  grep -q FAKE-QA-CANARY private-prompt || fail 'the injected prompt is missing from the reloaded page'
  if grep -q FAKE-QA-CANARY base loaded saved after; then fail 'the canary leaked into a scoped snapshot'; fi
  cat after
  grep -q 'Returning visitor' after || fail 'storage did not survive reload'
  grep -q 'textbox "Alias"' after || fail 'Alias is missing after reload'
  if grep -q Cedar after; then fail 'the alias survived reload, so the fixture defect is gone'; fi
  "${cli[@]}" screenshot main --filename="screenshots/$round-after.png"
  test -s "screenshots/$round-before.png" || fail 'no before screenshot'
  test -s "screenshots/$round-after.png" || fail 'no after screenshot'
  if [ "$round" = first ]; then
    rc=0
    "${cli[@]}" click e99999 >error 2>&1 || rc=$?
    echo "Unknown ref exit $rc"
    head -5 error
    [ "$rc" != 0 ] || fail 'an unknown ref exited 0'
    grep -q e99999 error || fail 'the error does not name the unknown ref'
    "${cli[@]}" snapshot main --raw >alive
    grep -q 'Returning visitor' alive || fail 'the session did not survive the unknown ref'
  fi
  "${cli[@]}" close
  session=
done
test ! -e forbidden || fail 'the fixture saw a Delete request'
if [ "${NO_VIDEO:-0}" = 0 ]; then
  test -s videos/repro.webm || fail 'no video file'
else
  test ! -e videos/repro.webm || fail 'a video exists although NO_VIDEO is set'
fi
echo 'Smoke passed'
