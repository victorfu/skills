"""Offline tests for pr-cross-review/scripts/codex_settings.py: Codex is never run, its session files are made here."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'skills/pr-cross-review/scripts'))
import codex_settings

THREAD = '01a29870-0d9d-7531-a722-808afd2979a1'


def context(model='gpt-x', effort='high', sandbox='read-only'):
    return {'type': 'turn_context', 'payload': {'model': model, 'effort': effort, 'sandbox_policy': {'type': sandbox}}}


class CodexSettingsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        environ = patch.dict(os.environ, {'CODEX_HOME': str(self.dir / 'codex')})
        environ.start()
        self.addCleanup(environ.stop)

    def rollout(self, events, thread=THREAD, day='2026/12/21'):
        folder = self.dir / 'codex/sessions' / day
        folder.mkdir(parents=True, exist_ok=True)
        lines = [event if isinstance(event, str) else json.dumps(event) for event in events]
        (folder / f'rollout-2026-12-21T19-50-10-{thread}.jsonl').write_text('\n'.join(lines) + '\n', encoding='utf-8')

    def run_script(self, result=None, args=None):
        if args is None:
            path = self.dir / 'result.json'
            path.write_text(json.dumps({'threadId': THREAD, 'rawOutput': 'x'} if result is None else result), encoding='utf-8')
            args = [str(path)]
        with patch.object(sys, 'argv', ['codex_settings.py', *args]), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = codex_settings.main()
        return code, json.loads(out.getvalue()) if out.getvalue() else err.getvalue()

    def test_reports_the_last_settings_of_the_thread_and_nothing_else(self):
        self.rollout([{'type': 'session_meta', 'payload': {'base_instructions': 'private "turn_context" text'}},
                      context('gpt-old', 'low', 'workspace-write'), 'not json "turn_context"',
                      {'type': 'response_item', 'payload': {'text': 'private'}}, context()])
        self.rollout([context('other')], thread='99999999-0d9d-7531-a722-808afd2979a1')
        code, report = self.run_script()
        self.assertEqual(code, 0)
        self.assertEqual(report, {'thread': THREAD, 'model': 'gpt-x', 'effort': 'high', 'sandbox': 'read-only', 'error': None})

    def test_missing_or_changed_session_files_are_not_guessed_at(self):
        code, report = self.run_script()
        self.assertEqual((code, report['model']), (1, None))
        self.assertIn('No session file', report['error'])
        for events, message in (([{'type': 'session_meta', 'payload': {}}], 'no turn_context'),
                                ([{'type': 'turn_context', 'payload': {'model': {'name': 'x'}, 'effort': 'high'}}], 'names no model')):
            with self.subTest(message):
                self.rollout(events)
                code, report = self.run_script()
                self.assertEqual((code, report['model']), (1, None))
                self.assertIn(message, report['error'])

    def test_a_thread_id_cannot_widen_the_search(self):
        self.rollout([context()])
        for thread in ('*', '../../x', '01a29870*', '', None, 7, 'short'):
            with self.subTest(thread):
                code, text = self.run_script({'threadId': thread})
                self.assertEqual(code, 2)
                self.assertIn('no usable "threadId"', text)
        for args in ([], ['--help'], [str(self.dir / 'missing.json')]):
            with self.subTest(args):
                self.assertEqual(self.run_script(args=args)[0], 2)


if __name__ == '__main__':
    unittest.main()
