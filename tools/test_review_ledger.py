"""Offline tests for pr-cross-review/scripts/review_ledger.py, run as the program the hosts run."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'skills/pr-cross-review/scripts/review_ledger.py'
HEAD, BASE = 'a' * 40, 'b' * 40
CLAIM = {'id': 'F-001', 'severity': 'high', 'location': 'a.py:1', 'claim': 'It breaks.', 'failure_scenario': 'On empty input.'}


def claims(*names):
    return [{**CLAIM, 'id': name} for name in names]


def verdict(name, **changes):
    return {'id': name, 'verdict': 'REFUTED', 'evidence': 'a.py:1 returns early for empty input.', 'introduced_by_pr': 'yes',
            'severity': 'low', **changes}


def raw(name, source, issue=None, **changes):
    entry = {'id': name, 'source': source, 'severity': 'medium', 'introduced': 'yes', **changes}
    return {**entry, 'issue': issue} if issue else entry


def issue(name, final='confirmed', priority='should fix', scope='introduced', status='confirmed', **changes):
    return {**CLAIM, 'id': name, 'severity': 'medium', 'conflicts': [],
            'refutation': {'status': status, 'evidence': 'a.py:1 is reached from b.py:4 with an empty list.', 'retried': False},
            'final': {'verdict': final, 'reason': 'b.py:4 calls it with an empty list and a.py:1 divides by its length.',
                      'scope': scope, 'severity': priority}, **changes}


def ledger(raws, issues, **changes):
    return {'head': HEAD, 'base': BASE, 'reviews': {'claude': 'complete', 'codex': 'complete'}, 'raw': raws, 'issues': issues,
            **changes}


class ReviewLedgerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)

    def write(self, name, value):
        path = self.dir / name
        path.write_text(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), encoding='utf-8')
        return str(path)

    def run_script(self, *args):
        """Return the exit status and the JSON the script printed (its error text when it printed none)."""
        done = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, encoding='utf-8')
        return done.returncode, json.loads(done.stdout) if done.stdout.strip() else done.stderr

    def check(self, value, head=HEAD, base=BASE):
        return self.run_script('check', '--ledger', self.write('ledger.json', value), '--head', head, '--base', base)

    def verdicts(self, asked, *answers):
        files = [self.write(f'answer-{number}.txt', answer) for number, answer in enumerate(answers)]
        return self.run_script('verdicts', '--claims', self.write('claims.json', asked),
                               *(part for file in files for part in ('--answer', file)))

    def test_two_clean_reviews_need_no_refutation(self):
        value = ledger([], [])
        for side in ('claude', 'codex'):
            output = self.dir / f'{side}.json'
            code, report = self.run_script('claims', '--ledger', self.write('ledger.json', value), '--for', side,
                                           '--output', str(output))
            self.assertEqual((code, report, output.exists()), (0, {'claims': [], 'output': None}, False))
        code, report = self.check(value)
        self.assertEqual((code, report['consistent'], report['allowed_verdicts']), (0, True, ['ready to merge']))
        self.assertEqual(set(report['counts'].values()), {0})

    def test_claims_hold_five_fields_and_go_to_the_side_that_did_not_raise_them(self):
        value = ledger([raw('C1', 'claude', 'F-001', confidence='low'), raw('X1', 'codex', 'F-002'),
                        raw('C2', 'claude', 'F-003'), raw('X2', 'codex', 'F-003')],
                       [issue('F-001', model='claude-x', raw_ids=['C1']), issue('F-002'), issue('F-003', status='not run')])
        for side, expected in (('codex', 'F-001'), ('claude', 'F-002')):
            output = self.dir / f'{side}.json'
            code, report = self.run_script('claims', '--ledger', self.write('ledger.json', value), '--for', side,
                                           '--output', str(output))
            self.assertEqual((code, report['claims']), (0, [expected]))
            self.assertEqual(json.loads(output.read_text(encoding='utf-8')), [{**CLAIM, 'id': expected, 'severity': 'medium'}])
        # A claim that is not plain text could carry anything, so the ledger is refused.
        value['issues'][0]['location'] = {'file': 'a.py', 'by': 'claude'}
        code, text = self.run_script('claims', '--ledger', self.write('ledger.json', value), '--for', 'codex',
                                     '--output', str(self.dir / 'out.json'))
        self.assertEqual(code, 2)
        self.assertIn('non-empty text', text)

    def test_claims_with_anything_else_are_refused(self):
        for extra in ({'source': 'codex'}, {'confidence': 'low'}, {'model': 'gpt-x'}, {'history': []}, {'id': 'C1'},
                      {'severity': 'blocker'}, {'failure_scenario': None}, {'claim': ['nested', {'source': 'codex'}]}):
            with self.subTest(extra):
                code, text = self.verdicts([{**CLAIM, **extra}], {'verdicts': [verdict('F-001')]})
                self.assertEqual(code, 2)
                self.assertIn('claim', text.lower())

    def test_good_verdicts_stand_and_the_rest_get_one_retry(self):
        asked = claims('F-001', 'F-002', 'F-003', 'F-004')
        first = {'verdicts': [verdict('F-001'), verdict('F-002'), verdict('F-002'), verdict('F-003', evidence='  '),
                              verdict('B9')]}
        code, report = self.verdicts(asked, first)
        self.assertEqual((code, report['verdicts'], report['retry'], report['no_verdict']),
                         (0, [verdict('F-001')], ['F-002', 'F-003', 'F-004'], []))
        self.assertEqual(len(report['warnings']), 1)
        self.assertIn('B9', report['warnings'][0])
        # The retry cannot change a verdict that stood, and what it leaves open has no verdict.
        second = {'verdicts': [verdict('F-001', verdict='CONFIRMED'), verdict('F-002', evidence='c.py:9 validates it first.'),
                               verdict('F-003', evidence='ok')]}
        code, report = self.verdicts(asked, first, second)
        self.assertEqual(code, 0)
        self.assertEqual(report['verdicts'], [verdict('F-001'), verdict('F-002', evidence='c.py:9 validates it first.')])
        self.assertEqual((report['retry'], report['no_verdict']), ([], ['F-003', 'F-004']))
        self.assertEqual(self.verdicts(asked, first, second, second)[0], 2)

    def test_a_verdict_needs_valid_values_and_a_reason(self):
        for change in ({'evidence': ''}, {'evidence': None}, {'evidence': 7}, {'evidence': 'Agreed.'}, {'evidence': '同意'},
                       {'verdict': 'confirmed'}, {'introduced_by_pr': 'maybe'}, {'severity': None}):
            with self.subTest(change):
                code, report = self.verdicts(claims('F-001'), {'verdicts': [verdict('F-001', **change)]})
                self.assertEqual((code, report['verdicts'], report['retry']), (1, [], ['F-001']))
        entry = verdict('F-001', verdict='UNCERTAIN', evidence='Whether any caller passes an empty list is not in the diff.',
                        note='dropped')
        code, report = self.verdicts(claims('F-001'), {'verdicts': [entry]})
        self.assertEqual((code, list(report['verdicts'][0])), (0, ['id', 'verdict', 'evidence', 'introduced_by_pr', 'severity']))

    def test_verdicts_are_found_in_every_form_a_reviewer_answers_in(self):
        body = {'verdicts': [verdict('F-001')]}
        fenced = f'Here you go:\n```json\n{json.dumps(body)}\n```\n'
        for answer in (body, {'result': body, 'error': None}, {'status': 0, 'threadId': 't', 'rawOutput': fenced}, fenced):
            with self.subTest(answer):
                self.assertEqual(self.verdicts(claims('F-001'), answer)[1]['verdicts'], [verdict('F-001')])
        # An answer that cannot be read is a failed run, never "nothing to report".
        for answer in ('No problems found.', {'result': None}, {'status': 0, 'rawOutput': ''}, '[]'):
            with self.subTest(answer):
                code, report = self.verdicts(claims('F-001'), answer)
                self.assertEqual((code, report['verdicts'], report['retry']), (1, [], ['F-001']))
                self.assertIn('holds no list of verdicts', report['warnings'][-1])

    def test_a_failed_run_gives_no_verdict_whatever_it_left_behind(self):
        body = {'verdicts': [verdict('F-001', verdict='CONFIRMED')]}
        text = json.dumps(body)
        # Codex's task report: only the exit status 0 is a finished run; a killed process has none.
        failures = [{'status': status, 'threadId': 't', 'rawOutput': text} for status in (1, 130, None, '0', False)]
        failures += [{'threadId': 't', 'rawOutput': text}, {'result': body, 'error': 'timed out'}, {'status': 1, 'rawOutput': ''}]
        for answer in failures:
            with self.subTest(answer):
                code, report = self.verdicts(claims('F-001'), answer)
                self.assertEqual((code, report['verdicts'], report['retry']), (1, [], ['F-001']))
                self.assertIn('comes from a run that failed', report['warnings'][-1])
        code, report = self.verdicts(claims('F-001'), {'result': {'status': 1, 'rawOutput': text}})
        self.assertEqual((code, report['verdicts']), (1, []))
        # A "status" the refuter wrote into its own answer says nothing about the run.
        own = {'status': 0, 'rawOutput': json.dumps({'status': 'done', **body})}
        self.assertEqual(self.verdicts(claims('F-001'), own)[1]['verdicts'], body['verdicts'])
        # The failed first run does not stand in the way of the retry's answer.
        good = {'status': 0, 'threadId': 't', 'rawOutput': json.dumps({'verdicts': [verdict('F-001')]})}
        code, report = self.verdicts(claims('F-001'), failures[0], good)
        self.assertEqual((code, report['verdicts'], report['no_verdict']), (0, [verdict('F-001')], []))
        self.assertEqual(len(report['warnings']), 1)
        # A failed retry cannot add a verdict either.
        code, report = self.verdicts(claims('F-001', 'F-002'), {'verdicts': [verdict('F-001')]},
                                     {'status': 1, 'rawOutput': json.dumps({'verdicts': [verdict('F-002')]})})
        self.assertEqual((code, report['verdicts'], report['no_verdict']), (0, [verdict('F-001')], ['F-002']))

    def test_every_raw_finding_is_accounted_for_once(self):
        style = raw('X2', 'codex', excluded='style preference, no project rule behind it')
        good = ledger([raw('C1', 'claude', 'F-001'), raw('X1', 'codex', 'F-001'), raw('C2', 'claude', 'F-002'), style],
                      # F-001 has two sources and one root cause; F-002 is another defect on the same line.
                      [issue('F-001', status='not run'), issue('F-002', final='refuted', priority=None, status='refuted')])
        code, report = self.check(good)
        self.assertEqual((code, report['problems']), (0, []))
        self.assertEqual(report['counts'], {'claude': 2, 'codex': 2, 'excluded': 1, 'issues': 2, 'overlapping': 1,
                                            'confirmed': 1, 'refuted': 1, 'uncertain': 0, 'pre_existing': 0, 'no_verdict': 0})
        broken = {
            'C2: give either': lambda value: value['raw'][2].pop('issue'),
            'X2: "excluded" gives no reason': lambda value: value['raw'][3].update(excluded=' '),
            'C2: its issue F-009': lambda value: value['raw'][2].update(issue='F-009'),
            'F-002: no raw finding': lambda value: value['raw'][2].update(issue='F-001'),
            'raw finding id C1 is': lambda value: value['raw'][1].update(id='C1'),
            'issue id F-001 is': lambda value: value['issues'][1].update(id='F-001'),
            'F-002: "final.verdict"': lambda value: value['issues'][1].pop('final'),
            'F-001: "final.reason"': lambda value: value['issues'][0]['final'].update(reason='ok'),
            'F-002: "refutation.status"': lambda value: value['issues'][1].pop('refutation'),
            'F-002: only an issue both': lambda value: value['issues'][1]['refutation'].update(status='not run'),
            'F-002: the refutation is "refuted" without evidence': lambda value: value['issues'][1]['refutation'].pop('evidence'),
            '"reviews.codex" must be': lambda value: value['reviews'].pop('codex'),
        }
        for message, change in broken.items():
            with self.subTest(message):
                value = copy.deepcopy(good)
                change(value)
                code, report = self.check(value)
                self.assertEqual((code, report['consistent'], report['allowed_verdicts']), (1, False, ['needs clarification']))
                self.assertTrue(any(message in problem for problem in report['problems']), report['problems'])

    def test_agreement_that_hides_a_disagreement_is_not_accepted(self):
        for change in ({'introduced': 'no'}, {'severity': 'high'}):
            with self.subTest(change):
                value = ledger([raw('C1', 'claude', 'F-001'), raw('X1', 'codex', 'F-001', **change)], [issue('F-001', status='not run')])
                code, report = self.check(value)
                self.assertEqual(code, 1)
                self.assertIn('record that in "conflicts"', report['problems'][0])
                value['issues'][0]['conflicts'] = ['One side says the function is old, the other names the new caller b.py:4.']
                self.assertEqual(self.check(value)[0], 0)
        same = ledger([raw('C1', 'claude', 'F-001'), raw('X1', 'codex', 'F-001', severity='low')], [issue('F-001', status='not run')])
        self.assertEqual(self.check(same)[0], 0)

    def test_the_ledger_decides_which_verdicts_are_open(self):
        def allowed(*issues, **changes):
            raws = [raw(f'C{number}', 'claude', entry['id']) for number, entry in enumerate(issues)]
            code, report = self.check(ledger(raws, list(issues), **changes))
            self.assertEqual(code, 0, report)
            return report
        # A refutation that did not hold, with the path traced by the host: a bug, with its reason.
        report = allowed(issue('F-001', status='refuted'))
        self.assertEqual((report['counts']['confirmed'], report['allowed_verdicts']), (1, ['ready to merge', 'merge after fixes']))
        # Not shown either way and not serious enough to block: reported, never as a bug.
        report = allowed(issue('F-001', final='uncertain', status='refuted'))
        self.assertEqual((report['counts']['uncertain'], report['blocking'], report['allowed_verdicts']), (1, [], ['ready to merge']))
        # The refutation failed twice and the host could not settle a serious claim.
        report = allowed(issue('F-001', final='uncertain', priority='must fix', status='no verdict'))
        self.assertEqual((report['counts']['no_verdict'], report['unsettled'], report['allowed_verdicts']),
                         (1, ['F-001'], ['needs clarification']))
        # A confirmed blocker decides the verdict; what is unsettled is still listed.
        report = allowed(issue('F-001', priority='must fix'), issue('F-002', final='uncertain', priority='must fix'))
        self.assertEqual((report['blocking'], report['unsettled'], report['allowed_verdicts']),
                         (['F-001'], ['F-002'], ['merge after fixes', 'needs a redesign']))
        # A defect that was there before is real, and does not block this PR.
        report = allowed(issue('F-001', priority='must fix', scope='pre-existing'))
        self.assertEqual((report['counts']['pre_existing'], report['blocking'], report['allowed_verdicts']),
                         (1, [], ['ready to merge', 'merge after fixes']))
        # Real and serious, but nobody could show that this PR introduced it: a question, not a blocker.
        report = allowed(issue('F-001', priority='must fix', scope='unclear'))
        self.assertEqual((report['blocking'], report['unsettled'], report['allowed_verdicts']),
                         ([], ['F-001'], ['needs clarification']))
        report = allowed(issue('F-001', scope='unclear'))
        self.assertEqual((report['unsettled'], report['allowed_verdicts']), ([], ['ready to merge', 'merge after fixes']))
        # The host kept the failed refutation on record although it settled the issue itself.
        self.assertEqual(allowed(issue('F-001', status='no verdict'))['counts']['no_verdict'], 1)
        report = allowed(issue('F-001'), reviews={'claude': 'complete', 'codex': 'failed'})
        self.assertEqual((report['incomplete_reviews'], report['allowed_verdicts']), (['codex'], ['needs clarification']))

    def test_a_ledger_of_another_run_does_not_reconcile(self):
        value = ledger([raw('C1', 'claude', 'F-001')], [issue('F-001')])
        for head, base, message in (('c' * 40, BASE, 'head'), (HEAD, 'c' * 40, 'base')):
            with self.subTest(message):
                code, report = self.check(value, head, base)
                self.assertEqual((code, report['allowed_verdicts']), (1, ['needs clarification']))
                self.assertIn('belongs to another run', report['problems'][0])
        self.assertEqual(self.check('not json')[0], 2)
        self.assertEqual(self.check([])[0], 2)

    def test_a_ledger_with_a_part_missing_is_not_a_clean_review(self):
        clean = ledger([], [])
        self.assertEqual(self.check(clean)[1]['allowed_verdicts'], ['ready to merge'])
        for name in ('raw', 'issues'):
            for change in ('missing', None, {}, '', 0, 'none', False):
                with self.subTest(name=name, change=change):
                    value = copy.deepcopy(clean)
                    if change == 'missing':
                        del value[name]
                    else:
                        value[name] = change
                    code, report = self.check(value)
                    self.assertEqual((code, report['consistent'], report['allowed_verdicts']),
                                     (1, False, ['needs clarification']))
                    self.assertTrue(any(f'"{name}" must be a list' in problem for problem in report['problems']), report['problems'])
                    # No claims can be drawn from it either: that would read as "nothing to refute".
                    code, text = self.run_script('claims', '--ledger', self.write('ledger.json', value), '--for', 'codex',
                                                 '--output', str(self.dir / 'out.json'))
                    self.assertEqual(code, 2, text)
                    self.assertIn(f'"{name}"', text)
        for change in ({'reviews': None}, {'reviews': []}, {'raw': ['C1']}, {'issues': [None]}):
            with self.subTest(change):
                code, report = self.check({**clean, **change})
                self.assertEqual((code, report['allowed_verdicts']), (1, ['needs clarification']))
        value = {name: clean[name] for name in ('head', 'base', 'reviews')}
        self.assertEqual(self.check(value)[1]['allowed_verdicts'], ['needs clarification'])

    def test_a_range_that_is_no_longer_valid_rules_out_ready_to_merge(self):
        def check(value, *flags):
            return self.run_script('check', '--ledger', self.write('ledger.json', value), '--head', HEAD, '--base', BASE, *flags)
        clean = ledger([], [])
        code, report = check(clean)
        self.assertEqual((code, report['range_valid'], report['allowed_verdicts']), (0, True, ['ready to merge']))
        # The ledger itself is in order, so the counts still stand; only the verdict changes.
        code, report = check(clean, '--range-invalid')
        self.assertEqual((code, report['consistent'], report['range_valid'], report['allowed_verdicts']),
                         (0, True, False, ['needs clarification']))
        found = ledger([raw('C1', 'claude', 'F-001')], [issue('F-001')])
        self.assertEqual(check(found, '--range-invalid')[1]['allowed_verdicts'], ['needs clarification'])
        # What was confirmed in the reviewed commits still blocks.
        blocked = ledger([raw('C1', 'claude', 'F-001')], [issue('F-001', priority='must fix')])
        code, report = check(blocked, '--range-invalid')
        self.assertEqual((report['range_valid'], report['allowed_verdicts']), (False, ['merge after fixes', 'needs a redesign']))


if __name__ == '__main__':
    unittest.main()
