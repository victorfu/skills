"""Offline host adapters feed the same frozen plan, result and ledger pipeline."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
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

    def test_local_targets(self):
        for target in ('14472b84', 'HEAD', 'HEAD~2', 'HEAD^2', 'e58aa739..14472b84'):
            self.assertEqual(planner.parse(['--deep', target, '--output', 'full', '測試']),
                             dict(local=target, pr=None, mode='deep', output='full', focus=['測試']))
        self.assertEqual(planner.parse(['12345678'])['pr'], '12345678')
        self.assertEqual(planner.parse(['--commit', '12345678'])['local'], '12345678')
        self.assertEqual(planner.parse(['--', '14472b84'])['focus'], ['14472b84'])
        for args in ('--commit', '--commit -x', '--commit main', 'HEAD..', 'HEAD...HEAD', 'HEAD 29',
                     '29 --commit HEAD', '--commit HEAD --commit HEAD', 'HEAD..HEAD;echo'):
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

    def test_scope_evidence(self):
        for host in planner.SIDES:
            p = plan(host)
            answers = results(p)
            for value in ('未檢查（逾時）', 'not checked due to timeout', 'Skipped: timeout', '無法驗證：缺少檔案',
                          ' NOT   reviewed   BECAUSE access failed.', 'Skipped (timeout)', '未確認，因為沒有權限',
                          'ＳＫＩＰＰＥＤ：timeout', 'ok', 'done', 'N/A', 'not checked', 'skipped', '未檢查', '未確認', '無法驗證',
                          '  ', None, 42, ' ＯＫ！ ', ' Not   CHECKED... ', 'Ｎ／Ａ。', '尚未检查', 'No findings', '---'):
                answers[-1]['checked']['refund.py'] = value
                with self.subTest(host=host, value=value), self.assertRaisesRegex(ValueError, r'[CX]-2.*refund\.py'):
                    check(p, answers)
            for value in ('Traced refund.py:42 to checkout.py:115 and verified duplicate refunds are rejected.',
                          '"Skipped: timeout" is returned by refund.py when the timer expires.',
                          '確認空值會回傳 N/A，呼叫端在顯示前有處理。', '  Verified null returns OK. Windows not checked.  '):
                answers[-1]['checked']['refund.py'] = value
                report = check(p, answers)
                self.assertEqual(report['allowed_verdicts'], ['ready to merge'])
                self.assertEqual(report['coverage']['reviewers'][-1]['checked']['refund.py'], value)
            answers[0]['checked']['whole diff'] = 'Done!'
            with self.subTest(host=host), self.assertRaisesRegex(ValueError, 'C-general.*whole diff'):
                check(p, answers)

    def test_reason_only_across_assignments(self):
        p = plan()
        p['assignments'][-1]['scope'] = ['null handling', 'refund.py']
        answers = results(p)
        checked = answers[-1]['checked']
        checked['null handling'] = 'Verified null returns OK. Windows not checked.'
        checked['refund.py'] = 'Verified refund.py returns "Skipped: timeout" on expiry.'
        report = check(p, answers)
        self.assertEqual(report['allowed_verdicts'], ['ready to merge'])
        self.assertEqual(report['coverage']['reviewers'][-1]['checked'], checked.copy())
        answers[1]['checked']['whole diff'] = 'Skipped: timeout'
        with self.assertRaisesRegex(ValueError, 'X-general.*whole diff'):
            planner.seed(p, answers)
        answers[1] = results(p)[1]
        checked['refund.py'] = '未檢查（逾時）'
        with self.assertRaisesRegex(ValueError, 'X-2.*refund.py'):
            planner.seed(p, answers)
        p['assignments'][-1]['required'] = False
        answers = results(p)
        answers[-1]['checked']['refund.py'] = '未檢查（逾時）'
        with self.assertRaisesRegex(ValueError, 'X-2.*refund.py'):
            planner.seed(p, answers)
        del answers[-1]['checked']['refund.py']
        answers[-1].update(status='partial', reason='逾時', not_checked=['refund.py'])
        report = check(p, answers)
        self.assertEqual(report['allowed_verdicts'], ['ready to merge'])
        self.assertEqual(report['coverage']['optional_missing'][0]['reason'], '逾時')

    def test_incomplete_scope_and_retry(self):
        p = plan()
        p['assignments'][-1]['scope'].append('checkout.py')
        answers = results(p)
        last = answers[-1]
        last['checked']['refund.py'] = 'N/A'
        last['findings'] = [dict(key='empty', severity='high', confidence='high', introduced='yes')]
        with self.assertRaisesRegex(ValueError, 'X-2.*refund.py'):
            planner.seed(p, answers)
        retry = deepcopy(dict(last, attempt=2))
        del last['checked']['refund.py']
        last.update(status='partial', not_checked=['refund.py'], reason='Missing evidence')
        with self.assertRaisesRegex(ValueError, 'X-2.*refund.py'):
            planner.seed(p, answers + [retry])
        for attempts in (answers, answers + [dict(last, attempt=2)]):
            data = planner.seed(p, attempts)
            self.assertEqual(len(data['raw']), 1)
            data['raw'][0]['issue'] = 'F-001'
            for priority, allowed in [('should fix', ['needs clarification']),
                                      ('must fix', ['merge after fixes', 'needs a redesign'])]:
                data['issues'] = [issue('F-001', priority=priority)]
                report = ledger.reconcile(data, HEAD, BASE, plan=p)
                self.assertTrue(report['consistent'], report)
                self.assertEqual(report['allowed_verdicts'], allowed)
                self.assertEqual(report['coverage']['completed'], 3)
                self.assertEqual(report['coverage']['missing'][0]['checked'], last['checked'])
        retry['checked']['refund.py'] = 'Traced empty orders to the division'
        data = planner.seed(p, answers + [retry])
        data['raw'][0]['issue'] = 'F-001'
        data['issues'] = [issue('F-001', final='refuted', priority=None)]
        report = ledger.reconcile(data, HEAD, BASE, plan=p)
        self.assertEqual(report['allowed_verdicts'], ['ready to merge'])
        self.assertEqual(report['coverage']['completed'], 4)
        self.assertEqual(report['coverage']['reviewers'][-1]['attempts'], 2)
        self.assertEqual(report['counts']['codex'], 1)
        p['assignments'][-1]['required'] = False
        answers = results(p)
        answers[-1].update(status='partial', reason='No evidence', checked={}, not_checked=['refund.py'])
        report = check(p, answers)
        self.assertEqual(report['allowed_verdicts'], ['ready to merge'])
        self.assertEqual(report['coverage']['optional_missing'][0]['id'], 'X-2')

    def test_blind_fields_both_directions(self):
        for host, side in [('claude', 'codex'), ('codex', 'claude')]:
            p = plan(host)
            p['assignments'][-1]['lens'] = '退款 契約'
            answers = results(p)
            answers[-1]['findings'] = [dict(key='empty', severity='high', confidence='high', introduced='yes')]
            data = planner.seed(p, answers)
            data['raw'][0]['issue'] = 'F-001'
            for field in ('claim', 'failure_scenario', 'location'):
                for leak in ('X1 found a refund failure', 'C1 reported a bug', 'X1 指出退款錯誤', 'C1發現錯誤',
                             'Codex reported this', 'Claude 指出', 'reviewer_id=X-1', 'Lens: tests', 'confidence: low',
                             '退款（Reviewer：Claude）', '由ｘ１：指出', 'C-general', '來自X-general', 'C-1', 'X-2',
                             'Lens：退款 契約', 'c12 IDENTIFIED this', 'source=codex', '"model":"claude-x"', 'raw_id=C1', 'plan_id=abc'):
                    value = '退款 檔案.py:7 (' + leak + ')' if field == 'location' else leak
                    data['issues'] = [issue('F-001', **{field: value})]
                    with self.subTest(side=side, field=field, leak=leak), self.assertRaisesRegex(
                            ValueError, f'F-001.*{field}'):
                        ledger.blind_claims(data, side)
                for value in ('When model=legacy, refunds fail.', 'model=yolo26', 'confidence=0.25', 'source=database',
                              'lens=wide', '{"model":"legacy","source":"database","confidence":0.25,"lens":"wide"}',
                              'Cell C1 contains X1', 'src/model.py:7', 'lens=testsuite', '退款 X1/C1.py:7-12', '@@ -7,2 +8,3 @@ Codex CLI'):
                    data['issues'] = [issue('F-001', **{field: value})]
                    with self.subTest(side=side, field=field, value=value):
                        self.assertEqual(ledger.blind_claims(data, side)[0][field], value)

    def test_planned_cli_validation(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)

        def run(script, *args, code=0):
            done = subprocess.run([sys.executable, script, *args, '--plan', 'plan.json'], cwd=folder,
                                  capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(done.returncode, code, done.stderr)
            if code == 2:
                self.assertFalse(done.stdout)
                return done.stderr
            return json.loads(done.stdout)

        def seed(code=0):
            (folder / 'results.json').write_text(json.dumps(answers), encoding='utf-8')
            return run(planner.__file__, 'seed', '--results', 'results.json', code=code)

        def save():
            (folder / 'ledger.json').write_text(json.dumps(data), encoding='utf-8')

        p = plan()
        (folder / 'plan.json').write_text(json.dumps(p), encoding='utf-8')
        answers = results(p)
        args = ('check', '--ledger', 'ledger.json', '--head', HEAD, '--base', BASE)
        for invalid in ('not checked', 'not checked due to timeout'):
            answers[-1]['checked']['refund.py'] = invalid
            self.assertRegex(seed(2), 'X-2.*refund.py')
        answers[-1]['findings'] = [dict(key='empty', severity='high', confidence='high', introduced='yes')]
        self.assertRegex(seed(2), 'X-2.*refund.py')
        retry = deepcopy(dict(answers[-1], attempt=2))
        answers[-1].update(status='partial', reason='timeout', checked={}, not_checked=['refund.py'])

        def mapped():
            data = seed()
            self.assertEqual([r['key'] for r in data['raw']], ['empty'])
            data['raw'][0]['issue'] = 'F-001'
            data['issues'] = [issue('F-001', final='refuted', priority=None)]
            return data

        data = mapped()
        save()
        report = run(ledger.__file__, *args)
        self.assertEqual(report['allowed_verdicts'], ['needs clarification'])
        self.assertEqual((report['coverage']['completed'], report['coverage']['required']), (3, 4))
        self.assertEqual(report['counts']['codex'], 1)
        data['issues'] = [issue('F-001', priority='must fix')]
        save()
        report = run(ledger.__file__, *args)
        self.assertEqual(report['blocking'], ['F-001'])
        self.assertEqual(report['coverage']['missing'][0]['reason'], 'timeout')
        self.assertNotIn('ready to merge', report['allowed_verdicts'])
        answers.append(retry)
        self.assertRegex(seed(2), 'X-2.*refund.py')
        retry['checked']['refund.py'] = 'Verified empty orders return zero'
        data = mapped()
        save()
        report = run(ledger.__file__, *args)
        self.assertEqual(report['coverage']['completed'], 4)
        self.assertEqual(report['allowed_verdicts'], ['ready to merge'])
        data['issues'] = [issue('F-001', priority='must fix')]
        save()
        report = run(ledger.__file__, *args)
        self.assertEqual(report['allowed_verdicts'], ['merge after fixes', 'needs a redesign'])
        answers = results(p)
        data = seed()
        for invalid in ('ok', '無法驗證：缺少檔案'):
            data['results'][-1]['checked']['refund.py'] = invalid
            save()
            report = run(ledger.__file__, *args, code=1)
            self.assertFalse(report['consistent'])
            self.assertEqual(report['allowed_verdicts'], ['needs clarification'])

        for side in planner.SIDES:
            answers = results(p)
            other = next(a for a in answers if a['source'] != side)
            other['findings'] = [dict(key=k, severity='high', confidence='high', introduced='yes') for k in ('a', 'b')]
            data = seed()
            for i, raw in enumerate(data['raw'], 1):
                raw['issue'] = f'F-00{i}'
                data['issues'].append(issue(raw['issue']))
            save()
            output = folder / 'out.json'
            export = ('claims', '--ledger', 'ledger.json', '--for', side, '--output', str(output))
            self.assertEqual(run(ledger.__file__, *export)['claims'], ['F-001', 'F-002'])
            data['issues'][1]['claim'] = 'Codex reported model=legacy fails'
            save()
            error = run(ledger.__file__, *export, code=2)
            self.assertRegex(error, 'F-002.*claim')
            self.assertNotIn('model=legacy', error)
            self.assertFalse(output.exists())
            data['issues'][1].update(location='退款 設定.py:7-9', claim='When model=legacy, refunds fail.',
                                     failure_scenario='{"confidence":0.25,"lens":"wide"}')
            save()
            run(ledger.__file__, *export)
            self.assertEqual(json.loads(output.read_text(encoding='utf-8')),
                             [{k: row[k] for k in ('id', 'severity', 'location', 'claim', 'failure_scenario')}
                              for row in data['issues']])
