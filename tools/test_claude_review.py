"""Offline tests for pr-cross-review/scripts/claude_review.py: claude is never run, git runs in a temporary repo."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'skills/pr-cross-review/scripts'))
import claude_review

REAL_RUN = subprocess.run
REVIEW = {'summary': 's', 'findings': [], 'not_checked': []}
CLAIMS = [{'id': 'A1', 'severity': 'high', 'location': 'a.txt:1', 'claim': 'breaks', 'failure_scenario': 'x'}]


def verdict(claim_id):
    return {'id': claim_id, 'verdict': 'REFUTED', 'evidence': 'a.txt:1', 'introduced_by_pr': 'yes', 'severity': 'low'}


def reply(output, code=0, **extra):
    body = {'is_error': False, 'subtype': 'success', 'structured_output': output, 'total_cost_usd': 0.1,
            'modelUsage': {'claude-x': {}}, **extra}
    return subprocess.CompletedProcess([], code, json.dumps(body).encode(), b'')


class ClaudeReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.temp.name).resolve()
        cls.repo = cls.dir / 'repo'
        cls.repo.mkdir()

        def git(*args):
            return REAL_RUN(['git', '-C', str(cls.repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com',
                             '-c', 'commit.gpgsign=false', *args], check=True, capture_output=True, text=True).stdout.strip()
        git('init', '-q')
        (cls.repo / 'a.txt').write_text('old\n', encoding='utf-8')
        git('add', '.')
        git('commit', '-qm', 'base')
        cls.base = git('rev-parse', 'HEAD')
        (cls.repo / 'a.txt').write_text('新的 line\n', encoding='utf-8')
        git('commit', '-qam', 'change')

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text, encoding='utf-8')
        return str(path)

    def run_script(self, *args, answer=None):
        """Run main(); return its exit code, stdout and the claude calls."""
        calls = []

        def fake_run(command, **kwargs):
            if command[0] == 'git':
                return REAL_RUN(command, **kwargs)
            calls.append((command, kwargs))
            result = answer(command) if callable(answer) else answer
            if isinstance(result, Exception):
                raise result
            return result
        with patch.object(sys, 'argv', ['claude_review.py', *args]), \
                patch.object(claude_review, 'find_claude', return_value='claude'), \
                patch.object(claude_review.subprocess, 'run', side_effect=fake_run), \
                patch.object(claude_review, 'configure_output'), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            try:
                code = claude_review.main()
            except SystemExit as error:
                code = error.code
        return code, out.getvalue() or err.getvalue(), calls

    def review(self, *extra, **kwargs):
        return self.run_script('review', '--cwd', str(self.repo), '--base', self.base, *extra, **kwargs)

    def refute(self, claims, *extra, **kwargs):
        path = self.write('claims.json', json.dumps(claims))
        return self.run_script('refute', '--cwd', str(self.repo), '--base', self.base, '--claims', path, *extra, **kwargs)

    def test_review_is_read_only_and_carries_brief_and_diff(self):
        output = self.dir / 'out.json'
        code, text, calls = self.review('--brief', self.write('brief.md', '重點 {focus}'), '--output', str(output), answer=reply(REVIEW))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text)['result'], REVIEW)
        self.assertEqual(json.loads(output.read_text(encoding='utf-8')), json.loads(text))
        command, kwargs = calls[0]
        self.assertEqual(command[command.index('--tools') + 1], 'Read,Grep,Glob')
        self.assertEqual(command[command.index('--permission-mode') + 1], 'dontAsk')
        for flag in ('--safe-mode', '--restricted', '--strict-mcp-config', '--no-session-persistence'):
            self.assertIn(flag, command)
        self.assertEqual(kwargs['cwd'], self.repo)
        prompt = kwargs['input'].decode('utf-8')
        self.assertIn('重點 {focus}', prompt)
        self.assertIn('+新的 line', prompt)
        self.assertNotIn('--add-dir', command)

    def test_large_diff_goes_to_a_readable_file(self):
        seen = {}

        def answer(command):
            folder = Path(command[command.index('--add-dir') + 1])
            seen['folder'], seen['diff'] = folder, (folder / 'pr.diff').read_text(encoding='utf-8')
            return reply(REVIEW)
        with patch.object(claude_review, 'INLINE_DIFF_CHARS', 10):
            code, _, calls = self.review(answer=answer)
        self.assertEqual(code, 0)
        self.assertIn('+新的 line', seen['diff'])
        self.assertNotIn('+新的 line', calls[0][1]['input'].decode('utf-8'))
        self.assertFalse(seen['folder'].exists())

    def test_failures_never_look_like_a_clean_review(self):
        cases = {
            'hangs': subprocess.TimeoutExpired('claude', 1),
            'error result': reply(REVIEW, is_error=True, result='limit reached'),
            'exit code': reply(REVIEW, code=1),
            'no structure': reply(None),
            'not JSON': subprocess.CompletedProcess([], 1, b'boom', b'trace'),
        }
        for name, answer in cases.items():
            with self.subTest(name):
                code, text, _ = self.review(answer=answer)
                report = json.loads(text)
                self.assertEqual(code, 1)
                self.assertIsNone(report['result'])
                self.assertTrue(report['error'])

    def test_refute_needs_one_verdict_per_claim(self):
        code, _, calls = self.refute(CLAIMS, answer=reply({'verdicts': [verdict('A1')]}))
        self.assertEqual(code, 0)
        self.assertIn('"id": "A1"', calls[0][1]['input'].decode('utf-8'))
        for ids in ([], ['A2'], ['A1', 'A1']):
            with self.subTest(ids):
                code, text, _ = self.refute(CLAIMS, answer=reply({'verdicts': [verdict(i) for i in ids]}))
                self.assertEqual(code, 1)
                self.assertIn('do not match', json.loads(text)['error'])

    def test_bad_input_stops_before_claude(self):
        for claims in ([], [{'claim': 'no id'}], CLAIMS * 2, [{**CLAIMS[0], 'source': 'codex'}]):
            with self.subTest(claims):
                code, _, calls = self.refute(claims)
                self.assertEqual((code, calls), (2, []))
        for base in ('HEAD', 'missing', '--output=x'):
            with self.subTest(base):
                code, _, calls = self.run_script('review', '--cwd', str(self.repo), f'--base={base}')
                self.assertEqual((code, calls), (2, []))

    def test_print_prompt_does_not_run_claude(self):
        code, text, calls = self.refute(CLAIMS, '--print-prompt')
        self.assertEqual((code, calls), (0, []))
        self.assertIn('Try to refute', text)
        self.assertIn('"introduced_by_pr"', text)

    def setup_report(self, logged_in, network):
        def fake_run(command, **kwargs):
            body = '1.2.3' if '--version' in command else json.dumps({'loggedIn': logged_in, 'email': 'me@example.com'})
            return subprocess.CompletedProcess(command, 0, body.encode(), b'')
        with patch.object(claude_review, 'find_claude', return_value='claude'), \
                patch.object(claude_review, 'network', return_value=network), \
                patch.object(claude_review.subprocess, 'run', side_effect=fake_run):
            return claude_review.setup()

    def test_setup(self):
        self.assertTrue(self.setup_report(True, True)['ready'])
        self.assertTrue(self.setup_report(True, None)['ready'])
        self.assertIn('auth login', self.setup_report(False, True)['error'])
        blocked = self.setup_report(True, False)
        self.assertFalse(blocked['ready'])
        self.assertIn('sandbox', blocked['error'])
        self.assertNotIn('me@example.com', json.dumps(blocked))

    def test_network_checks_the_proxy_when_one_is_set(self):
        cases = [({}, ('api.anthropic.com', 443)), ({'HTTPS_PROXY': 'http://127.0.0.1:9'}, ('127.0.0.1', 9)),
                 ({'ALL_PROXY': 'proxy.example:3128'}, ('proxy.example', 3128))]
        for env, target in cases:
            with self.subTest(env), patch.dict(claude_review.os.environ, env, clear=True), \
                    patch.object(claude_review.socket, 'create_connection', side_effect=OSError) as connect:
                self.assertFalse(claude_review.network())
                self.assertEqual(connect.call_args.args[0], target)
        with patch.dict(claude_review.os.environ, {'CLAUDE_CODE_USE_BEDROCK': '1'}, clear=True):
            self.assertIsNone(claude_review.network())

    def test_batch_wrapper_resolves_to_the_native_program(self):
        wrapper = self.dir / 'claude.cmd'
        with patch.object(claude_review.shutil, 'which', return_value=str(wrapper)):
            with self.assertRaisesRegex(ValueError, 'batch wrapper'):
                claude_review.find_claude()
            native = self.dir / 'node_modules/@anthropic-ai/claude-code/bin/claude.exe'
            native.parent.mkdir(parents=True)
            native.touch()
            self.assertEqual(Path(claude_review.find_claude()), native)


if __name__ == '__main__':
    unittest.main()
