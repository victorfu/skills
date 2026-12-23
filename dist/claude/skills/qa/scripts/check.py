"""Check a local QA report pair without contacting the target."""
from collections import Counter
import json
from pathlib import Path
import sys


def require(condition, message):
    if not condition:
        raise ValueError(message)


def index(rows, fields):
    require(isinstance(rows, list), 'expected array')
    result = {}
    for row in rows:
        require(set(fields.split()) <= row.keys(), 'missing fields')
        key = row['id']
        require(key and key not in result, 'empty or duplicate ID')
        result[key] = row
    return result


def check(root):
    root = root.resolve()
    coverage, issues = (json.loads((root / name).read_text(encoding='utf-8'))
                        for name in ('coverage.json', 'issues.json'))
    require(coverage['schema_version'] == issues['schema_version'] == '1.0', 'schema')
    require(coverage['run_id'] and coverage['run_id'] == issues['run_id'], 'run ID')
    require(coverage['mode'] in ('Exploratory', 'Targeted'), 'mode')
    require({'target', 'scope', 'environment', 'started_at', 'ended_at', 'stop_reason'}
            <= coverage.keys(), 'missing run metadata')
    require({'seconds', 'actions', 'used_seconds', 'used_actions', 'estimated'}
            <= coverage['budget'].keys(), 'missing budget')
    require('cli_version' in coverage['environment'], 'missing CLI version')
    scenarios = index(coverage['scenarios'],
                      'id feature case expected expectation_source actual status reason issue_ids evidence')
    findings = index(issues['issues'], 'id title category severity impact scenario_ids preconditions '
                     'steps expected expectation_source actual verification attempts evidence limitations')
    counts = Counter()
    for key, scenario in scenarios.items():
        status = scenario['status']
        require(status in ('PASS', 'FAIL', 'BLOCKED', 'UNTESTED', 'N/A'), key)
        require(scenario['reason'] and (status != 'PASS' or scenario['actual']), key)
        counts[status] += 1
        verdicts = set()
        require(isinstance(scenario['issue_ids'], list), key)
        for ref in scenario['issue_ids']:
            require(key in findings[ref]['scenario_ids'], key)
            verdicts.add(findings[ref]['verification'])
        require((status == 'FAIL') == ('CONFIRMED' in verdicts), key)
        require('UNVERIFIED' not in verdicts or status == 'BLOCKED', key)
    for key, issue in findings.items():
        require(isinstance(issue['scenario_ids'], list) and issue['scenario_ids'], key)
        require(all(key in scenarios[s]['issue_ids'] for s in issue['scenario_ids']), key)
        require(issue['severity'] in ('critical', 'high', 'medium', 'low'), key)
        require(issue['verification'] in ('CONFIRMED', 'UNVERIFIED', 'REJECTED'), key)
        trials = issue['attempts']
        require(isinstance(trials, list) and all(t['result'] and 'note' in t for t in trials), key)
        require(trials and trials[0]['session'] == 'initial', key)
        require(all(t['session'] == 'fresh' for t in trials[1:]), key)
        if issue['verification'] == 'CONFIRMED':
            require(issue['evidence'] and issue['expectation_source'] and
                    trials[0]['result'] == 'observed' and
                    any(t['result'] == 'observed' for t in trials[1:]), key)
    for item in [*scenarios.values(), *findings.values()]:
        require(isinstance(item['evidence'], list), 'evidence array')
        for name in item['evidence']:
            parts = name.split('/')
            require(parts[0] in ('screenshots', 'videos', 'traces') and
                    not {'', '.', '..'}.intersection(parts) and
                    '\\' not in name and ':' not in name, 'invalid attachment path')
            path = (root / name).resolve()
            require(path.is_relative_to(root) and path.is_file() and path.stat().st_size,
                    'missing or unsafe attachment')
    done = counts['PASS'] + counts['FAIL']
    total = done + counts['BLOCKED'] + counts['UNTESTED']
    state = coverage['run_status']
    require(state in ('COMPLETE', 'PARTIAL', 'BLOCKED'), 'run status')
    require(state != 'COMPLETE' or done == total, 'incomplete coverage')
    require(state != 'BLOCKED' or not done, 'conclusive checks')
    return {'counts': dict(counts), 'conclusive': f'{done}/{total}' if total else 'N/A',
            'issues': dict(Counter(i['verification'] for i in findings.values()))}


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('Usage: check.py RUN_DIRECTORY')
    try:
        print(json.dumps(check(Path(sys.argv[1]))))
    except (ValueError, OSError, KeyError, TypeError, AttributeError, RuntimeError):
        sys.exit('Invalid QA output: check fields, links, status and evidence')
