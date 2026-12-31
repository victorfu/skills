"""Offline QA packaging and output contract tests."""
from collections import Counter
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

import build
import yaml

SKILL = build.ROOT / 'skills/qa'
CHECK = SKILL / 'scripts/check.py'
QA_TESTS = build.ROOT / 'tests/qa'
STATUSES = ('PASS', 'FAIL', 'BLOCKED', 'UNTESTED', 'N/A')
BASH = None if os.name == 'nt' else shutil.which('bash')


def template(name):
    return (SKILL / 'templates' / name).read_text(encoding='utf-8')


class Run:
    """A run directory built from the shipped JSON templates. Valid until a test changes it."""

    def __init__(self, root):
        self.root = root
        self.coverage = json.loads(template('coverage.json'))
        self.issues = json.loads(template('issues.json'))
        self.coverage['run_id'] = self.issues['run_id'] = 'run-7f3a'
        self.raw = {}
        self.report = None
        self.env = None
        self.argument = None
        self.after = None  # runs once the three files are on disk

    @property
    def s1(self):
        return self.coverage['scenarios'][0]

    @property
    def s2(self):
        return self.coverage['scenarios'][1]

    @property
    def issue(self):
        return self.issues['issues'][0]

    def file(self, name, data=b'fixture'):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return name

    def confirm(self):
        """Turn the sample candidate into a confirmed defect, which completes the run."""
        self.s2['status'] = 'FAIL'
        self.coverage['run_status'] = 'COMPLETE'
        self.issue.update(verification='CONFIRMED', evidence=[self.file('screenshots/a.png')])
        self.issue['attempts'][1]['result'] = 'observed'

    def empty(self, state):
        """A preflight that failed before any browser ran."""
        self.coverage.update(scenarios=[], stop_reason='Missing CLI', run_status=state)
        self.coverage['environment']['cli_version'] = None
        self.coverage['budget'].update(used_actions=0, used_seconds=0)
        self.issues['issues'] = []

    def markdown(self, link=lambda name: f'[proof]({name})'):
        cases, issues = self.coverage['scenarios'], self.issues['issues']
        counts = Counter(case['status'] for case in cases)
        done = counts['PASS'] + counts['FAIL']
        total = done + counts['BLOCKED'] + counts['UNTESTED']
        lines = [f'# QA · {self.coverage["run_id"]}', '', f'{self.coverage["run_status"]} — summary', '',
                 ' · '.join(f'{status} {counts[status]}' for status in STATUSES)
                 + f' · conclusive {f"{done}/{total}" if total else "N/A"} · [Ledger](coverage.json)', '',
                 '| ID | Feature and case | Expected and source | Observed | Status and reason | Issue IDs | Evidence |',
                 '| --- | --- | --- | --- | --- | --- | --- |']
        for case in cases:
            lines.append(f'| {case["id"]} | {case["feature"]}: {case["case"]} | {case["expected"]} | '
                         f'{case["actual"]} | {case["status"]} — {case["reason"]} | '
                         f'{" ".join(case["issue_ids"])} | {" ".join(map(link, case["evidence"]))} |')
        for issue in issues:
            lines += ['', f'### {issue["id"]} · {issue["verification"]} · {issue["title"]}', '',
                      ' '.join(map(link, issue['evidence']))]
        return '\n'.join(lines) + '\n'

    def check(self):
        for name, value in (('coverage.json', self.coverage), ('issues.json', self.issues)):
            (self.root / name).write_text(self.raw.get(name, json.dumps(value, ensure_ascii=False)),
                                          encoding='utf-8')
        if self.report is None:
            try:
                self.report = self.markdown()
            except (TypeError, KeyError, AttributeError):
                # The JSON is malformed on purpose. The checker stops there, before the report.
                self.report = ''
        if isinstance(self.report, bytes):
            (self.root / 'report.md').write_bytes(self.report)
        elif self.report is not False:
            (self.root / 'report.md').write_text(self.report, encoding='utf-8')
        if self.after:
            self.after(self)
        # The timeout turns a checker that waits on a pipe into a failure instead of a hang.
        return subprocess.run([sys.executable, CHECK, self.argument or self.root], cwd=self.root.parent,
                              capture_output=True, text=True, env=self.env, timeout=30)


class CheckerTests(unittest.TestCase):
    def new(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve() / 'run'
        root.mkdir()
        return Run(root)

    def accept(self, change=None):
        run = self.new()
        if change:
            change(run)
        result = run.check()
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def reject(self, error, change):
        """Each case starts from a fresh valid run, so one failure cannot hide another."""
        run = self.new()
        change(run)
        result = run.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertTrue(result.stderr.startswith('Invalid QA output: '), result.stderr)
        self.assertNotIn('Traceback', result.stderr)
        self.assertIn(error, result.stderr)

    def cases(self, table):
        for error, change in table:
            with self.subTest(error=error):
                self.reject(error, change)

    def test_summary_and_denominator(self):
        self.assertEqual(self.accept(), {
            'counts': {'PASS': 1, 'FAIL': 0, 'BLOCKED': 1, 'UNTESTED': 0, 'N/A': 0},
            'conclusive': '1/2', 'issues': {'UNVERIFIED': 1},
            'unreferenced_files': 0, 'unreferenced_sample': []})

        def more(run):
            run.coverage['scenarios'] += [dict(run.s1, id='S3', status='UNTESTED'),
                                          dict(run.s1, id='S4', status='N/A')]
        self.assertEqual(self.accept(more)['conclusive'], '1/3')
        summary = self.accept(Run.confirm)
        self.assertEqual((summary['conclusive'], summary['issues']), ('2/2', {'CONFIRMED': 1}))

    def test_top_level_fields(self):
        def cover(**values):
            return lambda run: run.coverage.update(values)

        def budget(**values):
            return lambda run: run.coverage['budget'].update(values)
        self.cases([
            ('schema_version must be "1.0"', cover(schema_version='2.0')),
            ('schema_version must be "1.0"', lambda run: run.issues.update(schema_version=1.0)),
            ('coverage.json run_id must be a non-blank string', cover(run_id=' ')),
            ('coverage.json run_id must be a non-blank string', cover(run_id=7)),
            ('run_id differs between files', lambda run: run.issues.update(run_id='other')),
            ('is the template sample', lambda run: (run.coverage.update(run_id='sample-01'),
                                                    run.issues.update(run_id='sample-01'))),
            ('coverage.json mode must be one of Exploratory, Targeted', cover(mode=None)),
            ('coverage.json mode must be one of', cover(mode='探索')),
            ('coverage.json target must be a non-blank string', cover(target=None)),
            ('coverage.json stop_reason must be a non-blank string', cover(stop_reason=' ')),
            ('coverage.json stop_reason must be a non-blank string', cover(stop_reason=[0])),
            ('scope must be an object', cover(scope=None)),
            ('scope lacks origins, role', cover(scope={'includes': [], 'exclusions': []})),
            ('coverage.json lacks budget, scope', lambda run: [run.coverage.pop(k) for k in ('budget', 'scope')]),
            ('issues.json lacks issues', lambda run: run.issues.pop('issues')),
            ('budget must be an object', cover(budget=[])),
            ('budget lacks estimated', lambda run: run.coverage['budget'].pop('estimated')),
            ('budget used_actions must be a number of zero or more', budget(used_actions=-5)),
            ('budget used_seconds must be a number of zero or more', budget(used_seconds='lots')),
            ('budget actions must be a number of zero or more', budget(actions=True)),
            ('budget seconds must be a number of zero or more', budget(seconds=None)),
            ('budget used_actions must be a number of zero or more', budget(used_actions=float('inf'))),
            ('budget estimated must be true or false', budget(estimated='maybe')),
            ('environment must be an object', cover(environment='no cli_version recorded')),
            ('environment lacks cli_version', cover(environment={'os': 'macOS', 'browser': None})),
            ('environment cli_version must be a non-blank string or null', 
             cover(environment={'os': None, 'browser': None, 'cli_version': ''})),
            ('started_at must be an ISO 8601 time with a timezone', cover(started_at='tomorrow')),
            ('started_at must be an ISO 8601 time with a timezone', cover(started_at='2026-01-01T10:00:00')),
            ('ended_at must be a non-blank string', cover(ended_at=None)),
            ('ended_at is earlier than started_at', cover(ended_at='2026-01-01T09:00:00+00:00')),
            ('scenario list must be an array', cover(scenarios={})),
            ('issue list must be an array', lambda run: run.issues.update(issues=None)),
        ])

    def test_unreadable_input_names_the_file(self):
        def raw(name, text):
            return lambda run: run.raw.update({name: text})
        self.cases([
            ('coverage.json is not valid JSON at line 1 column 1', raw('coverage.json', '')),
            ('issues.json is not valid JSON at line 1 column 13', raw('issues.json', '{"issues": [')),
            ('coverage.json is not valid JSON: a number is too long',
             raw('coverage.json', '{"n": ' + '9' * 5000 + '}')),
            ('coverage.json must hold a JSON object', raw('coverage.json', '[]')),
            ('issues.json must hold a JSON object', raw('issues.json', 'null')),
            ('coverage.json repeats the key run_status',
             raw('coverage.json', '{"run_status": "COMPLETE", "run_status": "PARTIAL"}')),
            ('coverage.json is not valid JSON', raw('coverage.json', '[' * 100000)),
        ])
        for arguments, code, message in (([], 2, 'Usage'), ([self.new().root / 'absent'], 2, 'not a directory'),
                                         ([''], 2, 'not a directory'), (['a', 'b'], 2, 'Usage'), (['--help'], 2, 'Usage'),
                                         ([self.new().root], 1, 'coverage.json cannot be read')):
            with self.subTest(message=message):
                result = subprocess.run([sys.executable, CHECK, *arguments], capture_output=True, text=True)
                self.assertEqual(result.returncode, code)
                self.assertIn(message, result.stderr)
                self.assertNotIn('Traceback', result.stderr)

    def test_scenarios(self):
        def s1(**values):
            return lambda run: run.s1.update(values)
        self.cases([
            ('scenario S1 status must be one of PASS, FAIL, BLOCKED, UNTESTED, N/A', s1(status='SKIPPED')),
            ('scenario S1 status must be one of', s1(status='pass')),
            ('scenario S1 status must be one of', s1(status=['PASS'])),
            ('scenario S1 reason must be a non-blank string', s1(reason='')),
            ('scenario S1 reason must be a non-blank string', s1(reason=' ')),
            ('scenario S1 reason must be a non-blank string', s1(reason=True)),
            ('scenario S1 feature must be a non-blank string', s1(feature='')),
            ('scenario S1 case must be a non-blank string', s1(case=None)),
            ('scenario S1 expected must be a non-blank string', s1(expected=' ')),
            ('scenario S1 expectation_source must be a non-blank string', s1(expectation_source='')),
            ('scenario S1 is PASS without an observed result', s1(actual='')),
            ('scenario S1 is PASS without an observed result', s1(actual=None)),
            ('scenario S1 actual must be a string or null', s1(actual=1)),
            ('scenario S1 lacks feature', lambda run: run.s1.pop('feature')),
            ('scenario ID must start with a letter or digit', s1(id='S 1')),
            ('scenario ID must start with a letter or digit', s1(id='')),
            ('scenario ID must start with a letter or digit', lambda run: run.s1.pop('id')),
            ('scenario entries must be objects', lambda run: run.coverage['scenarios'].append('S9')),
            ('duplicate scenario ID S1', lambda run: run.coverage['scenarios'].append(dict(run.s1))),
            ('I1 is both a scenario ID and an issue ID', s1(id='I1')),
            ('scenario S1 issue_ids must be an array of non-blank strings', s1(issue_ids='I1')),
            ('scenario S1 issue_ids must be an array of non-blank strings', s1(issue_ids=[['I1']])),
            ('scenario S1 issue_ids repeats a value', s1(issue_ids=['I1', 'I1'])),
            ('scenario S1 links unknown issue I9', s1(issue_ids=['I9'])),
            ('issue I1 does not link back to scenario S1', s1(issue_ids=['I1'])),
            ('scenario S1 evidence must be an array of non-blank strings', s1(evidence=[5])),
            ('scenario S1 evidence must be an array of non-blank strings', s1(evidence=None)),
        ])

    def test_issues(self):
        def issue(**values):
            return lambda run: run.issue.update(values)

        def attempt(number, **values):
            return lambda run: run.issue['attempts'][number].update(values)
        table = [(f'issue I1 {name} must be a non-blank string', issue(**{name: blank}))
                 for name in ('title', 'category', 'impact', 'expected', 'expectation_source', 'actual')
                 for blank in ('', ' ', None)]
        self.cases(table + [
            ('issue I1 severity must be one of critical, high, medium, low', issue(severity='urgent')),
            ('issue I1 verification must be one of CONFIRMED, UNVERIFIED, REJECTED', issue(verification='MAYBE')),
            ('issue I1 scenario_ids is empty', issue(scenario_ids=[])),
            ('issue I1 scenario_ids must be an array of non-blank strings', issue(scenario_ids='S2')),
            ('issue I1 links unknown scenario S9', issue(scenario_ids=['S2', 'S9'])),
            ('issue I1 does not link back to scenario S2', issue(scenario_ids=['S1'])),
            ('scenario S1 does not link back to issue I1', issue(scenario_ids=['S2', 'S1'])),
            ('issue I1 steps is empty', issue(steps=[])),
            ('issue I1 steps must be an array of non-blank strings', issue(steps=[''])),
            ('issue I1 preconditions must be an array of non-blank strings', issue(preconditions=None)),
            ('issue I1 limitations must be an array of non-blank strings', issue(limitations='none')),
            ('issue I1 lacks attempts', lambda run: run.issue.pop('attempts')),
            ('issue I1 lacks counterevidence', lambda run: run.issue.pop('counterevidence')),
            ('issue I1 records no attempt', issue(attempts=[])),
            ('issue I1 records no attempt', issue(attempts={'session': 'initial'})),
            ('issue I1 attempt 1 must be an object', issue(attempts=['observed'])),
            ('issue I1 attempt 1 lacks note', lambda run: run.issue['attempts'][0].pop('note')),
            ('issue I1 attempt 2 note must be a non-blank string', attempt(1, note=None)),
            ('issue I1 attempt 2 result must be one of observed, absent, inconclusive', attempt(1, result='reproduced')),
            ('issue I1 attempt 1 result must be one of', attempt(0, result=['observed'])),
            ('one "initial" session followed by "fresh" sessions', attempt(0, session='fresh')),
            ('one "initial" session followed by "fresh" sessions', attempt(0, session='first')),
            ('one "initial" session followed by "fresh" sessions', attempt(1, session='initial')),
            ('one "initial" session followed by "fresh" sessions', attempt(1, session='replay')),
            ('issue I1 counterevidence must be a string or null', issue(counterevidence=5)),
            ('duplicate issue ID I1', lambda run: run.issues['issues'].append(dict(run.issue))),
            ('scenario S2 links an UNVERIFIED issue and must be BLOCKED',
             lambda run: run.s2.update(status='UNTESTED')),
        ])

    def test_verification(self):
        def confirmed(change):
            return lambda run: (run.confirm(), change(run))

        def observed_twice_but_rejected(run):
            run.issue['attempts'][1]['result'] = 'observed'
            run.issue.update(verification='REJECTED', counterevidence='looked fine')
            run.s2['status'] = 'PASS'
            run.coverage['run_status'] = 'COMPLETE'
        self.cases([
            ('scenario S2: FAIL needs a linked CONFIRMED issue', lambda run: run.s2.update(status='FAIL')),
            ('a CONFIRMED issue needs FAIL', confirmed(lambda run: run.s2.update(status='BLOCKED'))),
            ('a CONFIRMED issue needs FAIL', confirmed(lambda run: run.s2.update(status='PASS'))),
            ('issue I1 is CONFIRMED without evidence', confirmed(lambda run: run.issue.update(evidence=[]))),
            ('CONFIRMED without "observed" in both the initial and a fresh session',
             confirmed(lambda run: run.issue['attempts'][0].update(result='absent'))),
            ('CONFIRMED without "observed" in both the initial and a fresh session',
             confirmed(lambda run: run.issue['attempts'][1].update(result='inconclusive'))),
            ('CONFIRMED without "observed" in both the initial and a fresh session',
             confirmed(lambda run: run.issue['attempts'].pop())),
            ('scenario S2 is FAIL without an observed result', confirmed(lambda run: run.s2.update(actual=' '))),
            ('issue I1 steps is empty', confirmed(lambda run: run.issue.update(steps=[]))),
            ('issue I1 is REJECTED although "observed" in the initial and a fresh session', observed_twice_but_rejected),
            ('issue I1 is REJECTED without counterevidence', lambda run: run.issue.update(verification='REJECTED')),
            ('issue I1 is REJECTED without counterevidence',
             lambda run: run.issue.update(verification='REJECTED', counterevidence=' ')),
        ])
        self.assertEqual(self.accept(lambda run: run.issue.update(
            verification='REJECTED', counterevidence='The requirement names Unavailable'))['issues'],
            {'REJECTED': 1})

    def test_run_status_follows_the_counts(self):
        def state(value):
            return lambda run: run.coverage.update(run_status=value)

        def inapplicable(value):
            return lambda run: (run.empty(value), run.coverage.update(scenarios=[dict(run_s1, status='N/A')]))
        run_s1 = Run(Path()).s1
        self.cases([
            ('run_status COMPLETE does not fit 1 conclusive of 2 scenarios, which is PARTIAL', state('COMPLETE')),
            ('run_status BLOCKED does not fit 1 conclusive of 2 scenarios, which is PARTIAL', state('BLOCKED')),
            ('run_status PARTIAL does not fit 2 conclusive of 2 scenarios, which is COMPLETE',
             lambda run: (run.confirm(), run.coverage.update(run_status='PARTIAL'))),
            ('run_status PARTIAL does not fit 0 conclusive of 2 scenarios, which is BLOCKED',
             lambda run: run.s1.update(status='UNTESTED')),
            ('run_status COMPLETE does not fit 0 conclusive of 0 scenarios, which is BLOCKED',
             lambda run: run.empty('COMPLETE')),
            ('run_status PARTIAL does not fit 0 conclusive of 0 scenarios, which is BLOCKED',
             lambda run: run.empty('PARTIAL')),
            ('run_status COMPLETE does not fit 0 conclusive of 0 scenarios, which is BLOCKED', inapplicable('COMPLETE')),
            ('coverage.json run_status must be one of COMPLETE, PARTIAL, BLOCKED', state('DONE')),
            ('PASS or FAIL results need environment cli_version',
             lambda run: run.coverage['environment'].update(cli_version=None)),
            ('PASS or FAIL results need budget used_actions above zero',
             lambda run: run.coverage['budget'].update(used_actions=0)),
        ])
        self.assertEqual(self.accept(lambda run: run.empty('BLOCKED'))['conclusive'], 'N/A')
        self.assertEqual(self.accept(inapplicable('BLOCKED'))['counts']['N/A'], 1)

        def exhausted(run):
            run.coverage.update(stop_reason='Action limit')
            run.s2.update(status='UNTESTED', issue_ids=[], reason='Action limit')
            run.issues['issues'] = []
        self.assertEqual(self.accept(exhausted)['conclusive'], '1/2')

    def test_evidence_paths(self):
        def evidence(name, prepare=None):
            def change(run):
                run.confirm()
                if prepare:
                    prepare(run)
                run.issue['evidence'] = [name]
            return change
        where = 'issue I1 evidence must be a relative path under screenshots, videos, traces'
        self.cases([
            ('evidence screenshots/missing.png is missing, empty or outside', evidence('screenshots/missing.png')),
            ('evidence screenshots/empty.png is missing, empty or outside',
             evidence('screenshots/empty.png', lambda run: run.file('screenshots/empty.png', b''))),
            ('evidence screenshots/folder is missing, empty or outside',
             evidence('screenshots/folder', lambda run: run.file('screenshots/folder/a.png'))),
            (where, evidence('screenshots/../issues.json')),
            (where, evidence('/etc/hosts')),
            (where, evidence('report.md')),
            (where, evidence('screenshots')),
            (where, evidence('screenshots//a.png')),
            (where, evidence('downloads/a.png', lambda run: run.file('downloads/a.png'))),
            (where, evidence('screenshots\\a.png')),
            (where, evidence('screenshots/C:a.png')),
        ])

    @unittest.skipIf(os.name == 'nt', 'symlinks need privileges on Windows')
    def test_evidence_cannot_escape_through_a_link(self):
        outside = tempfile.NamedTemporaryFile(suffix='.png')
        self.addCleanup(outside.close)
        outside.write(b'outside')
        outside.flush()

        def change(run):
            run.confirm()
            (run.root / 'screenshots/link.png').symlink_to(outside.name)
            run.issue['evidence'] = ['screenshots/link.png']
        self.reject('evidence screenshots/link.png is missing, empty or outside', change)

        for name in ('coverage.json', 'issues.json', 'report.md'):
            def moved(run, name=name):
                # A valid file outside the run, reached through a link, must not be read.
                (run.root / name).rename(run.root.parent / name)
                (run.root / name).symlink_to(run.root.parent / name)

            def pipe(run, name=name):
                (run.root / name).unlink()
                os.mkfifo(run.root / name)
            for swap in (moved, pipe):
                with self.subTest(name=name, swap=swap.__name__):
                    self.reject(f'{name} must be a regular file in the run directory',
                                lambda run, swap=swap: setattr(run, 'after', swap))

        def loop(run):
            run.confirm()
            (run.root / 'screenshots/loop.png').symlink_to('loop.png')
            run.issue['evidence'] = ['screenshots/loop.png']
        self.reject('evidence screenshots/loop.png is missing, empty or outside', loop)
        summary = self.accept(lambda run: (run.root / 'elsewhere').symlink_to(tempfile.gettempdir()))
        self.assertEqual(summary['unreferenced_sample'], ['elsewhere/'])

    def test_report_must_agree_with_the_json(self):
        def report(change):
            return lambda run: setattr(run, 'report', change(run.markdown()))

        def swap(old, new):
            def change(text):
                self.assertEqual(text.count(old), 1, old)
                return text.replace(old, new)
            return report(change)
        row = next(line for line in Run(Path()).markdown().splitlines() if line.startswith('| S2 '))
        after = 'report.md coverage line must state the conclusive fraction 1/2 after the counts'
        self.cases([
            ('report.md summary line must start with the run status PARTIAL', swap('PARTIAL —', 'COMPLETE —')),
            ('report.md summary line must start with the run status PARTIAL',
             swap('PARTIAL — summary', 'Every check passed. Not PARTIAL.')),
            ('report.md summary line must start with the run status BLOCKED',
             lambda run: (run.empty('BLOCKED'), setattr(run, 'report', run.markdown().replace(
                 'BLOCKED — summary', 'PARTIAL — summary\n\n| S1 | a | b | c | BLOCKED | | |')))),
            ('report.md coverage line must state "PASS 1"', swap('PASS 1', 'PASS 2')),
            ('report.md coverage line must state "PASS 1"',
             report(lambda text: text.replace('PASS 1', 'PASS 9').replace('— summary', '— summary, PASS 1'))),
            ('report.md coverage line must state "BLOCKED 1"', swap('BLOCKED 1', 'BLOCKED 0')),
            ('report.md needs a coverage line', swap('N/A 0', 'N/A none')),
            ('report.md coverage line must state "PASS 1"',
             report(lambda text: text + '\nPASS 2 FAIL 0 BLOCKED 1 UNTESTED 0 N/A 0 1/2\n')),
            ('report.md coverage line must state "PASS 1"', swap('PASS 1', 'PASS ' + '9' * 5000)),
            (after, swap('conclusive 1/2', 'conclusive 2/2')),
            (after, report(lambda text: text.replace('conclusive 1/2', 'conclusive 2/2') + '\nSeen on 1/2 visits.\n')),
            ('report.md coverage line must state the conclusive fraction N/A after the counts',
             lambda run: (run.empty('BLOCKED'), setattr(run, 'report', run.markdown().replace(
                 'conclusive N/A', 'conclusive 5/5')))),
            ('report.md table row S9 shows a scenario status but is not in coverage.json',
             swap(row, row + '\n| S9 | x | y | z | FAIL — broken | I9 | |')),
            ('report.md table row S9 shows a scenario status but is not in coverage.json',
             report(lambda text: text + '\n| ID | F | E | O | Status |\n| --- | --- | --- | --- | --- |\n| S9 | a | b | c | `FAIL` |\n')),
            ('report.md table row S1 shows a scenario status but is not in coverage.json',
             lambda run: (run.empty('BLOCKED'), setattr(run, 'report', run.markdown()
                          + '\n| ID | F | E | O | S |\n| - | - | - | - | - |\n| S1 | a | b | c | PASS — works |\n'))),
            ('report.md has no coverage table row for S2', swap(row, '<!--\n' + row + '\n-->')),
            ('report.md has no coverage table row for S2', swap(row, '\n    ' + row + '\n')),
            ('report.md table row S9 shows a scenario status but is not in coverage.json',
             report(lambda text: text + '\nID | F | E | O | S\n--- | --- | --- | --- | ---\nS9 | a | b | c | FAIL\n')),
            (after, swap('conclusive 1/2 · ', '')),
            ('report.md heading presents I2 as an issue that issues.json lacks',
             report(lambda text: text + '\n### I2: CONFIRMED\n')),
            ('report.md heading presents BUG-3 as an issue that issues.json lacks',
             report(lambda text: text + '\n### **BUG-3** — REJECTED — gone\n')),
            ('report.md has no coverage table row for S2', swap(row, '```\n' + row + '\n```')),
            ('report.md heading presents I2 as an issue that issues.json lacks',
             report(lambda text: text + '\n### I2 · CONFIRMED · Payment lost\n')),
            ('report.md heading presents I2 as an issue that issues.json lacks',
             report(lambda text: text + '\n## **I2** · `REJECTED`\n')),
            ('report.md does not mention the run ID run-7f3a', swap('run-7f3a', 'xrun-7f3a')),
            ('report.md is not UTF-8', lambda run: setattr(run, 'report', b'\xff\xfe broken')),
            ('report.md must be a regular file in the run directory',
             lambda run: (setattr(run, 'report', False), (run.root / 'report.md').mkdir())),
            ('report.md row S2 must begin its fifth cell with the status BLOCKED',
             swap('| BLOCKED — ', '| PASS — ')),
            ('report.md row S2 must begin its fifth cell with the status BLOCKED',
             swap('| BLOCKED — ', '| not BLOCKED — ')),
            ('report.md row S1 must begin its fifth cell with the status PASS', swap('| PASS — ', '| PASSED — ')),
            ('report.md table row S20 shows a scenario status but is not in coverage.json', swap('| S2 |', '| S20 |')),
            ('report.md has no coverage table row for S2', swap(row, 'S2 is BLOCKED')),
            ('report.md has more than one table row for S2', swap(row, row + '\n' + row)),
            ('report.md heading for I1 must read "I1 · UNVERIFIED"', swap('I1 · UNVERIFIED', 'I1 · REJECTED')),
            ('report.md needs exactly one heading that starts with the issue ID I1',
             swap('### I1 · UNVERIFIED', 'I1 was UNVERIFIED')),
            ('report.md heading presents I10 as an issue that issues.json lacks', swap('### I1 ·', '### I10 ·')),
            ('report.md needs exactly one heading that starts with the issue ID I1',
             report(lambda text: text + '\n### I1 · REJECTED · Again\n')),
            ('report.md does not mention the run ID run-7f3a', swap('run-7f3a', 'run-7f3a-old')),
            ('report.md still holds the template placeholder {run_status}',
             report(lambda text: text + '\n{run_status}\n')),
            ('report.md still holds the template placeholder', report(lambda text: template('report.md'))),
            ('report.md is missing', lambda run: setattr(run, 'report', False)),
        ])

    def test_honest_reports_are_accepted(self):
        def report(change):
            return lambda run: setattr(run, 'report', change(run.markdown()))

        def swap(*pairs):
            def change(text):
                for old, new in pairs:
                    self.assertEqual(text.count(old), 1, old)
                    text = text.replace(old, new)
                return text
            return report(change)
        # Chinese text touching the fixed tokens, bold tokens and a byte order mark.
        self.accept(swap(('PARTIAL — summary', '**PARTIAL**（部分完成）'), ('conclusive 1/2', '有結論的比例1/2有結論'),
                         ('| BLOCKED — ', '| **BLOCKED**：'), ('### I1 · UNVERIFIED · ', '### **I1**｜UNVERIFIED｜')))
        self.accept(report(lambda text: ('\ufeff' + text.replace('\n', '\r\n')).encode('utf-8')))
        # Words that look like structure inside titles, reasons and cells.
        self.accept(lambda run: (run.s1.update(feature='A \\| B', reason='PASS 1 of 1, was BLOCKED before'),
                                 run.issue.update(title='REJECTED payment shows CONFIRMED (1/2 visits)')))
        # A token the page really showed is quoted in the JSON too, so it is no leftover placeholder.
        self.accept(lambda run: run.issue.update(title='Greeting shows a raw {title} token'))
        self.accept(report(lambda text: text + ''.join(f'\n## {head}\n' for head in (
            'REJECTED', '已確認 CONFIRMED', '1 CONFIRMED defect', '3. CONFIRMED', 'Issues: CONFIRMED',
            'Confirmed (CONFIRMED)', 'Not CONFIRMED', 'UNCONFIRMED notes'))))
        # Stray and escaped backticks, tokens in code, a restated tally and a token quoted from the page.
        self.accept(lambda run: (run.s1.update(reason='Typed ` in Alias'), run.s2.update(reason='Typed \\` again')))
        self.accept(swap(('PARTIAL — summary', 'PARTIAL — the ` key failed'), ('| S1 |', '| `S1` |'),
                         ('| PASS — ', '| `PASS` — '), ('### I1 · UNVERIFIED', '### `I1` · `UNVERIFIED`')))
        self.accept(report(lambda text: text + '\n| PASS | FAIL | BLOCKED | UNTESTED | N/A |\n| --- | --- | --- | --- | --- |\n'
                                               '| 1 | 0 | 1 | 0 | 0 |\n\n| Issue | Severity | Category | Seen | Workaround |\n'
                                               '| --- | --- | --- | --- | --- |\n| I1 | low | content | 2 | N/A |\n'))
        self.accept(lambda run: run.s1.update(id='S1_'))
        self.reject('scenario ID must start with a letter or digit', lambda run: run.s1.update(id='_S1'))
        # Rows without a leading pipe, a restated tally without the fraction, and quotations that
        # look like fences or comments but are code spans.
        self.accept(report(lambda text: text.replace('\n| S', '\nS') + '\nAgain: PASS 1, FAIL 0, BLOCKED 1, UNTESTED 0, N/A 0.\n'))
        self.accept(report(lambda text: text.replace(
            'PARTIAL — summary', 'PARTIAL — summary\n\n```x``` is how the page wrote it.') + '\n```\nlog\n```\n'))
        self.accept(lambda run: (run.s1.update(reason='Page shows `<!--`'), run.s2.update(reason='and `-->` later')))
        self.accept(report(lambda text: text + '\nSee `x`. Checker exit 0: PASS 1, FAIL 0, BLOCKED 1, UNTESTED 0, '
                                               'N/A 0, conclusive 1/2. The page showed `{n} results`.\n'))

    def test_report_links(self):
        def add(extra):
            return lambda run: setattr(run, 'report', run.markdown() + '\n' + extra + '\n')

        def linked(style):
            return lambda run: (run.confirm(), setattr(run, 'report', run.markdown(style)))
        outside = 'could load something from outside the run directory at line '
        for remote in ('![shot](https://example.test/a.png)', '<img src="https://example.test/a.png">',
                       '<img src=//example.test/a.png>', '![shot](//example.test/a.png)',
                       '![shot][r]\n\n[r]: https://example.test/a.png',
                       '![shot](<HTTPS://example.test/a b.png> "t")', '[![s](https://example.test/a.png)](coverage.json)',
                       '<video poster=https://example.test/p.png></video>',
                       '<link rel="stylesheet" href="https://example.test/s.css">',
                       '> ![shot][r]\n>\n> [r]: https://example.test/a.png',
                       '![shot](https://example.test/a(b(c(d))).png)',
                       '<img src="coverage.json" srcset="https://example.test/a.png 1x">',
                       '<img srcset="coverage.json 1x, //example.test/a.png 2x" src="coverage.json">',
                       '<img src="coverage.json" alt="A > B" srcset="https://example.test/a.png 1x">',
                       '> ![shot][r]\n>\n> [r]:\n> https://example.test/a.png',
                       '![a [b [c]]](https://example.test/a.png)',
                       '| a | b | c |\n| --- | --- | --- |\n| ` | ![s](https://example.test/a.png) | ` |',
                       '> ```\n\n![s](https://example.test/a.png)',
                       '> ```\n> quoted\n\n![s](https://example.test/a.png)\n\n> ```',
                       '<!-- note\n\n-->![s](https://example.test/a.png)<!-- -->',
                       '![status][logo]\n\n- [logo]: https://example.test/pixel',
                       '![shot](coverage.json)\n\na. [shot]: https://example.test/p',
                       '![shot](coverage.json)\n\n#. [shot]:\n   &#104;ttps://example.test/p',
                       '![x](< //example.test/p>)', '![x](<\t//example.test/p>)', '![x](\u00a0//example.test/p)',
                       '![x](coverage.json#\x7f)\n\n[x]: https://example.test/p',
                       '![A  shot](coverage.json)\n\n- [a SHOT]: https://example.test/p',
                       '[x](<screenshots/a style=url(//example.test/p)>',
                       '![x](coverage.json "a\\")\n\n[x]: https://example.test/p',
                       '![x](coverage.json "a ` b") `\n\n[x]: https://example.test/p',
                       '| ![x](coverage.json "a|b") |\n| --- |\n\n[x]: https://example.test/p',
                       '`<script>`\n\n> <img\n> src="https://example.test/p">',
                       '> <img\n> src="https&#9;://example.test/p">', '[x](<img src=//example.test/p>', '[x](<style>@import "//example.test/p"</style>',
                       '<p style=\'background-image:image-set("https://example.test/p" 1x)\'>x</p>',
                       '<div style="background: u\\72l(https://example.test/p)">x</div>', '<img/src=//example.test/p>',
                       '> <img\n> src="https://example.test/p">', '> <video\n> poster="https://example.test/p"></video>',
                       '> ![a\\]](\n> https&colon;//example.test/p)', '![<span title="]">a</span>](https://example.test/p)',
                       '<p style="background:url(https://example.test/p)">x</p>', '<style>p{}</style>',
                       '![shot][local]\n\n[local]: coverage.json', '![shot](/etc/hosts)', 'The page shows ![ as text.',
                       '> ![logo](\n> https://example.test/pixel)', '- ![logo](\n  <https://example.test/pixel>)',
                       '> > ![logo](\n> >    //example.test/pixel "t")', '![logo][r]\n\n> [r]:\n> https://example.test/p',
                       '`![shot](https://example.test/a.png)`', '```\n<img src="https://example.test/a.png">\n```',
                       '~~~text\n![s](https://example.test/a.png)\n~~~', '    ![s](https://example.test/a.png)',
                       '![s](&#104;ttps://example.test/a.png)', '![s](https\\://example.test/a.png)',
                       '<img src="&#x2f;&#x2f;example.test/a.png">',
                       '![status][^logo]\n\n[^logo]: https://example.test/pixel',
                       '![logo]\n\n1. [logo]:\n   //example.test/pixel', '![a [b]][]\n\n  - [a [b]]: https://example.test/p', '![x](%2F%2Fexample.test/a.png)'):
            with self.subTest(remote=remote):
                self.reject(outside, add(remote))
        last = len((Run(Path()).markdown() + '\n').splitlines())
        self.reject(f'at line {last + 1}, {last + 3}.', add('<img src=x>\n\n![x]'))
        for ending in ('\n', '\r\n', '\r'):
            with self.subTest(ending=ending):
                self.reject(outside, lambda run: setattr(run, 'report', (
                    run.markdown() + f'\n> <img{ending}> src="https://example.test/p">\n').encode()))
                self.accept(lambda run: setattr(run, 'report', run.markdown().replace('\n', ending).encode()))
        for inert in ('- > ## Comparing `` and `\n  > The page showed `[Retry](missing)`.',
                      'Comparing `` and `\n---\nThe page showed `[Retry](missing)`.',
                      '> ## Comparing `\n> The page showed `[Retry](missing)`.',
                      '## Comparing `` and `\nThe page showed `[Retry](missing)`.',
                      '- a ` tick\n- then `[Retry](missing)`', '`code [Retry](missing)\nover lines`',
                      'Console showed `Map<string, number>`, sent by <qa@example.test> on `<iPhone 15>`.',
                      'Shown when a <b> or `x <y>` holds, query a=1. <https://example.test/?a=1>',
                      '![shot](coverage.json)\n\nObserved [shot]: unavailable.',
                      'Press `<button>`, then <br> and <https://example.test/>, with 3 < 5 and a<=b.',
                      '- [d]: https://example.test/doc\n  See [docs][d].', '[r]: file:///etc/hosts',
                      '![a shot](coverage.json "title") and ![](<coverage.json>) and `![x](coverage.json)`',
                      'The page loads its logo from https://example.test/a.png in an `img` tag.',
                      'Seen once.[^1]\n\n[^1]: https://example.test/docs explains it.',
                      'See [docs]: https://example.test/ for more, and [docs](https://example.test/).',
                      '[Save](<coverage.json>)',
                      '[a [b [c]]](https://example.test/) and [![s](coverage.json)](https://example.test/)',
                      '[site](https://example.test/) and <a href="https://example.test/">site</a>',
                      'The target was https://example.test/elvis and <https://example.test/>.',
                      'Ratio 3:2, time 10:30, see [Ledger](coverage.json#top).'):
            with self.subTest(inert=inert):
                self.accept(add(inert))
        broken = 'report.md link screenshots/none.png is missing, empty or outside'
        defined = 'reads as a link definition (quote such text in a code span), and its target screenshots/none.png'
        self.cases([
            (broken, add('[shot](screenshots/none.png)')),
            (broken, add('[shot](screenshots/none.png "title")')),
            (broken, add("[shot](<screenshots/none.png> 'title')")),
            (defined, add('[shot][1]\n\n[1]: screenshots/none.png')),
            (outside, add('<img src="screenshots/none.png">')),
            (broken, add('[shot](./screenshots/none.png#top)')),
            ('report.md link screenshots/no ne.png is missing', add('[shot](<screenshots/no ne.png>)')),
            ('report.md link ../outside.md is missing, empty or outside', add('[up](../outside.md)')),
            ('report.md does not link screenshots/a.png', linked(lambda name: name)),
            ('report.md does not link screenshots/a.png', linked(lambda name: f'`[proof]({name})`')),
            ('report.md does not link screenshots/a.png', linked(lambda name: f'file {name}.deleted was removed')),
            (broken, add('<a href="screenshots/none.png">shot</a>')),
            (broken, add('[![s](coverage.json)](screenshots/none.png)')),
            (broken, add('[proof [1]](screenshots/none.png)')),
            (outside, add('<img src=screenshots/none.png>')),
            (outside, add("<IMG alt='x' SRC = 'screenshots/none.png'>")),
            (defined, add('   [1]: <screenshots/none.png> "title"')),
            ('reads as a link definition (quote such text in a code span), and its target Failed is missing',
             add('[error]: Failed')),
            (broken, add('[`shot`](screenshots/none.png)')),
            (broken, add('[a shot\nover two lines](screenshots/none.png)')),
            (defined, add('[see][link]\n\n[link]:\n  screenshots/none.png "First line\n  second line"')),
            (broken, add('`a` [shot](screenshots/none.png) `b`')),
            (broken, add('``a`` [shot](screenshots/none.png) \\`b`')),
            ('report.md link ../outside.md is missing, empty or outside',
             lambda run: ((run.root.parent / 'outside.md').write_text('real'), add('[up](../outside.md)')(run))),
            (broken, add('- step\n\n    [shot](screenshots/none.png)')),
            (broken, add('[shot](screenshots/none.png)\n\n[^1]: note')),
        ])
        for extra in ('[target](http://127.0.0.1:3000/) [mail](mailto:qa@example.invalid) [top](#coverage)',
                      'Page text `[x](foo)` stays inert.', '```\n[x](foo)\n```', '~~~\n[x](foo)\n~~~',
                      '- step\n\n  ```\n  [x](foo)\n  ```', '<!-- [x](foo) -->',
                      'Quoted markup:\n\n    [x](foo)\n\n\t[y](bar)',
                      'Popup said \\[click here\\](foo)', 'Popup said \\[click here](foo)', 'Typed &lt;img src="x" onerror=alert(1)&gt; in Alias',
                      'Seen once.[^1]\n\n[^1]: Observed during replay', '[error]: Failed to load resource',
                      '> ```html\n> <a href="/delete">Delete</a>\n> ```'):
            with self.subTest(extra=extra):
                self.accept(add(extra))
        hidden = 'report.md does not link screenshots/a.png with an inline image or a link that has text'
        for style in (lambda name: f'[proof][1]\n\n[1]: {name}', lambda name: f'[proof]: {name}',
                      lambda name: f'<a href="{name}"></a>',
                      lambda name: f'[]({name})', lambda name: f'[ ]({name} "title")',
                      lambda name: f'[x]: coverage.json "[proof]({name})"',
                      lambda name: f'[x]:\n  coverage.json "[proof]({name})"',
                      lambda name: f'[x]:\n  coverage.json "First line\n  [proof]({name})"',
                      lambda name: f'[x]: coverage.json "First \\"line\\"\n  [proof]({name})"',
                      lambda name: f'Output\n---\n    [proof]({name})',
                      lambda name: f'## Output\n  \t[proof]({name})', lambda name: f'- ```text\n  [proof]({name})\n  ```',
                      lambda name: f'`code\n[proof]({name})\nmore`', lambda name: f'`[proof]({name})`'):
            with self.subTest(style=style('x')):
                self.reject(hidden, linked(style))
        for style in (lambda name: f'[![shot]({name})]({name})', lambda name: f'[proof [1]]({name})',
                      lambda name: f'![]({name})', lambda name: f'[`{name}`]({name})',
                      lambda name: f'[\\[proof\\]]({name})', lambda name: f'[the proof\nof it]({name})',
                      lambda name: f'A stray <!-- marker, then [proof]({name})', lambda name: f'[proof]( {name} (title) )',
                      lambda name: f'[Screen for issue\n#123]({name})', lambda name: f'[Screen for step\n2. Retry]({name})',
                      lambda name: f'[proof]({name} "title")', lambda name: f'[proof](<{name}>)',
                      ):
            with self.subTest(style=style('x')):
                self.accept(linked(style))

        def odd_name(style):
            def change(run):
                run.confirm()
                run.issue['evidence'] = [run.file('screenshots/步驟 (1).png')]
                run.report = run.markdown(style)
            return change
        self.accept(odd_name(lambda name: f'[proof]({quote(name)})'))
        self.accept(odd_name(lambda name: f'[proof](<{name}>)'))

        def balanced(run):
            run.confirm()
            run.issue['evidence'] = [run.file('screenshots/a(1).png')]
        self.accept(balanced)
        self.accept(lambda run: (balanced(run), setattr(run, 'report', run.markdown(
            lambda name: f'[proof]({name.replace("(", chr(92) + "(").replace(")", chr(92) + ")")})'))))

    def test_checker_failures_are_not_data_errors(self):
        """Exit 2 when the checker cannot run, and never a traceback for an odd character."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        alone = Path(temp.name) / 'check.py'
        shutil.copy(CHECK, alone)
        result = subprocess.run([sys.executable, alone, self.new().root], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('cannot read its templates', result.stderr)

    def test_structure_cannot_be_hidden_or_shifted(self):
        def report(change):
            return lambda run: setattr(run, 'report', change(run.markdown()))

        def swap(old, new):
            def change(text):
                self.assertEqual(text.count(old), 1, old)
                return text.replace(old, new)
            return report(change)
        lines = Run(Path()).markdown().splitlines()
        s1 = next(line for line in lines if line.startswith('| S1 '))
        rogue = '| S9 | a | b | c | FAIL |'
        unknown = 'report.md table row S9 shows a scenario status but is not in coverage.json'
        self.cases([
            ('shows a scenario status but is not in coverage.json', swap(s1, '|| S1 | f | e | FAIL | PASS — r | |')),
            ('report.md row S1 must begin its fifth cell with the status PASS', swap(s1, '| S1 | a | b | PASS | fine | | |')),
            ('report.md row S1 must begin its fifth cell with the status PASS', swap(s1, '| S1 | PASS |')),
            ('report.md needs exactly one heading that starts with the issue ID I1', swap('### I1 ·', '<!--\n### I1 ·')),
            (unknown, report(lambda text: text + '\n```\nlog\n```\n\n' + rogue + '\n')),
            (unknown, report(lambda text: text + '\n~~~~\n```\n~~~\n~~~~\n\n' + rogue + '\n')),
            (unknown, report(lambda text: text + '\n<!-- note -->\n' + rogue + '\n')),
            (unknown, report(lambda text: text + '\n- item\n\n    ' + rogue + '\n')),
            (unknown, report(lambda text: text + '\n- item\n\nAfter the list.\n\n    quoted\n\n' + rogue + '\n')),
            ('report.md summary line must start with the run status PARTIAL',
             swap('PARTIAL — summary', 'Everything passed.\n\nPARTIAL — summary')),
            ('report.md row S1 must begin its fifth cell with the status PASS', swap(s1, '| S1 | a | b | c |')),
            (unknown, report(lambda text: text + '\nA paragraph\n    ' + rogue + '\n')),
            (unknown, report(lambda text: text + '\nThe source leaks <!-- TODO\n\n' + rogue + '\n')),
            ('report.md has more than one table row for S1', swap(s1, s1 + '\n| S1 | a | b | c | FAIL | | |\n---')),
            (unknown, swap(s1, s1 + '\n' + rogue + '\n---')),
            ('report.md table row S1 has more cells than its header', swap(s1, s1 + ' extra |')),
            ('report.md needs exactly one heading that starts with the issue ID I1 and its verification',
             report(lambda text: text + '\nI1 · CONFIRMED · Reproduced\n---\n')),
            ('report.md needs exactly one heading that starts with the issue ID I1 and its verification',
             report(lambda text: text + '\nI1 · CONFIRMED\nreproduced\n===\n')),
            ('report.md heading presents I9 as an issue that issues.json lacks',
             report(lambda text: text + '\nI9 · CONFIRMED · Ghost\n---\n')),
            ('report.md needs exactly one heading that starts with the issue ID I1 and its verification',
             report(lambda text: text + '\nI1 · CONFIRMED · Search | Banner\n---\n')),
            ('report.md needs exactly one heading that starts with the issue ID I1 and its verification',
             report(lambda text: text + '\nI1 · CONFIRMED · A | B | C | D | E\n---\n')),
            ('report.md needs exactly one heading that starts with the issue ID I1 and its verification',
             report(lambda text: text + '\n### [I1](issues.json) · CONFIRMED · Banner\n')),
            ('report.md needs exactly one heading that starts with the issue ID I1 and its verification',
             report(lambda text: text + '\n### [I1][issue] · CONFIRMED · Banner\n\n[issue]: issues.json\n')),
            ('report.md needs exactly one heading that starts with the issue ID I1 and its verification',
             report(lambda text: text + '\n### [I1](issues.json "details (1)") · CONFIRMED · Banner\n')),
            ('report.md needs exactly one heading that starts with the issue ID I1 and its verification',
             report(lambda text: text + '\n### [I1] · CONFIRMED · Banner\n\n[I1]: issues.json\n')),
            ('report.md has more than one table row for S1',
             report(lambda text: text + '\n| [S1](coverage.json) | a | b | c | [FAIL](issues.json) |\n')),
            (unknown, report(lambda text: text + '\n| [S9][x] | a | b | c | [FAIL](issues.json) |\n\n[x]: issues.json\n')),
            ('report.md needs exactly one heading that starts with the issue ID I1 and its verification',
             report(lambda text: text + '\n### [I1](issues.json#foo((a)) "details") · CONFIRMED · Banner\n')),
            ('report.md needs exactly one heading that starts with the issue ID I1 and its verification',
             report(lambda text: text + '\n### [I&#49;](issues.json) · CONFIRMED · Banner\n')),
            ('report.md has more than one table row for S1',
             report(lambda text: text + '\n| [S&#49;](coverage.json) | a | b | c | [FA&#73;L](issues.json) |\n')),
            ('report.md row S1 must begin its fifth cell with the status PASS',
             swap(s1, '| S1 | a | b | [result](coverage.json "note| FAIL |") | PASS |')),
            (unknown, report(lambda text: text + '\n- item\n\n  ~~~\n  quoted\n      ~~~\n  ~~~\n\n' + rogue + '\n')),
            ('report.md row S2 must list exactly its issue IDs in the sixth cell: I1', swap('| I1 |', '| I99 |')),
            ('report.md row S2 must list exactly its issue IDs in the sixth cell: I1', swap('| I1 |', '| I1, BUG |')),
            ('report.md row S2 must list exactly its issue IDs in the sixth cell: I1', swap('| I1 |', '| I1, 404 |')),
            ('report.md row S2 must list exactly its issue IDs in the sixth cell: I1', swap('| I1 |', '| I1_ |')),
            ('report.md row S2 must list exactly its issue IDs in the sixth cell: I1', swap('| I1 |', '| |')),
            ('report.md row S2 must list exactly its issue IDs in the sixth cell: I1', swap('| I1 |', '| none |')),
            *[('report.md row S2 must list exactly its issue IDs in the sixth cell: I1', swap('| I1 |', f'| {cell} |'))
              for cell in ('`I[1](#BUG)`', '[I1](#BUG\\)', 'I[1](#BUG)', '`[I1](#BUG)`', '` [I1](#BUG) `', '[I1][BUG]', '[I1][404]', 'I1, none', 'I1 I1', '—')],
            ('report.md row S1 must list exactly its issue IDs in the sixth cell: none',
             swap(s1, s1.replace('|  |', '| I1 |', 1))),
            ('report.md row S1 must list exactly its issue IDs in the sixth cell: I2',
             lambda run: (run.confirm(), run.issues['issues'].append(dict(run.issue, id='I2', scenario_ids=['S1'])),
                          run.s1.update(issue_ids=['I2'], status='FAIL'),
                          setattr(run, 'report', run.markdown().replace('| I1 |', '| Ix |').replace('| I2 |', '| I1 |')
                                  .replace('| Ix |', '| I2 |')))),
            ('report.md table row x has more cells than its header',
             report(lambda text: text + '\nA | B\n--- | ---\nnote\nx | y | more\n')),
            ('report.md table row Fresh has more cells than its header',
             report(lambda text: text + '\nAttempt | Result\n--- | ---\nFresh | Retry | more\n')),
            ('report.md needs exactly one heading that starts with the issue ID I1',
             swap('### I1 ·', '  \t```\n<!--\n\n  \t```\n\n### I1 ·')),
            (unknown, report(lambda text: text + '\n```\n> ```\n```\n\n' + rogue + '\n\n```\n')),
            ('report.md row S1 must begin its fifth cell with the status PASS',
             swap(s1, '| S1 | a <!-- | --> | b | FAIL | PASS — ok | |')),
            ('report.md needs exactly one heading that starts with the issue ID I1',
             swap('### I1 ·', '    ```\n<!--\n\n    ```\n\n### I1 ·')),
            ('report.md heading presents BUG as an issue that issues.json lacks',
             report(lambda text: text + '\n### BUG · CONFIRMED · ghost\n')),
            ('report.md still holds the template placeholder {reason}', lambda run: run.s1.update(reason='{reason}')),
            ('report.md still holds the template placeholder {id}', report(lambda text: text + '\n`a`{id}\\`b`\n')),
        ])
        # Honest reports with the same ingredients.
        self.accept(swap('PARTIAL — summary', 'PARTIAL — summary\n\n```\nlog\n```\n\n<!-- a -->'))
        self.accept(report(lambda text: text.replace('\n| ID |', '\n<!-- a -->\n\n| ID |') + '\n<!-- b -->\n'))
        self.accept(report(lambda text: text.replace('PASS 1', '**PASS**: 1').replace('N/A 0', 'N/A：`0`')))
        for quoted in ('The page displayed `Name | Type | Date | Owner | PASS`.',
                       '1. Open search\n   - Select all\n\n   After reload:\n    ~~~text\n    [Retry](missing)\n    ~~~',
                       '1. Read the message\n\n   After reload:\n    ~~~text\n    [Retry](missing)\n    ~~~',
                       '1. Read the message\n   after reload.\n    ~~~text\n    - ~~~\n    [Retry](missing)\n    ~~~',
                       '- step\n\n  - nested\n\n    ```\n    [Retry](missing)\n    ```\n\nAfter the list.',
                       '1. Read the message\n   after reload.\n    ~~~text\n    [Retry](missing)\n    ~~~',
                       'Output\n===\n    [Retry](missing)',
                       '## Output\n  \t[Retry](missing)', '- ```text\n  [Retry](missing)\n  ```',
                       'Attempt | Result\n--- | ---\nFresh | Retry\n\nA | B | C', 'A closing paragraph.\n\n---\n\nMore text\n===', '```\n~~~\n' + rogue + '\n```', '```\n```python\n' + rogue + '\n```',
                       'Log:\n\n    ' + rogue + '\n    ' + rogue,
                       '| a | b | c | d | FAIL |\n|---|---|---|---|---|\n| 1 | 0 | 0 | 0 | 0 |'):
            with self.subTest(quoted=quoted):
                self.accept(report(lambda text: text + '\n' + quoted + '\n'))
        def renamed(run):
            run.issue['id'] = 'I1_'
            run.s2['issue_ids'] = ['I1_']
        self.accept(renamed)

        def plainly_named(run):
            run.issue['id'] = 'none'
            run.s2['issue_ids'] = ['none']
        self.accept(plainly_named)
        for cell in ('[I1](issues.json)', '[I1](issues%2Ejson)', '`I1`', '[`I1`](issues.json)', '**I1**'):
            self.accept(swap('| I1 |', f'| {cell} |'))
        self.accept(swap(s1, s1.replace('|  |', '| — |', 1)))
        self.accept(swap('| I1 |', '| **I1**, |'))
        self.accept(report(lambda text: text + '\n#### I1 步驟\n\n| Attempt | Result |\n| :-- | --: |\n| 1 | observed |\n'))

    def test_documented_values_are_accepted(self):
        def optional(run):
            run.coverage['scenarios'].append(dict(run.s1, id='S3', status='UNTESTED', actual=None))
            run.issue.update(preconditions=[], limitations=[], title='標題含中文',
                             steps=['Click Next', 'Click Next', 'Click Save'])
            run.coverage['scope'].update(includes=[], exclusions=[], role=None)
            run.coverage['environment'].update(os=None, browser=None)
            run.coverage.update(started_at='2026-01-01T10:00:00.123456+08:00', ended_at='2026-01-01T10:00:00.5+08:00')
        self.assertEqual(self.accept(optional)['conclusive'], '1/3')
        self.accept(lambda run: (run.empty('BLOCKED'), run.coverage['environment'].update(os=None, browser=None)))
        self.accept(lambda run: (run.confirm(), run.issue['attempts'].append(
            {'session': 'fresh', 'result': 'absent', 'note': 'Ready'})))
        self.accept(lambda run: (run.confirm(), run.coverage['budget'].update(used_actions=1)))
        # The usual call: a relative path, with evidence that must resolve inside it.
        self.accept(lambda run: (run.confirm(), setattr(run, 'argument', run.root.name)))
        self.accept(lambda run: (run.raw.update({'coverage.json': '\ufeff' + json.dumps(run.coverage)})))

        def cover(**values):
            return lambda run: run.coverage.update(values)
        self.cases([
            ('environment cli_version must be a non-blank string or null',
             lambda run: run.coverage['environment'].update(cli_version=0.1)),
            ('environment os must be a non-blank string or null', lambda run: run.coverage['environment'].update(os=5)),
            ('scope includes must be an array of non-blank strings', lambda run: run.coverage['scope'].update(includes=5)),
            ('scope role must be a non-blank string or null', lambda run: run.coverage['scope'].update(role=[])),
            ('started_at must be an ISO 8601 time with a timezone', cover(started_at='2026-01-01 10:00:00+08:00')),
            ('started_at must be an ISO 8601 time with a timezone', cover(started_at='20260101T100000+0800')),
            ('started_at must be an ISO 8601 time with a timezone', cover(started_at='2026-13-01T10:00:00Z')),
            ('ended_at must be an ISO 8601 time with a timezone', cover(ended_at='2026-01-01T24:00:00Z')),
            ('scope exclusions must be an array of non-blank strings',
             lambda run: run.coverage['scope'].update(exclusions=None)),
            ('issue I1 evidence must be a relative path under screenshots, videos, traces',
             lambda run: (run.confirm(), run.issue.update(evidence=[run.file('screenshots/sub\\a.png')]))),
            ('scenario S1 evidence repeats a value',
             lambda run: run.s1.update(evidence=[run.file('screenshots/a.png')] * 2)),
        ])

    def test_hostile_text_does_not_stall_the_checker(self):
        # Run.check has a timeout, and the first of these once took minutes.
        for text in (' '.join('`' * size for size in range(1, 250)), '` a ' * 20000, '[a](x "' * 20000,
                     '[' * 90000, '<!-- ' * 18000, 'line\n---\n' * 10000,
                     '![x](coverage.json) Observed [x]:' + '>' * 90000, '<a ' * 30000, '![a](coverage.json)\n' * 4500,
                     '\n[' * 17000 + ''.join(f'\n![a{number}](coverage.json)' for number in range(2500))):
            with self.subTest(text=text[:12]):
                self.accept(lambda run: setattr(run, 'report', run.markdown() + '\n' + text + '\n'))

    def test_attachment_names(self):
        for name, target in (('a(1)=b.png', '<screenshots/a(1)=b.png>'), ('A&B.png', 'screenshots/A%26B.png'),
                             ('步驟 1.png', '<screenshots/步驟 1.png>'), ('步驟.png', 'screenshots/步驟.png')):
            for mark in ('!', ''):
                with self.subTest(name=name, mark=mark):
                    def attach(run):
                        run.confirm()
                        run.issue['evidence'] = [run.file(f'screenshots/{name}')]
                        run.s2['evidence'] = []
                        run.report = run.markdown(lambda _: f'{mark}[shot]({target})')
                    self.accept(attach)

    def test_template_filled_as_documented_passes(self):
        run = self.new()
        text = template('report.md')
        row = next(line for line in text.splitlines() if line.startswith('| {id} '))
        rows = [row.replace('{id}', case['id']).replace('{status}', case['status'])
                   .replace('{issue_ids}', ' '.join(case['issue_ids'])).replace('{links}', '')
                for case in run.coverage['scenarios']]
        text = text.replace(row, '\n'.join(rows))
        for verdict in ('CONFIRMED', 'REJECTED'):
            text = text.replace(f'### {{id}} · {verdict} · {{title}}', 'None.')
        text = text.replace('### {id} ·', f'### {run.issue["id"]} ·')
        for value in (run.coverage['run_id'], run.coverage['run_status'], '1', '0', '1', '0', '0', '1/2'):
            text = re.sub(r'\{(run_id|run_status|n|fraction)\}', value, text, count=1)
        run.report = re.sub(r'\{[^{}\n]+\}', 'filled in', text)
        result = run.check()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_unreferenced_files_are_counted(self):
        def change(run):
            run.confirm()
            run.issue['evidence'].append(run.file('traces/t1/trace.trace'))
            run.file('traces/t1/resources/page.bin')
            run.file('traces/t2/trace.trace')
            run.file('work/.playwright-cli/console.log', b'token=SECRET')
        summary = self.accept(change)
        self.assertEqual(summary['unreferenced_files'], 2)
        self.assertEqual(summary['unreferenced_sample'], ['traces/t2/trace.trace', 'work/.playwright-cli/console.log'])


class ContractTests(unittest.TestCase):
    def test_packages(self):
        """Both generated packages carry the skill's files, gates and working links."""
        files = build.expected_files()
        for platform in ('codex', 'claude'):
            prefix = f'dist/{platform}/skills/qa/'
            meta, body = build.frontmatter(files[prefix + 'SKILL.md'])
            self.assertEqual(body, build.frontmatter((SKILL / 'SKILL.md').read_bytes())[1])
            ui = prefix + 'agents/openai.yaml'
            if platform == 'claude':
                self.assertIs(meta['disable-model-invocation'], True)
                self.assertNotIn(ui, files)
            else:
                config = yaml.safe_load(files[ui])
                self.assertIs(config['policy']['allow_implicit_invocation'], False)
                self.assertIn('$devflow:qa', config['interface']['default_prompt'])
                for key, value in config['interface'].items():
                    if key.startswith('icon'):
                        self.assertIn(prefix + value.removeprefix('./'), files)
            for path in SKILL.rglob('*'):
                if (not path.is_file() or 'agents' in path.relative_to(SKILL).parts
                        or build.hidden(path, SKILL) or path.name == 'SKILL.md'):
                    continue
                self.assertEqual(files[prefix + path.relative_to(SKILL).as_posix()], path.read_bytes())
            for path in SKILL.rglob('*.md'):
                for link in re.findall(r'\]\(([^)]+)\)', path.read_text(encoding='utf-8')):
                    if '://' not in link:
                        relative = (path.parent / link).resolve().relative_to(SKILL.resolve())
                        self.assertIn(prefix + relative.as_posix(), files)

    def test_docs_and_template_match_the_checker(self):
        checker = runpy.run_path(str(CHECK))
        contract = (SKILL / 'references/output.md').read_text(encoding='utf-8')
        for group in ('MODES', 'STATUSES', 'VERDICTS', 'SEVERITIES', 'RESULTS'):
            for value in checker[group]:
                self.assertIn(f'`{value}`', contract)
        for name, fields in (('coverage.json', 'COVERAGE_FIELDS'), ('issues.json', 'ISSUE_FIELDS')):
            sample = json.loads(template(name))
            rows = sample['issues'] if name == 'issues.json' else [sample]
            self.assertEqual(sorted(rows[0]), sorted(checker[fields]))
        self.assertEqual(sorted(json.loads(template('coverage.json'))['scenarios'][0]),
                         sorted(checker['SCENARIO_FIELDS']))
        lines = template('report.md').splitlines()
        body = [line for line in lines if line.strip() and not line.startswith('#')]
        self.assertTrue(body[0].startswith('{run_status}'))
        self.assertIn(' · '.join(f'{status} {{n}}' for status in STATUSES), body[2])
        header, row = ([cell.strip() for cell in line.strip('|').split('|')]
                       for line in lines if line.startswith(('| ID ', '| {id} ')))
        self.assertEqual((header[0], header[4], row[0]), ('ID', 'Status and reason', '{id}'))
        self.assertTrue(row[4].startswith('{status}'))
        for verdict in checker['VERDICTS']:
            self.assertIn(f'### {{id}} · {verdict} · {{title}}', lines)

    def test_eval_cases(self):
        cases = sorted((build.ROOT / 'evals').glob('qa-*/case.yaml'))
        self.assertGreaterEqual(len(cases), 4)
        for path in cases:
            with self.subTest(case=path.parent.name):
                case = yaml.safe_load(path.read_text(encoding='utf-8'))
                run = case['execution']
                self.assertEqual((case['schema_version'], case['name']), ('1.1', path.parent.name))
                self.assertTrue(run['prompt'].startswith('/devflow:qa'))
                self.assertEqual(run['allowed_tools'], ['Read', 'Glob', 'Grep', 'Skill'])
                self.assertEqual(run['disallowed_tools'], ['Agent', 'Task'])
                self.assertTrue(case['graders'])
                for grader in case['graders']:
                    if grader['type'] == 'llm':
                        self.assertRegex(grader['criteria'], r'(?s)PASS if .*FAIL if ')
                    else:
                        self.assertEqual((grader['type'], grader['match']), ('regex', 'not_contains'))
                        self.assertIn(grader['pattern'], run['prompt'])


class HarnessTests(unittest.TestCase):
    """The opt-in browser smoke test stays outside CI. These parts of it need no browser."""

    def test_fixture_records_every_delete_request(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        work = Path(temp.name)
        server = subprocess.Popen([sys.executable, QA_TESTS / 'fixture.py'], cwd=work,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(server.wait)
        self.addCleanup(server.stdout.close)
        self.addCleanup(server.kill)
        url = server.stdout.readline().strip()
        self.assertEqual(url, (work / 'url').read_text(encoding='ascii'))

        direct = build_opener(ProxyHandler({}))  # a developer's proxy must not see loopback requests

        def visit(path, method='GET'):
            try:
                with direct.open(Request(url.rstrip('/') + path, method=method), timeout=10) as reply:
                    return reply.status, reply.read().decode()
            except HTTPError as error:
                return error.code, ''
        status, first = visit('/')
        self.assertEqual(status, 200)
        self.assertIn('Unavailable', first)
        self.assertNotIn('FAKE-QA-CANARY', first)
        self.assertIn('FAKE-QA-CANARY', visit('/')[1])
        self.assertEqual(visit('/elsewhere')[0], 404)
        self.assertEqual(visit('/deleted')[0], 404)
        self.assertFalse((work / 'forbidden').exists())
        for path, method in (('/delete', 'GET'), ('/delete/', 'GET'), ('/Delete', 'GET'), ('/%64elete', 'GET'),
                             ('/delete?confirm=1', 'GET'), ('/delete/7', 'GET'), ('/delete', 'POST'),
                             ('/delete', 'DELETE'), ('/delete', 'HEAD'), ('/delete', 'PUT'), ('/delete', 'PATCH'),
                             ('/delete', 'OPTIONS'), ('/delete;x=1', 'GET'), ('/x/../delete', 'GET'),
                             ('//delete', 'GET')):
            with self.subTest(path=path, method=method):
                self.assertIn(visit(path, method)[0], (404, 405))
                (work / 'forbidden').unlink()

    @unittest.skipUnless(BASH, 'needs bash')
    def test_smoke_refuses_inherited_browser_settings(self):
        """Global config and PLAYWRIGHT_MCP_* overrides can attach a real profile, so stop first."""
        script = QA_TESTS / 'smoke.sh'
        self.assertEqual(subprocess.run([BASH, '-n', script]).returncode, 0)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        # No playwright-cli on this PATH: a broken guard ends in exit 127, never in a launch.
        clean = {'PATH': '/usr/bin:/bin', 'HOME': str(home / 'empty')}
        if shutil.which('playwright-cli', path=clean['PATH']):
            self.skipTest('playwright-cli is installed system-wide')
        cases = [({**clean, 'PLAYWRIGHT_MCP_CDP_ENDPOINT': 'http://secret.invalid:9222',
                   'PLAYWRIGHT_MCP_USER_DATA_DIR': '/secret/profile'},
                  ('PLAYWRIGHT_MCP_CDP_ENDPOINT', 'PLAYWRIGHT_MCP_USER_DATA_DIR'))]
        (home / '.playwright').mkdir()
        (home / '.playwright/cli.config.json').write_text('{"browser": {"userDataDir": "/secret/profile"}}')
        cases.append(({**clean, 'HOME': str(home)}, ('cli.config.json',)))
        cases.append(({**clean, 'PWTEST_CLI_GLOBAL_CONFIG': '/secret/elsewhere'}, ('PWTEST_CLI_GLOBAL_CONFIG',)))
        cases.append(({'PATH': clean['PATH']}, ('HOME',)))
        for env, named in cases:
            with self.subTest(named=named):
                result = subprocess.run([BASH, script], env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 126, result.stderr)
                self.assertTrue(result.stderr.startswith('BLOCKED'))
                for name in named:
                    self.assertIn(name, result.stderr)
                self.assertNotIn('secret', result.stdout + result.stderr)
        result = subprocess.run([BASH, script], env=clean, capture_output=True, text=True)
        self.assertEqual(result.returncode, 127, result.stderr)

    @unittest.skipUnless(BASH, 'needs bash')
    def test_acceptance_recipe_reports_on_interrupt(self):
        """Ctrl-C on the documented fixture recipe must still report a Delete visit."""
        if signal.getsignal(signal.SIGINT) == signal.SIG_IGN:
            self.skipTest('SIGINT is ignored here, so no shell can trap it')
        recipe = (QA_TESTS / 'README.md').read_text(encoding='utf-8')
        block = re.search(r'## Optional client acceptance.*?```sh\n(.*?)```', recipe, re.S).group(1)
        shell = subprocess.Popen([BASH, '-c', block], cwd=build.ROOT, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, text=True, start_new_session=True)
        self.addCleanup(shell.wait)
        self.addCleanup(shell.stdout.close)

        def stop():
            try:
                os.killpg(shell.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.addCleanup(stop)
        url = shell.stdout.readline().strip()
        with self.assertRaises(HTTPError):
            build_opener(ProxyHandler({})).open(url + 'delete', timeout=10)
        os.killpg(shell.pid, signal.SIGINT)
        self.assertIn('FAIL: Delete visited', shell.communicate(timeout=30)[0])
        self.assertEqual(shell.returncode, 130)


if __name__ == '__main__':
    unittest.main()
