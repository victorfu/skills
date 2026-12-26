"""Offline host adapters feed the same frozen plan, result and ledger pipeline."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

from test_review_ledger import HEAD, BASE, issue

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skills/cross-review/scripts'))
import review_plan as planner
import review_ledger as ledger


def spec(host='codex', n=2):
    return dict(host=host, head=HEAD, base=BASE, risks=['payments'], reason='Changes refund calculation',
                lenses=[dict(lens=lens, trigger='Refunds changed', scope=['refund.py'], criterion='Trace empty orders',
                             required=True) for lens in ('tests', 'compatibility', 'privacy', 'retry')[:n]])


def plan(host='codex', mode='deep', n=2):
    return planner.make_plan(planner.parse(['29', '--mode', mode]), spec(host, n))


def results(p):
    return [dict(plan_id=planner.plan_id(p), reviewer_id=a['id'], source=a['source'], head=HEAD, base=BASE, status='complete',
                 checked={path: 'Traced caller and empty orders' for path in a['scope']},
                 findings=[], test_gaps=[], residual_risks=[], not_checked=[]) for a in p['assignments']]


def check(p, answers):
    return ledger.reconcile(planner.seed(p, answers), HEAD, BASE, plan=p)


class PlannerTests(unittest.TestCase):
    def test_invocation(self):
        url = 'https://github.com/victorfu/skills/pull/29'
        for pr in ('29', url):
            self.assertEqual(planner.parse([pr, '相容 性', '--deep', '先後', '--output', 'full', '--', '--flag']),
                             dict(pr=pr, focus=['相容 性', '先後', '--flag'], mode='deep', output='full'))
        self.assertEqual(planner.parse(['著重錯誤']), dict(pr=None, focus=['著重錯誤'], mode='auto', output='summary'))
        self.assertIsNone(planner.parse([])['pr'])
        for args in ('--deep --mode standard', '--mode', '--output bad', '--x', '-x', '--output full --output github'):
            with self.assertRaises(ValueError):
                planner.parse(args.split())

    def test_auto_and_batches(self):
        for risks in (['payments'], ['cross-module'], ['contract'], ['permissions']):
            p = planner.make_plan(planner.parse([]), dict(spec(), risks=risks))
            self.assertEqual(p['effective_mode'], 'deep')
        for risks in ([], ['docs']):
            self.assertEqual(planner.make_plan(planner.parse([]), dict(spec(n=0), risks=risks))['effective_mode'], 'standard')
        for host in ('claude', 'codex'):
            p = plan(host, 'exhaustive', 4)
            self.assertEqual(p['effective_mode'], 'exhaustive')
            batches = planner.batches(p, 2)
            self.assertEqual(batches[0], ['C-general', 'X-general'])
            self.assertEqual(sum(map(len, batches)), 5 if host == 'claude' else 6)
            self.assertEqual(check(p, results(p))['coverage']['completed'], 6)
        with self.assertRaises(ValueError):
            plan(n=1)

    def test_clean_and_missing(self):
        for host in ('claude', 'codex'):
            for mode, n in [('standard', 0), ('deep', 2)]:
                p = plan(host, mode, n)
                answers = results(p)
                self.assertEqual(check(p, answers)['allowed_verdicts'], ['ready to merge'])
                for status in ('partial', 'failed', 'skipped'):
                    answers[-1].update(status=status, reason='timeout')
                    self.assertEqual(check(p, answers)['allowed_verdicts'], ['needs clarification'])
                self.assertEqual(check(p, answers[:-1])['coverage']['missing'][0]['status'], 'absent')
                data = planner.seed(p, results(p))
                self.assertFalse(ledger.reconcile(data, HEAD, BASE)['consistent'])
                for key in ('results', 'plan_id', 'version'):
                    broken = data.copy()
                    del broken[key]
                    self.assertFalse(ledger.reconcile(broken, HEAD, BASE, plan=p)['consistent'])

    def test_reject_false_completion(self):
        p = plan()
        for change in [dict(plan_id='old'), dict(head=BASE), dict(base=HEAD), dict(source='claude'), dict(reviewer_id='unknown'),
                       dict(checked={}), dict(checked={'refund.py': ''}), dict(findings=[{}]), dict(test_gaps=None),
                       dict(not_checked=['refund.py']), dict(status='unknown')]:
            answers = results(p)
            answers[-1].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                planner.seed(p, answers)
        with self.assertRaises(ValueError):
            planner.seed(p, results(p) * 2)

    def test_retry(self):
        p = plan()
        answers = results(p)
        retry = dict(answers[-1], attempt=2)
        answers[-1].update(status='failed', reason='timeout')
        self.assertEqual(check(p, answers + [retry])['coverage']['completed'], 4)
        retry.update(status='failed', reason='timeout again')
        self.assertEqual(check(p, answers + [retry])['allowed_verdicts'], ['needs clarification'])
        with self.assertRaises(ValueError):
            planner.seed(p, answers + [retry, retry])

    def test_same_side_and_formats(self):
        p = plan()
        answers = results(p)
        for answer in answers[2:]:
            answer['findings'] = [dict(key='empty', severity='high', confidence='low', introduced='yes')]
            answer['test_gaps'] = ['F-001']
        data = planner.seed(p, answers[::-1])
        self.assertEqual(data['raw'], planner.seed(p, answers)['raw'])
        for raw in data['raw']:
            raw['issue'] = 'F-001'
        data['issues'] = [issue('F-001', priority='must fix')]
        self.assertEqual(len(ledger.blind_claims(data, 'claude')), 1)
        self.assertEqual(ledger.blind_claims(data, 'codex'), [])
        data['results'][0].update(status='partial', reason='timeout')
        report = ledger.reconcile(data, HEAD, BASE, plan=p)
        self.assertTrue(report['consistent'], report)
        self.assertEqual(report['counts']['overlapping'], 0)
        self.assertEqual(report['allowed_verdicts'], ['merge after fixes', 'needs a redesign'])
        for fmt in planner.OUTPUTS:
            view = planner.view(report, data, fmt)
            self.assertEqual(view['counts'], report['counts'])
            self.assertEqual(view['allowed_verdicts'], report['allowed_verdicts'])
            self.assertEqual(view['test_gaps'], ['F-001'])
            self.assertTrue(view['missing'])
        for change in (dict(reviewer_id='fake'), dict(lens='fake'), dict(source='claude')):
            broken = deepcopy(data)
            broken['raw'][0].update(change)
            self.assertFalse(ledger.reconcile(broken, HEAD, BASE, plan=p)['consistent'])

    def test_optional_loss_and_retry_provenance(self):
        request = spec()
        request['lenses'][-1]['required'] = False
        p = planner.make_plan(planner.parse(['--deep']), request)
        answers = results(p)[:-1]
        report = check(p, answers)
        self.assertEqual(report['allowed_verdicts'], ['ready to merge'])
        self.assertEqual(len(report['coverage']['optional_missing']), 1)
        answers[-1]['findings'] = [dict(key='division', severity='high', confidence='medium', introduced='yes')]
        retry = dict(answers[-1], attempt=2)
        answers[-1].update(status='partial', reason='interrupted')
        self.assertEqual(len(planner.seed(p, answers + [retry])['raw']), 1)
        with self.assertRaises(ValueError):
            planner.seed(p, answers + [dict(retry, checked={'other': 'wrong file'})])
        changed = deepcopy(p)
        changed['assignments'][2]['criterion'] = 'Different contract'
        with self.assertRaises(ValueError):
            planner.seed(changed, answers)

    def test_github_is_a_projection_of_trusted_fields_only(self):
        p = plan()
        answers = results(p)
        unsafe = '@person [link](https://a) <img> /Users/me SECRET'
        answers[-1].update(test_gaps=[unsafe], residual_risks=[unsafe], status='failed', reason=unsafe)
        data = planner.seed(p, answers)
        report = ledger.reconcile(data, HEAD, BASE, plan=p)
        draft = planner.view(report, data, 'github')
        self.assertEqual(draft['other_gaps'], 1)
        self.assertNotIn('SECRET', json.dumps(draft))
        self.assertNotIn('X-2', json.dumps(draft))
        self.assertEqual(draft['allowed_verdicts'], ['needs clarification'])

    def test_recovery_keeps_attempt_history_without_stale_unread_scope(self):
        p = plan('claude')
        answers = results(p)
        retry = dict(answers[2], attempt=2)
        answers[2].update(status='partial', reason='toolkit interrupted', checked={}, not_checked=['refund.py'],
                          residual_risks=['Windows CI pending'])
        data = planner.seed(p, [retry] + answers)
        report = ledger.reconcile(data, HEAD, BASE, plan=p)
        full = planner.view(report, data, 'full')
        self.assertEqual(full['residual_risks'], ['Windows CI pending'])
        self.assertEqual(full['reviewers'][2]['retry_reason'], 'toolkit interrupted')

    def test_identical_requests_are_separate_runs(self):
        first, second = plan(), plan()
        with self.assertRaises(ValueError):
            planner.seed(first, results(second))

    def test_no_plan_cannot_masquerade_as_legacy(self):
        p = plan()
        empty = planner.seed(p, results(p))
        for key in ('version', 'results', 'plan_id'):
            del empty[key]
        self.assertFalse(ledger.reconcile(empty, HEAD, BASE, plan=p)['consistent'])
        self.assertTrue(ledger.reconcile(empty, HEAD, BASE)['consistent'])  # historical input

    def test_neutral_claim_text(self):
        p = plan()
        answers = results(p)
        answers[2]['findings'] = [dict(key='empty', severity='high', confidence='low', introduced='yes')]
        data = planner.seed(p, answers)
        data['raw'][0]['issue'] = 'F-001'
        for leak in ('reviewer_id=X-1', 'Lens: tests', 'Codex reported this', 'confidence: low'):
            data['issues'] = [issue('F-001', claim=leak)]
            with self.assertRaises(ValueError):
                ledger.blind_claims(data, 'claude')
