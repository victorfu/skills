#!/usr/bin/env python3
"""Say which model, effort and sandbox a Codex run used, which Codex itself does not report.

  codex_settings.py RESULT.json     the JSON a Codex run printed, holding its "threadId"

Reads the last turn_context of that thread's session file under $CODEX_HOME/sessions
(~/.codex by default). That file is internal to Codex and its format is not documented,
so this is best effort: what the Codex client applied, not a confirmation by the server.

Prints one JSON object: {"thread", "model", "effort", "sandbox", "error"}, with null for
what could not be read. Exit 0 when the settings were found, 1 when not, 2 when the
input was rejected. Nothing else from the session file is printed. Uses only the Python
standard library; runs on Windows, macOS and Linux.
"""
import json
import os
from pathlib import Path
import re
import sys

# A thread id goes into a file name pattern, so it may hold nothing a pattern or a path gives meaning to.
THREAD_ID = re.compile(r'[0-9A-Za-z][0-9A-Za-z-]{7,63}')


def thread_of(path):
    try:
        result = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as error:
        raise ValueError(f'Cannot read {path}: {error}')
    thread = result.get('threadId') if isinstance(result, dict) else None
    if not isinstance(thread, str) or not THREAD_ID.fullmatch(thread):
        raise ValueError(f'{path} holds no usable "threadId"')
    return thread


def last_turn_context(rollout):
    context = None
    with open(rollout, encoding='utf-8', errors='replace') as lines:
        for line in lines:
            # Most lines are long and not wanted: only these are parsed.
            if '"turn_context"' not in line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get('type') == 'turn_context' and isinstance(event.get('payload'), dict):
                context = event['payload']
    return context


def settings(thread):
    report = {'thread': thread, 'model': None, 'effort': None, 'sandbox': None, 'error': None}
    home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    try:
        found = list((home / 'sessions').glob(f'*/*/*/rollout-*-{thread}.jsonl'))
        rollout = max(found, key=lambda file: file.stat().st_mtime, default=None)
        context = last_turn_context(rollout) if rollout else None
    except OSError as error:
        report['error'] = f'Cannot read the session file: {error}'
        return report
    if context is None:
        report['error'] = (f'No session file for this thread under {home / "sessions"}' if rollout is None
                           else 'The session file has no turn_context; Codex may have changed its format')
        return report
    sandbox = context.get('sandbox_policy')
    values = {'model': context.get('model'), 'effort': context.get('effort'),
              'sandbox': sandbox.get('type') if isinstance(sandbox, dict) else sandbox}
    report.update({key: value for key, value in values.items() if isinstance(value, str)})
    if report['model'] is None:
        report['error'] = 'The session file names no model; Codex may have changed its format'
    return report


def main():
    if len(sys.argv) != 2 or sys.argv[1].startswith('-'):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        report = settings(thread_of(sys.argv[1]))
    except ValueError as error:
        print(f'FAIL: {error}', file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['model'] else 1


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding='utf-8', errors='backslashreplace')
    sys.exit(main())
