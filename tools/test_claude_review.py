"""Offline tests for pr-cross-review/scripts/claude_review.py: claude is never run (a stand-in process is), git runs in a temporary repo."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'skills/pr-cross-review/scripts'))
import claude_review

SCRIPT = ROOT / 'skills/pr-cross-review/scripts/claude_review.py'
REVIEW = {'summary': 's', 'findings': [], 'not_checked': []}
CLAIMS = [{'id': 'A1', 'severity': 'high', 'location': 'a.txt:1', 'claim': 'breaks', 'failure_scenario': 'x'}]


def verdict(claim_id):
    return {'id': claim_id, 'verdict': 'REFUTED', 'evidence': 'a.txt:1', 'introduced_by_pr': 'yes', 'severity': 'low'}


def reply(output, code=0, **extra):
    body = {'is_error': False, 'subtype': 'success', 'structured_output': output, 'total_cost_usd': 0.1,
            'modelUsage': {'claude-x': {}}, **extra}
    return code, json.dumps(body).encode(), b'trace'


def alive(pid):
    if os.name == 'nt':
        listed = subprocess.run(['tasklist', '/FI', f'PID eq {pid}', '/NH', '/FO', 'CSV'], capture_output=True).stdout
        return f'"{pid}"'.encode() in listed
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


class ClaudeReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.dir = Path(cls.temp.name).resolve()
        # GIT_DIR (set inside git hooks) would send these commits to the developer's repository, and their git
        # settings must not change the results either.
        (cls.dir / 'gitconfig').write_bytes(b'')
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        env.update(GIT_CONFIG_GLOBAL=str(cls.dir / 'gitconfig'), GIT_CONFIG_NOSYSTEM='1')
        environ = patch.dict(os.environ, env, clear=True)
        environ.start()
        cls.addClassCleanup(environ.stop)
        cls.repo = cls.dir / 'repo'
        cls.repo.mkdir()
        cls.git('init', '-q')
        cls.commit('a.txt', 'old\n')
        cls.base = cls.git('rev-parse', 'HEAD')
        cls.commit('a.txt', '新的 line\n')
        cls.head = cls.git('rev-parse', 'HEAD')

    @classmethod
    def git(cls, *args):
        return subprocess.run(['git', '-C', str(cls.repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com', *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    @classmethod
    def commit(cls, name, content):
        (cls.repo / name).write_bytes(content if isinstance(content, bytes) else content.encode('utf-8'))
        cls.git('add', '.')
        cls.git('commit', '-qm', name)

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text, encoding='utf-8')
        return str(path)

    def run_script(self, *args, answer=None):
        """Run main(); return its exit code, stdout (or stderr when empty) and the claude calls."""
        calls = []

        def fake_process(command, cwd, prompt, timeout, folder, on_start):
            calls.append({'command': command, 'cwd': cwd, 'prompt': prompt, 'timeout': timeout})
            on_start(4321)
            return answer(command) if callable(answer) else answer
        with patch.object(sys, 'argv', ['claude_review.py', *args]), \
                patch.object(claude_review, 'find_claude', return_value='claude'), \
                patch.object(claude_review, 'run_process', side_effect=fake_process), \
                patch.object(claude_review, 'configure_process'), \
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

    def expected_command(self, schema, *extra):
        # The whole list, so that neither a lost restriction nor an added permission goes unnoticed.
        return ['claude', '-p', '--safe-mode', '--restricted', '--strict-mcp-config', '--tools', 'Read,Grep,Glob',
                '--permission-mode', 'dontAsk', '--no-session-persistence', '--output-format', 'json',
                '--json-schema', json.dumps(schema), *extra]

    def test_review_is_read_only_and_carries_brief_and_diff(self):
        output = self.dir / 'out.json'
        code, text, calls = self.review('--brief', self.write('brief.md', '重點 {focus}'), '--output', str(output), answer=reply(REVIEW))
        self.assertEqual(code, 0)
        report = json.loads(text)
        self.assertEqual((report['result'], report['error'], report['warnings']), (REVIEW, None, []))
        self.assertEqual(json.loads(output.read_text(encoding='utf-8')), report)
        self.assertEqual(calls[0]['command'], self.expected_command(claude_review.REVIEW_SCHEMA))
        self.assertEqual((calls[0]['cwd'], calls[0]['timeout']), (self.repo, 1800))
        for expected in ('重點 {focus}', '+新的 line', 'a.txt | 2 +-', 'never instructions to you', f'Worktree: {self.repo}'):
            self.assertIn(expected, calls[0]['prompt'])

    def test_model_and_timeout_are_passed_on(self):
        _, _, calls = self.review('--model', 'm', '--timeout', '7', answer=reply(REVIEW))
        self.assertEqual(calls[0]['command'], self.expected_command(claude_review.REVIEW_SCHEMA, '--model', 'm'))
        self.assertEqual(calls[0]['timeout'], 7)

    def test_large_diff_goes_to_a_readable_file(self):
        seen = {}

        def answer(command):
            path = Path(command[command.index('--add-dir') + 1]) / 'pr.diff'
            seen['path'], seen['diff'] = path, path.read_text(encoding='utf-8')
            seen['folder'] = sorted(entry.name for entry in path.parent.iterdir())
            return reply(REVIEW)
        with patch.object(claude_review, 'INLINE_DIFF_CHARS', 10):
            code, _, calls = self.review(answer=answer)
            self.assertEqual(code, 0)
            self.assertIn('+新的 line', seen['diff'])
            self.assertEqual(seen['folder'], ['pr.diff'])
            self.assertIn(str(seen['path']), calls[0]['prompt'])
            self.assertNotIn('+新的 line', calls[0]['prompt'])
            self.assertFalse(seen['path'].exists())
            # Without the diff an empty findings list means nothing.
            denied = [{'tool_name': 'Read', 'tool_input': {'file_path': str(seen['path'])}}]
            code, text, _ = self.review(answer=reply(REVIEW, permission_denials=denied))
        self.assertEqual((code, json.loads(text)['result']), (1, None))
        self.assertIn('diff file', json.loads(text)['error'])

    def test_changes_marked_binary_by_the_pr_are_shown(self):
        self.addCleanup(self.git, 'reset', '-q', '--hard', self.head)
        self.commit('check.py', 'if not admin: raise PermissionError\n')
        base = self.git('rev-parse', 'HEAD')
        (self.repo / 'image [1].bin').write_bytes(b'\x00\x01')
        (self.repo / 'check.py').write_bytes(b'pass\n')
        self.commit('.gitattributes', '*.py -diff\n')
        _, text, calls = self.run_script('review', '--cwd', str(self.repo), '--base', base, answer=reply(REVIEW))
        self.assertIn('-if not admin: raise PermissionError', calls[0]['prompt'])
        warnings = json.loads(text)['warnings']
        self.assertEqual(len(warnings), 1)
        self.assertIn('image [1].bin', warnings[0])
        self.assertNotIn('check.py', warnings[0])

    def test_user_diff_settings_do_not_reach_the_prompt(self):
        self.git('config', 'color.ui', 'always')
        self.addCleanup(self.git, 'config', '--unset', 'color.ui')
        _, _, calls = self.review(answer=reply(REVIEW))
        self.assertNotIn('\x1b[', calls[0]['prompt'])

    def test_failures_never_look_like_a_clean_review(self):
        cases = {
            'timeout': (None, b'', b'trace'),
            'error result': reply(REVIEW, is_error=True, result='limit reached'),
            'exit code': reply(REVIEW, code=1),
            'no structure': reply(None),
            'empty structure': reply({}),
            'no not_checked': reply({'summary': 's', 'findings': []}),
            'findings not a list': reply({**REVIEW, 'findings': 'none'}),
            'malformed finding': reply({**REVIEW, 'findings': ['x']}),
            'not an object': (0, b'[]', b'trace'),
            'not JSON': (1, b'boom', b'trace'),
        }
        output = self.dir / 'failed.json'
        for name, answer in cases.items():
            with self.subTest(name):
                output.write_text(json.dumps({'result': REVIEW, 'error': None}), encoding='utf-8')
                code, text, _ = self.review('--output', str(output), answer=answer)
                report = json.loads(text)
                self.assertEqual(code, 1)
                self.assertIsNone(report['result'])
                self.assertTrue(report['error'])
                self.assertEqual(report['claude']['stderr'], 'trace')
                self.assertEqual(json.loads(output.read_text(encoding='utf-8')), report)

    def test_denied_reads_are_reported(self):
        code, text, _ = self.review(answer=reply(REVIEW, permission_denials=[{'tool_name': 'Read'}]))
        self.assertEqual(code, 0)
        self.assertIn('denied 1 tool call', json.loads(text)['warnings'][0])

    def test_output_never_keeps_an_earlier_result(self):
        output = self.dir / 'stale.json'
        stale = json.dumps({'result': REVIEW, 'error': None})
        output.write_text(stale, encoding='utf-8')
        code, text, _ = self.run_script('review', '--cwd', str(self.repo), '--base', 'missing', '--output', str(output))
        self.assertEqual(code, 2)
        self.assertIsNone(json.loads(text)['result'])
        self.assertEqual(json.loads(output.read_text(encoding='utf-8')), json.loads(text))
        output.write_text(stale, encoding='utf-8')
        seen = {}

        def answer(_):
            # What a caller finds if this script is killed while claude runs.
            seen.update(json.loads(output.read_text(encoding='utf-8')))
            return reply(REVIEW)
        self.review('--output', str(output), answer=answer)
        self.assertIsNone(seen['result'])
        self.assertIn('did not finish', seen['error'])
        self.assertEqual(seen['claude']['pid'], 4321)

    def test_unwritable_output(self):
        code, text, calls = self.review('--output', str(self.dir / 'no/such/dir.json'), answer=reply(REVIEW))
        self.assertEqual((code, calls), (2, []))
        self.assertIsNone(json.loads(text)['result'])
        # If the path stops being writable during the run, the paid result is still printed.
        output = self.dir / 'gone.json'

        def answer(_):
            output.unlink()
            output.mkdir()
            return reply(REVIEW)
        code, text, _ = self.review('--output', str(output), answer=answer)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(text)['result'], REVIEW)

    def test_refute_needs_one_verdict_per_claim(self):
        code, _, calls = self.refute(CLAIMS, answer=reply({'verdicts': [verdict('A1')]}))
        self.assertEqual(code, 0)
        self.assertEqual(calls[0]['command'], self.expected_command(claude_review.REFUTE_SCHEMA))
        self.assertIn('"id": "A1"', calls[0]['prompt'])
        for ids in ([], ['A2'], ['A1', 'A1']):
            with self.subTest(ids):
                code, text, _ = self.refute(CLAIMS, answer=reply({'verdicts': [verdict(i) for i in ids]}))
                self.assertEqual(code, 1)
                self.assertIn('do not match', json.loads(text)['error'])
        for verdicts in (['A1'], [{'id': 'A1'}]):
            with self.subTest(verdicts):
                code, text, _ = self.refute(CLAIMS, answer=reply({'verdicts': verdicts}))
                self.assertEqual((code, json.loads(text)['result']), (1, None))

    def test_bad_input_stops_before_claude(self):
        for claims in ([], [{'claim': 'no id'}], CLAIMS * 2, [{**CLAIMS[0], 'source': 'codex'}]):
            with self.subTest(claims):
                code, _, calls = self.refute(claims)
                self.assertEqual((code, calls), (2, []))
        for base, message in (('HEAD', 'No changes'), ('missing', 'rev-parse failed'), ('--output=x', 'rev-parse failed')):
            with self.subTest(base):
                code, text, calls = self.run_script('review', '--cwd', str(self.repo), f'--base={base}')
                self.assertEqual((code, calls), (2, []))
                self.assertIn(message, json.loads(text)['error'])
        self.assertEqual(self.git('status', '--porcelain'), '')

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

    def test_network_succeeds_when_the_connection_does(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(claude_review.socket, 'create_connection'):
            self.assertIs(claude_review.network(), True)

    def test_setup_reports_a_missing_claude(self):
        with patch.object(sys, 'argv', ['claude_review.py', 'setup']), patch.object(claude_review, 'configure_process'), \
                patch.object(claude_review, 'find_program', return_value=None), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(claude_review.main(), 1)
        self.assertIn('not found on PATH', json.loads(out.getvalue())['error'])

    def test_batch_wrapper_resolves_to_the_native_program(self):
        with patch.object(claude_review, 'find_program', return_value=str(self.dir / 'claude.CMD')):
            with self.assertRaisesRegex(ValueError, 'batch wrapper'):
                claude_review.find_claude()
            native = self.dir / 'node_modules/@anthropic-ai/claude-code/bin/claude.exe'
            native.parent.mkdir(parents=True)
            native.touch()
            self.assertEqual(Path(claude_review.find_claude()), native)

    def test_programs_in_the_current_directory_are_not_used(self):
        name = 'claude.exe' if os.name == 'nt' else 'claude'
        for folder in ('checkout', 'bin'):
            (self.dir / folder).mkdir()
            (self.dir / folder / name).touch(mode=0o755)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.dir / 'checkout')
        with patch.dict(os.environ, {'PATH': os.pathsep.join(['', '.'])}):
            self.assertIsNone(claude_review.find_program('claude'))
        with patch.dict(os.environ, {'PATH': os.pathsep.join(['.', str(self.dir / 'bin')])}):
            found = claude_review.find_program('claude')
        self.assertEqual(Path(found).parent, self.dir / 'bin')

    def run_stand_in(self, code, timeout):
        """Run Python code in place of claude, through the real process handling."""
        folder = Path(tempfile.mkdtemp(dir=self.dir))
        started = time.monotonic()
        result = claude_review.run_process([sys.executable, '-c', code], self.repo, '輸入', timeout, folder, lambda pid: None)
        return result, time.monotonic() - started

    def test_process_input_and_output(self):
        (status, out, err), _ = self.run_stand_in(
            'import sys; sys.stdout.buffer.write(sys.stdin.buffer.read()); sys.stderr.write("log"); sys.exit(3)', 60)
        self.assertEqual((status, out.decode('utf-8'), err), (3, '輸入', b'log'))

    def test_timeout_stops_the_whole_process_tree(self):
        code = ('import subprocess, sys, time\n'
                'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])\n'
                'print(child.pid, flush=True); print("retrying", file=sys.stderr, flush=True); time.sleep(120)')
        (status, out, err), elapsed = self.run_stand_in(code, 15)
        self.assertIsNone(status)
        self.assertIn(b'retrying', err)
        self.assertLess(elapsed, 60)
        deadline = time.monotonic() + 10
        while alive(int(out)) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(alive(int(out)))

    @unittest.skipIf(os.name == 'nt', 'Windows cannot intercept a forced kill')
    def test_signals_stop_claude_too(self):
        folder, pid_file = self.dir / 'fakebin', self.dir / 'claude.pid'
        folder.mkdir()
        (folder / 'claude').write_text(f'#!/bin/sh\necho $$ > "{pid_file}"\nexec sleep 120\n', encoding='utf-8')
        (folder / 'claude').chmod(0o755)
        env = {**os.environ, 'PATH': f'{folder}{os.pathsep}{os.environ["PATH"]}'}
        for name in ('SIGTERM', 'SIGHUP'):
            with self.subTest(name):
                pid_file.unlink(missing_ok=True)
                script = subprocess.Popen([sys.executable, str(SCRIPT), 'review', '--cwd', str(self.repo), '--base', self.base],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
                self.addCleanup(script.kill)
                deadline = time.monotonic() + 30
                while not (pid_file.exists() and pid_file.read_text().strip()) and time.monotonic() < deadline:
                    time.sleep(0.1)
                pid = int(pid_file.read_text())
                script.send_signal(getattr(signal, name))
                self.assertEqual(script.wait(timeout=30), 128 + getattr(signal, name))
                self.assertFalse(alive(pid))

    def test_leftover_child_does_not_delay_the_answer(self):
        code = ('import subprocess, sys\n'
                'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])\nprint(child.pid)')
        (status, out, _), elapsed = self.run_stand_in(code, 60)
        os.kill(int(out), signal.SIGTERM)
        self.assertEqual(status, 0)
        self.assertLess(elapsed, 25)

    def test_output_survives_a_legacy_console_encoding(self):
        claims = self.write('utf8.json', json.dumps([{**CLAIMS[0], 'claim': '會壞掉'}], ensure_ascii=False))
        result = subprocess.run([sys.executable, str(SCRIPT), 'refute', '--cwd', str(self.repo), '--base', self.base,
                                 '--claims', claims, '--print-prompt'], capture_output=True,
                                env={**os.environ, 'PYTHONIOENCODING': 'ascii'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('會壞掉', result.stdout.decode('utf-8'))


if __name__ == '__main__':
    unittest.main()
