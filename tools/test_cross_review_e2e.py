"""A whole cross review of one small PR, offline, through the scripts that ship.

Both reviewers are stand-ins that answer from tools/fixtures/cross-review/scenario.json, and the
host's own steps (writing the ledger, the rulings) are taken from the same file, so this proves the
plumbing between the stages and not what a model would say. docs/cross-review-rehearsal.md walks
the same scenario with a real host.
"""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'skills/cross-review/scripts'
sys.path.insert(0, str(SCRIPTS))
import claude_review
import review_plan

SCENARIO = json.loads((ROOT / 'tools/fixtures/cross-review/scenario.json').read_text(encoding='utf-8'))
CLAIM_FIELDS = ['claim', 'failure_scenario', 'id', 'location', 'severity']
# Nothing that says who raised a claim, or how sure they were, may reach a refuter.
LEAKS = ('"reviewer_id"', '"lens"', '"plan_id"', '"assignments"', '"C1"', '"C3"', '"X1"', '"X2"', '"X3"', '"source"', '"confidence"', '"raw"', '"conflicts"', '"introduced"',
         'claude-x', 'gpt-x', 'Two statements on one line', 'the caller is inferred', 'this function is not new')
THREAD = '01a29870-0d9d-7531-a722-808afd2979a1'


class CrossReviewEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.dir = Path(temp.name).resolve()
        (cls.dir / 'gitconfig').write_bytes(b'')
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('GIT_', 'ANTHROPIC_'))}
        env.update(GIT_CONFIG_GLOBAL=str(cls.dir / 'gitconfig'), GIT_CONFIG_NOSYSTEM='1', CODEX_HOME=str(cls.dir / 'codex'))
        environ = patch.dict(os.environ, env, clear=True)
        environ.start()
        cls.addClassCleanup(environ.stop)
        cls.repo = cls.dir / 'repo'
        cls.repo.mkdir()
        cls.git('init', '-q')
        cls.base = cls.commit(SCENARIO['files']['base'])
        cls.head = cls.commit(SCENARIO['files']['head'])

    @classmethod
    def git(cls, *args):
        return subprocess.run(['git', '-C', str(cls.repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com', *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    @classmethod
    def commit(cls, files):
        for name, content in files.items():
            (cls.repo / name).write_bytes(content.encode('utf-8'))
        cls.git('add', '.')
        cls.git('commit', '-qm', 'change')
        return cls.git('rev-parse', 'HEAD')

    def setUp(self):
        self.scratch = self.dir / self.id().rsplit('.', 1)[-1]
        self.scratch.mkdir()

    def write(self, name, value):
        path = self.scratch / name
        path.write_text(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        return str(path)

    def test_local_targets_without_remote(self):
        self.assertEqual(self.git('remote'), '')
        for target in ('HEAD', self.base[:8] + '..' + self.head[:8], 'HEAD~1..HEAD'):
            args = self.write('args.json', [target, '--deep'])
            command = [sys.executable, str(SCRIPTS / 'review_plan.py'), 'parse', '--args', args, '--repo', self.repo]
            result = json.loads(subprocess.check_output(command, cwd=self.scratch))
            self.assertEqual((result['base'], result['head']), (self.base, self.head))
        # Build a merge object without moving HEAD or touching the shared fixture files.
        merge = self.git('commit-tree', 'HEAD^{tree}', '-p', self.base, '-p', self.head, '-m', 'merge')
        self.assertEqual(review_plan.resolve_local(self.repo, merge[:8]), dict(base=self.base, head=merge))
        for target in (self.base, 'HEAD..HEAD', 'HEAD..HEAD~1', 'HEAD~99', 'HEAD..' + merge):
            with self.assertRaises(ValueError):
                review_plan.resolve_local(self.repo, target)

    def ledger(self, *args):
        done = subprocess.run([sys.executable, str(SCRIPTS / 'review_ledger.py'), *args], capture_output=True, text=True,
                              encoding='utf-8')
        return done.returncode, json.loads(done.stdout) if done.stdout.strip() else done.stderr

    def claude(self, command, *args, answers=()):
        """Run claude_review.py with a stand-in for the claude program; return exit status, output and the prompts sent."""
        answers, prompts = list(answers), []

        def fake_process(_command, _cwd, prompt, _timeout, _folder, on_start):
            prompts.append(prompt)
            on_start(4321)
            body = {'is_error': False, 'subtype': 'success', 'structured_output': answers.pop(0), 'total_cost_usd': 0.1,
                    'modelUsage': {'claude-x': {}}}
            return 0, json.dumps(body).encode(), b''
        argv = ['claude_review.py', command, '--cwd', str(self.repo), '--base', self.base, *args]
        if '--print-prompt' not in args:
            argv += ['--destination', 'Anthropic']
        with patch.object(sys, 'argv', argv), patch.object(claude_review, 'find_claude', return_value='claude'), \
                patch.object(claude_review, 'auth_status', return_value={'loggedIn': True, 'apiProvider': 'firstParty'}), \
                patch.object(claude_review, 'run_process', side_effect=fake_process), \
                patch.object(claude_review, 'configure_process'), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            code = claude_review.main()
        return code, out.getvalue(), prompts

    def write_ledger(self):
        """The host's step: every raw finding numbered, merged by root cause or excluded with a reason."""
        return self.write('ledger.json', {'head': self.head, 'base': self.base, **SCENARIO['ledger']})

    def blind_claims(self, ledger, *options):
        """Write both claims files; return their paths by the side that must refute them."""
        paths = {}
        for side in ('claude', 'codex'):
            paths[side] = str(self.scratch / f'claims-for-{side}.json')
            code, report = self.ledger('claims', '--ledger', ledger, '--for', side, '--output', paths[side], *options)
            self.assertEqual((code, report['claims']), (0, SCENARIO['expected'][f'claims_for_{side}']))
            claims = json.loads(Path(paths[side]).read_text(encoding='utf-8'))
            self.assertTrue(all(sorted(claim) == CLAIM_FIELDS for claim in claims))
        return paths

    def assert_blind(self, prompt):
        for leak in LEAKS:
            self.assertNotIn(leak, prompt)

    def rule_and_reconcile(self, ledger, refutations):
        """The host's rulings go into the ledger, and the ledger must then add up to the scenario's expected report."""
        value = json.loads(Path(ledger).read_text(encoding='utf-8'))
        for issue in value['issues']:
            ruling = SCENARIO['rulings'][issue['id']]
            # What the host records about a refutation is what the checked answers hold, not what it remembers.
            given = refutations.get(issue['id'])
            self.assertEqual(ruling['refutation']['status'], given['verdict'].lower() if given else 'not run')
            if given:
                self.assertEqual(ruling['refutation']['evidence'], given['evidence'])
            issue.update(ruling)
        code, report = self.ledger('check', '--ledger', self.write('ledger.json', value), '--head', self.head, '--base', self.base)
        self.assertEqual((code, report), (0, SCENARIO['expected']['check']))
        # A finding that slips out of the ledger is caught, and then the PR cannot be called ready.
        value['raw'][2].pop('issue')
        code, report = self.ledger('check', '--ledger', self.write('broken.json', value), '--head', self.head, '--base', self.base)
        self.assertEqual((code, report['consistent']), (1, False))
        self.assertIn('C3', report['problems'][0])
        self.assertNotIn('ready to merge', report['allowed_verdicts'])

    def test_planned_runs(self):
        """Run the shipped CLIs, adapting the existing two providers' fixture findings at the host boundary."""
        script = str(SCRIPTS / 'review_plan.py')

        def planner(*args, success=True):
            done = subprocess.run([sys.executable, script, *args], capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(done.returncode == 0, success, done.stderr)
            if success:
                return json.loads(done.stdout)

        for host in ('codex', 'claude'):
            for mode in ('standard', 'deep'):
                with self.subTest(host=host, mode=mode):
                    path = str(self.scratch / f'{host}-{mode}.json')
                    tokens = self.write('args.json', ['29', '--mode', mode, '退款 契約'])
                    self.assertEqual(planner('parse', '--args', tokens)['focus'], ['退款 契約'])
                    lenses = [dict(lens=name, required=True, trigger='New checkout', scope=['checkout.py'],
                                   criterion='Compare discount callers') for name in ('tests', 'compatibility')]
                    spec = dict(head=self.head, base=self.base, host=host, reason='New payments caller',
                                risks=['payments'], lenses=lenses if mode == 'deep' else [])
                    freeze = ('freeze', '--args', tokens, '--spec', self.write('spec.json', spec), '--plan', path)
                    saved = planner(*freeze)
                    planner(*freeze, success=False)  # Cannot overwrite the pre-run plan.
                    results = []
                    for task in saved['plan']['assignments']:
                        side = task['source']
                        findings = []
                        if task['route'] == 'general':
                            for n, f in enumerate(SCENARIO['reviews'][side]['findings'], 1):
                                raw = next(r for r in SCENARIO['ledger']['raw'] if r['id'] == task['id'][0] + str(n))
                                findings.append(dict(key=str(n), severity=f['severity'], confidence=f.get('confidence', 'medium'),
                                                     introduced=raw.get('introduced', 'unclear')))
                        results.append(dict(reviewer_id=task['id'], plan_id=saved['plan_id'], source=side,
                                            head=self.head, base=self.base, status='complete', findings=findings,
                                            checked={s: 'Checked checkout.py:6 against shop.py:2' for s in task['scope']},
                                            not_checked=[], test_gaps=[], residual_risks=[]))

                    def seed():
                        return planner('seed', '--plan', path, '--results', self.write('results.json', results[::-1]))

                    data = seed()
                    for raw, original in zip(data['raw'], SCENARIO['ledger']['raw']):
                        self.assertEqual(raw['id'], original['id'])
                        raw.update({k: original[k] for k in ('issue', 'excluded') if k in original})
                    data['issues'] = [dict(i, **SCENARIO['rulings'][i['id']]) for i in SCENARIO['ledger']['issues']]
                    ledger = self.write('planned.json', data)
                    self.blind_claims(ledger, '--plan', path)
                    args = ['check', '--ledger', ledger, '--head', self.head, '--base', self.base, '--plan', path]
                    code, report = self.ledger(*args, '--view', 'full')
                    self.assertEqual(code, 0, report)
                    self.assertEqual(report['counts'], SCENARIO['expected']['check']['counts'])
                    self.assertEqual(report['view']['completed'], len(results))
                    if mode == 'deep':
                        for r in results:
                            r['findings'] = []
                        results[2].update(status='failed', reason='Unverified toolkit aspect or unavailable agent')
                        self.write('planned.json', seed())
                        code, report = self.ledger(*args, '--view', 'blocking')
                        self.assertEqual(code, 0, report)
                        self.assertEqual(report['view']['allowed_verdicts'], ['needs clarification'])
                        self.assertEqual(report['view']['missing'][0]['id'], results[2]['reviewer_id'])
                        results.append(dict(results[2], attempt=2, status='complete'))
                        self.write('planned.json', seed())
                        self.assertEqual(self.ledger(*args)[1]['allowed_verdicts'], ['ready to merge'])
                        self.assertEqual(self.ledger(*args, '--range-invalid')[1]['allowed_verdicts'], ['needs clarification'])
                        self.assertEqual(self.ledger(*args[:-2])[0], 1)

    def test_codex_host(self):
        answers = SCENARIO['answers']
        # 2. Two independent reviews: Claude through the helper, Codex from the printed prompt.
        code, text, prompts = self.claude('review', '--output', str(self.scratch / 'claude-review.json'),
                                          answers=[SCENARIO['reviews']['claude']])
        report = json.loads(text)
        self.assertEqual((code, report['warnings'], len(report['result']['findings'])), (0, [], 3))
        code, codex_prompt, _ = self.claude('review', '--print-prompt')
        self.assertEqual(code, 0)
        self.assertNotIn('negative price', codex_prompt)  # nothing of Claude's review is in Codex's prompt
        # 3. The ledger, then blind claims in both directions.
        ledger = self.write_ledger()
        claims = self.blind_claims(ledger)
        # Codex's findings -> Claude: one good verdict, one without evidence, one for an id nobody asked about.
        first = str(self.scratch / 'claude-refute.json')
        code, text, prompts = self.claude('refute', '--claims', claims['claude'], '--output', first, answers=[answers['claude_first']])
        report = json.loads(text)
        self.assertEqual((code, report['retry'], [v['id'] for v in report['result']['verdicts']]), (0, ['F-004'], ['F-002']))
        self.assertTrue(any('B9' in warning for warning in report['warnings']))
        self.assert_blind(prompts[0])
        # Only the claim that got no verdict is asked again, once.
        retry = [claim for claim in json.loads(Path(claims['claude']).read_text(encoding='utf-8')) if claim['id'] in report['retry']]
        second = str(self.scratch / 'claude-refute-2.json')
        code, text, prompts = self.claude('refute', '--claims', self.write('retry.json', retry), '--output', second,
                                          answers=[answers['claude_retry']])
        self.assertEqual(code, 0)
        self.assertNotIn('F-002', prompts[0])
        code, by_claude = self.ledger('verdicts', '--claims', claims['claude'], '--answer', first, '--answer', second)
        self.assertEqual((code, by_claude['no_verdict'], [v['id'] for v in by_claude['verdicts']]), (0, [], ['F-002', 'F-004']))
        # Claude's findings -> Codex: the printed prompt goes to a fresh subagent, whose reply is checked as it came.
        code, prompt, _ = self.claude('refute', '--claims', claims['codex'], '--print-prompt')
        self.assertEqual(code, 0)
        self.assertIn('"id": "F-003"', prompt)
        self.assert_blind(prompt)
        code, by_codex = self.ledger('verdicts', '--claims', claims['codex'], '--answer', self.write('codex-refute.txt', answers['codex_first']))
        self.assertEqual((code, by_codex['retry'], [v['id'] for v in by_codex['verdicts']]), (0, [], ['F-003']))
        # 4 and 5. The host rules on every issue, and the report's numbers come from the ledger.
        self.rule_and_reconcile(ledger, {v['id']: v for v in by_claude['verdicts'] + by_codex['verdicts']})

    def test_claude_code_host(self):
        """The same review where no claude_review.py runs: Codex answers through its plugin, Claude through agents."""
        answers = SCENARIO['answers']
        # 2. The plugin's review JSON and the agents' findings reach the host directly; it writes the ledger from them.
        ledger = self.write_ledger()
        claims = self.blind_claims(ledger)
        for side in claims:
            self.assert_blind(Path(claims[side]).read_text(encoding='utf-8'))
        # Claude's findings -> Codex: the plugin wraps the reply in its own JSON, text and all.
        task = self.write('codex-refute.json', {'status': 0, 'threadId': THREAD, 'rawOutput': answers['codex_first'],
                                                'touchedFiles': [], 'reasoningSummary': None})
        code, by_codex = self.ledger('verdicts', '--claims', claims['codex'], '--answer', task)
        self.assertEqual((code, by_codex['retry'], [v['id'] for v in by_codex['verdicts']]), (0, [], ['F-003']))
        # Codex's findings -> Claude: an agent's reply saved as text, then a second agent for what was left.
        first = self.write('claude-refute.txt', 'My verdicts:\n\n' + json.dumps(answers['claude_first']))
        code, report = self.ledger('verdicts', '--claims', claims['claude'], '--answer', first)
        self.assertEqual((code, report['retry']), (0, ['F-004']))
        second = self.write('claude-refute-2.txt', '```json\n' + json.dumps(answers['claude_retry']) + '\n```')
        code, by_claude = self.ledger('verdicts', '--claims', claims['claude'], '--answer', first, '--answer', second)
        self.assertEqual((code, by_claude['no_verdict'], [v['id'] for v in by_claude['verdicts']]), (0, [], ['F-002', 'F-004']))
        # A failed Codex task is a failed run, whatever text it left behind.
        failed = self.write('failed.json', {'status': 1, 'threadId': THREAD, 'rawOutput': 'Looks fine to me.'})
        code, report = self.ledger('verdicts', '--claims', claims['codex'], '--answer', failed)
        self.assertEqual((code, report['verdicts'], report['retry']), (1, [], ['F-003']))
        # The report names the model Codex ran, read from the session file of that same task.
        sessions = self.dir / 'codex/sessions/2026/12/21'
        sessions.mkdir(parents=True, exist_ok=True)
        context = {'type': 'turn_context', 'payload': {'model': 'gpt-x', 'effort': 'high', 'sandbox_policy': {'type': 'read-only'}}}
        (sessions / f'rollout-2026-12-21T19-50-10-{THREAD}.jsonl').write_text(json.dumps(context) + '\n', encoding='utf-8')
        done = subprocess.run([sys.executable, str(SCRIPTS / 'codex_settings.py'), task], capture_output=True, text=True, encoding='utf-8')
        self.assertEqual((done.returncode, json.loads(done.stdout)['model'], json.loads(done.stdout)['sandbox']), (0, 'gpt-x', 'read-only'))
        self.rule_and_reconcile(ledger, {v['id']: v for v in by_claude['verdicts'] + by_codex['verdicts']})

    def test_refute_rejects_attributed_retry_before_dispatch(self):
        issue = SCENARIO['ledger']['issues'][0]
        claim = {k: issue[k] for k in CLAIM_FIELDS}
        claim['location'] = 'refund.py:7 (reviewer_id=X-1)'
        code, text, prompts = self.claude('refute', '--claims', self.write('retry.json', [claim]), answers=[{}])
        self.assertEqual((code, prompts), (2, []))
        self.assertIn('location', json.loads(text)['error'])


if __name__ == '__main__':
    unittest.main()
