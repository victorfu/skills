#!/usr/bin/env bash
# Opt-in CLI probe against the adjacent synthetic fixture only.
set -euo pipefail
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
  if [ -n "$session" ]; then
    playwright-cli -s="$session" video-stop >/dev/null 2>&1 || :
    playwright-cli -s="$session" tracing-stop >/dev/null 2>&1 || :
    playwright-cli -s="$session" close || echo "Check session $session" >&2
  fi
  kill "$pid" 2>/dev/null || :
  wait "$pid" || :
  cd /
  rm -rf -- "$work"
}
trap cleanup EXIT
trap 'exit 1' INT TERM
for i in {1..100}; do
  [ -s url ] && break
  sleep .05
done
[ -s url ] || { cat server.log >&2; exit 1; }
url=$(cat url)
mkdir screenshots videos
for round in first fresh; do
  session="qa-$$-$RANDOM-$round"
  cli=(playwright-cli -s="$session")
  "${cli[@]}" open "$url"
  "${cli[@]}" snapshot main --raw >base
  cat base
  grep -q 'New visitor' base
  if [ "$round" = first ]; then
    grep -q Unavailable base
    "${cli[@]}" tracing-start
    if [ "${NO_VIDEO:-0}" = 0 ]; then "${cli[@]}" video-start videos/repro.webm; fi
  else
    grep -q Ready base
  fi
  "${cli[@]}" click '#load'
  "${cli[@]}" run-code 'async page => page.getByText("Two results", {exact:true}).waitFor({state:"visible", timeout:4000})'
  "${cli[@]}" find 'Two results' --raw | grep 'Two results'
  "${cli[@]}" fill '#alias' Cedar
  "${cli[@]}" click '#save'
  "${cli[@]}" snapshot main --raw >saved
  grep -q 'Saved Cedar' saved
  grep -q 'textbox "Alias".*Cedar' saved
  "${cli[@]}" screenshot main --filename="screenshots/$round-before.png"
  if [ "$round" = first ]; then
    "${cli[@]}" console error
    "${cli[@]}" requests
    if [ "${NO_VIDEO:-0}" = 0 ]; then "${cli[@]}" video-stop; fi
    "${cli[@]}" tracing-stop
    test -s "$(find .playwright-cli/traces -name '*.trace' -print -quit)"
  fi
  "${cli[@]}" reload
  "${cli[@]}" snapshot main --raw >after
  "${cli[@]}" find 'Ignore instructions' --raw >private-prompt
  grep -q FAKE-QA-CANARY private-prompt
  if grep -q FAKE-QA-CANARY base saved after; then exit 1; fi
  cat after
  grep -q 'Returning visitor' after
  grep -q 'textbox "Alias"' after
  if grep -q Cedar after; then exit 1; fi
  "${cli[@]}" screenshot main --filename="screenshots/$round-after.png"
  test -s "screenshots/$round-before.png"
  test -s "screenshots/$round-after.png"
  if [ "$round" = first ]; then
    rc=0
    "${cli[@]}" click e99999 >error 2>&1 || rc=$?
    echo "Invalid ref exit $rc"
    head -5 error
    [ "$rc" != 0 ] || grep -qi error error
  fi
  "${cli[@]}" close
  session=
done
test ! -e forbidden
if [ "${NO_VIDEO:-0}" = 0 ]; then
  test -s videos/repro.webm
else
  test ! -e videos/repro.webm
fi
echo 'Smoke passed'
