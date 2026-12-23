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
  # Launches happen in a new directory of this script, so only the global file can apply.
  if [ -e "$HOME/.playwright/cli.config.json" ]; then
    echo 'BLOCKED: ~/.playwright/cli.config.json applies to every session. Move it aside for this run.' >&2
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
browser=
# close exits 0 and prints a line even when it reached no browser. The process ID that open
# prints is the CLI's daemon, and the browser is its child. A close is only trusted when the
# CLI says it closed this session and the daemon and the browser noted before it are all gone.
shut() {
  local out one alive
  out=$(playwright-cli -s="$1" close 2>&1) || { echo "$out" >&2; return 1; }
  echo "$out"
  case "$out" in *"' closed"*) ;; *) return 1 ;; esac
  [ -n "$2" ] || return 1
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    alive=
    for one in $2; do
      if kill -0 "$one" 2>/dev/null; then alive=$one; fi
    done
    [ -n "$alive" ] || return 0
    sleep 0.5
  done
  echo "Process $alive is still running" >&2
  return 1
}
cleanup() {
  status=$?
  trap - ERR
  if [ -n "$session" ]; then
    playwright-cli -s="$session" video-stop >/dev/null 2>&1 || :
    playwright-cli -s="$session" tracing-stop >/dev/null 2>&1 || :
    shut "$session" "$browser" >/dev/null || echo "Check session $session, pid ${browser:-unknown}: it may still be running" >&2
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
# An empty .playwright makes this directory its own workspace, so session names cannot collide
# with another project's. Never call list: it probes every registered browser on the machine
# and drops any it cannot reach.
mkdir .playwright
if shut "qa-$$-never" "" >never; then fail 'a close that reached no browser was taken as closed'; fi
grep -q 'is not open' never || fail 'closing an unknown session did not say it is not open'
for round in first fresh; do
  session="qa-$$-$RANDOM-$round"
  cli=(playwright-cli -s="$session")
  isolated
  "${cli[@]}" open "$url" | tee opened
  browser=$(sed -n 's/.*opened with pid \([0-9][0-9]*\).*/\1/p' opened | head -n 1)
  [ -n "$browser" ] || fail 'open did not report a process id'
  children=$(pgrep -P "$browser" | tr '\n' ' ') || :
  [ -n "$children" ] || fail 'the daemon has no browser process to watch'
  browser="$browser $children"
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
  shut "$session" "$browser" || fail "session $session (processes $browser) may still be running"
  session=
  browser=
done
test ! -e forbidden || fail 'the fixture saw a Delete request'
if [ "${NO_VIDEO:-0}" = 0 ]; then
  test -s videos/repro.webm || fail 'no video file'
else
  test ! -e videos/repro.webm || fail 'a video exists although NO_VIDEO is set'
fi
echo 'Smoke passed'
