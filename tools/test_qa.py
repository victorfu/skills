"""Offline QA packaging and output contract tests."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

import build
import yaml


class QATests(unittest.TestCase):
    def test_packages(self):
        files = build.expected_files()
        source = build.ROOT / 'skills/qa'
        for platform in ('codex', 'claude'):
            prefix = f'dist/{platform}/skills/qa/'
            meta, body = build.frontmatter(files[prefix + 'SKILL.md'])
            self.assertEqual(body, build.frontmatter((source / 'SKILL.md').read_bytes())[1])
            ui = prefix + 'agents/openai.yaml'
            if platform == 'claude':
                self.assertIs(meta['disable-model-invocation'], True)
                self.assertNotIn(ui, files)
            else:
                config = yaml.safe_load(files[ui])
                self.assertIs(config['policy']['allow_implicit_invocation'], False)
                self.assertIn('$devflow:qa', config['interface']['default_prompt'])
            for path in source.rglob('*'):
                if (not path.is_file() or 'agents' in path.relative_to(source).parts
                        or build.hidden(path, source) or path.name == 'SKILL.md'):
                    continue
                self.assertEqual(files[prefix + path.relative_to(source).as_posix()], path.read_bytes())
            for path in source.rglob('*.md'):
                for link in re.findall(r'\]\(([^)]+)\)', path.read_text(encoding='utf-8')):
                    if '://' not in link:
                        relative = (path.parent / link).resolve().relative_to(source.resolve())
                        self.assertIn(prefix + relative.as_posix(), files)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.skill = build.ROOT / 'skills/qa'
        self.data = {name: json.loads((self.skill / 'templates' / name).read_text(encoding='utf-8'))
                     for name in ('coverage.json', 'issues.json')}
        self.coverage = self.data['coverage.json']
        self.issue = self.data['issues.json']['issues'][0]

    def report(self):
        """A minimal report naming every ID, status and attachment in the JSON pair."""
        rows = [*self.coverage['scenarios'], *self.data['issues.json']['issues']]
        links = [f'[proof]({name})' for row in rows for name in row['evidence']]
        return ' '.join([self.coverage['run_id'], self.coverage['run_status'],
                         '[ledger](coverage.json)', *(row['id'] for row in rows), *links])

    def run_check(self, error=None, report=None):
        for name, value in self.data.items():
            (self.root / name).write_text(json.dumps(value), encoding='utf-8')
        (self.root / 'report.md').write_text(self.report() if report is None else report,
                                             encoding='utf-8')
        result = subprocess.run([sys.executable, self.skill / 'scripts/check.py', self.root],
                                capture_output=True, text=True)
        if error is None:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)['conclusive']
        self.assertEqual(result.returncode, 1)
        self.assertIn('Invalid QA output', result.stderr)
        self.assertIn(error, result.stderr)

    def test_denominator(self):
        self.assertEqual(self.run_check(), '1/2')
        cases = self.coverage['scenarios']
        cases.extend([dict(cases[0], id='S3', status='UNTESTED'),
                      dict(cases[0], id='S4', status='N/A')])
        self.assertEqual(self.run_check(), '1/3')
        self.coverage.update(scenarios=cases[-1:], run_status='BLOCKED')
        self.data['issues.json']['issues'] = []
        self.assertEqual(self.run_check(), 'N/A')

    def test_budget_and_blocked_preflight(self):
        self.coverage.update(stop_reason='Action limit')
        self.coverage['budget']['used_actions'] = self.coverage['budget']['actions']
        self.coverage['scenarios'][1].update(status='UNTESTED', issue_ids=[], reason='Action limit')
        self.data['issues.json']['issues'] = []
        self.assertEqual(self.run_check(), '1/2')
        self.coverage['run_status'] = 'COMPLETE'
        self.run_check('COMPLETE with BLOCKED or UNTESTED')
        self.coverage['run_status'] = 'BLOCKED'
        self.run_check('BLOCKED with conclusive')
        self.coverage.update(scenarios=[], stop_reason='Missing CLI')
        self.coverage['environment']['cli_version'] = None
        self.coverage['budget']['used_actions'] = 0
        self.assertEqual(self.run_check(), 'N/A')

    def test_cross_links(self):
        self.issue['scenario_ids'] = ['S1']
        self.run_check('does not link back')
        self.issue['scenario_ids'] = ['S2', 'S9']
        self.run_check('unknown scenario S9')
        self.issue['scenario_ids'] = ['S2']
        self.coverage['scenarios'][1]['issue_ids'] = []
        self.run_check('does not link back')
        self.coverage['scenarios'][1]['issue_ids'] = ['I1']
        self.coverage['scenarios'][1]['status'] = 'PASS'
        self.run_check('must be BLOCKED')
        del self.issue['attempts']
        self.run_check('lacks attempts')

    def test_confirmation_and_attachments(self):
        self.coverage['scenarios'][1]['status'] = 'FAIL'
        self.coverage['run_status'] = 'COMPLETE'
        self.run_check('FAIL needs a linked CONFIRMED issue')
        self.issue['verification'] = 'CONFIRMED'
        self.run_check('without evidence')
        (self.root / 'screenshots').mkdir()
        (self.root / 'screenshots/a.png').write_bytes(b'fixture')
        (self.root / 'screenshots/empty.png').touch()
        self.issue['evidence'] = ['screenshots/a.png']
        self.run_check('both the initial and a fresh session')
        self.issue['attempts'][1]['result'] = 'observed'
        self.assertEqual(self.run_check(), '2/2')
        for name in ('screenshots/missing.png', 'screenshots/empty.png'):
            self.issue['evidence'] = [name]
            self.run_check('missing, empty or outside')
        for name in ('screenshots/../issues.json', '/etc/hosts', 'report.md'):
            self.issue['evidence'] = [name]
            self.run_check('relative path under')

    def test_report_matches_json(self):
        good = self.report()
        self.assertEqual(self.run_check(report=good + ' [target](http://127.0.0.1:3000/)'), '1/2')
        self.run_check('does not mention S2', report=good.replace('S2', 'S20'))
        self.run_check('does not mention PARTIAL', report=good.replace('PARTIAL', 'COMPLETE'))
        self.run_check('report.md link', report=good + ' [shot](screenshots/none.png)')
        self.run_check('report.md link', report=good + ' [up](../outside.md)')
        (self.root / 'videos').mkdir()
        (self.root / 'videos/replay.webm').write_bytes(b'fixture')
        self.coverage['scenarios'][0]['evidence'] = ['videos/replay.webm']
        self.assertEqual(self.run_check(), '1/2')
        self.run_check('does not link videos/replay.webm', report=good)
        (self.root / 'report.md').unlink()
        result = subprocess.run([sys.executable, self.skill / 'scripts/check.py', self.root],
                                capture_output=True, text=True)
        self.assertIn('report.md is missing', result.stderr)
