"""Check a local QA run directory for consistency. Reads local files only."""
from collections import Counter
import json
from pathlib import Path
import re
import sys
from urllib.parse import unquote

SCENARIO_FIELDS = 'id feature case expected expectation_source actual status reason issue_ids evidence'
ISSUE_FIELDS = ('id title category severity impact scenario_ids preconditions steps expected '
                'expectation_source actual verification attempts evidence limitations')
EVIDENCE_DIRS = ('screenshots', 'videos', 'traces')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def index(rows, fields, kind):
    require(isinstance(rows, list), f'{kind} list must be an array')
    result = {}
    for row in rows:
        require(isinstance(row, dict), f'{kind} entries must be objects')
        missing = sorted(set(fields.split()) - row.keys())
        require(not missing, f'{kind} {row.get("id", "?")} lacks {", ".join(missing)}')
        key = row['id']
        require(isinstance(key, str) and key, f'{kind} has an empty ID')
        require(key not in result, f'duplicate {kind} ID {key}')
        result[key] = row
    return result


def inside(root, name, what):
    path = (root / name).resolve()
    require(path.is_relative_to(root) and path.is_file() and path.stat().st_size,
            f'{what} {name} is missing, empty or outside the run directory')


def check_report(root, tokens, evidence):
    path = root / 'report.md'
    require(path.is_file(), 'report.md is missing')
    report = path.read_text(encoding='utf-8')
    for token in tokens:
        require(re.search(rf'(?<![\w-]){re.escape(token)}(?![\w-])', report),
                f'report.md does not mention {token}')
    for name in evidence:
        require(name in report, f'report.md does not link {name}')
    for link in re.findall(r'\]\(([^)\s]+)\)', report):
        target = unquote(link.split('#')[0])
        if target and not re.match(r'[a-zA-Z][a-zA-Z0-9+.-]*:', target):
            inside(root, target, 'report.md link')


def check(root):
    root = root.resolve()
    coverage, issues = (json.loads((root / name).read_text(encoding='utf-8'))
                        for name in ('coverage.json', 'issues.json'))
    require(coverage['schema_version'] == issues['schema_version'] == '1.0',
            'schema_version must be "1.0" in both files')
    require(coverage['run_id'] and coverage['run_id'] == issues['run_id'],
            'run_id is empty or differs between files')
    require(coverage['mode'] in ('Exploratory', 'Targeted'), 'mode must be Exploratory or Targeted')
    missing = sorted({'target', 'scope', 'environment', 'started_at', 'ended_at', 'stop_reason'}
                     - coverage.keys())
    require(not missing, f'coverage.json lacks {", ".join(missing)}')
    missing = sorted({'seconds', 'actions', 'used_seconds', 'used_actions', 'estimated'}
                     - coverage['budget'].keys())
    require(not missing, f'budget lacks {", ".join(missing)}')
    require('cli_version' in coverage['environment'], 'environment lacks cli_version')
    require(coverage['stop_reason'], 'stop_reason is empty')
    scenarios = index(coverage['scenarios'], SCENARIO_FIELDS, 'scenario')
    findings = index(issues['issues'], ISSUE_FIELDS, 'issue')
    counts = Counter()
    for key, scenario in scenarios.items():
        status = scenario['status']
        require(status in ('PASS', 'FAIL', 'BLOCKED', 'UNTESTED', 'N/A'), f'{key} has unknown status {status}')
        require(scenario['reason'], f'{key} has no reason')
        require(status != 'PASS' or scenario['actual'], f'{key} is PASS without an observed result')
        counts[status] += 1
        verdicts = set()
        require(isinstance(scenario['issue_ids'], list), f'{key} issue_ids must be an array')
        for ref in scenario['issue_ids']:
            require(ref in findings, f'{key} links unknown issue {ref}')
            require(key in findings[ref]['scenario_ids'], f'issue {ref} does not link back to {key}')
            verdicts.add(findings[ref]['verification'])
        require((status == 'FAIL') == ('CONFIRMED' in verdicts),
                f'{key}: FAIL needs a linked CONFIRMED issue, and a CONFIRMED issue needs FAIL')
        require('UNVERIFIED' not in verdicts or status == 'BLOCKED',
                f'{key} links an UNVERIFIED issue and must be BLOCKED')
    for key, issue in findings.items():
        linked = issue['scenario_ids']
        require(isinstance(linked, list) and linked, f'{key} links no scenario')
        for ref in linked:
            require(ref in scenarios, f'{key} links unknown scenario {ref}')
            require(key in scenarios[ref]['issue_ids'], f'scenario {ref} does not link back to {key}')
        require(issue['severity'] in ('critical', 'high', 'medium', 'low'), f'{key} has unknown severity')
        require(issue['verification'] in ('CONFIRMED', 'UNVERIFIED', 'REJECTED'),
                f'{key} has unknown verification')
        trials = issue['attempts']
        require(isinstance(trials, list) and trials, f'{key} records no attempt')
        require(all(isinstance(t, dict) and t.get('result') and 'note' in t for t in trials),
                f'{key} attempts need session, result and note')
        require(trials[0].get('session') == 'initial'
                and all(t.get('session') == 'fresh' for t in trials[1:]),
                f'{key} attempts must be one initial session followed by fresh sessions')
        if issue['verification'] == 'CONFIRMED':
            require(issue['expectation_source'], f'{key} is CONFIRMED without an expectation source')
            require(issue['evidence'], f'{key} is CONFIRMED without evidence')
            require(trials[0]['result'] == 'observed'
                    and any(t['result'] == 'observed' for t in trials[1:]),
                    f'{key} is CONFIRMED without the deviation observed in both the initial and a fresh session')
    evidence = []
    for item in [*scenarios.values(), *findings.values()]:
        require(isinstance(item['evidence'], list), f'{item["id"]} evidence must be an array')
        for name in item['evidence']:
            parts = name.split('/') if isinstance(name, str) else ['']
            require(parts[0] in EVIDENCE_DIRS and len(parts) > 1
                    and not {'', '.', '..'}.intersection(parts)
                    and '\\' not in name and ':' not in name,
                    f'{item["id"]} evidence must be a relative path under {", ".join(EVIDENCE_DIRS)}')
            inside(root, name, 'evidence')
            evidence.append(name)
    done = counts['PASS'] + counts['FAIL']
    total = done + counts['BLOCKED'] + counts['UNTESTED']
    state = coverage['run_status']
    require(state in ('COMPLETE', 'PARTIAL', 'BLOCKED'), 'run_status must be COMPLETE, PARTIAL or BLOCKED')
    require(state != 'COMPLETE' or done == total, 'run_status COMPLETE with BLOCKED or UNTESTED scenarios')
    require(state != 'BLOCKED' or not done, 'run_status BLOCKED with conclusive scenarios')
    check_report(root, [coverage['run_id'], state, *scenarios, *findings], evidence)
    return {'counts': dict(counts), 'conclusive': f'{done}/{total}' if total else 'N/A',
            'issues': dict(Counter(i['verification'] for i in findings.values()))}


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('Usage: check.py RUN_DIRECTORY')
    try:
        print(json.dumps(check(Path(sys.argv[1]))))
    except KeyError as error:
        sys.exit(f'Invalid QA output: missing field {error}')
    except (ValueError, OSError, TypeError, AttributeError, RuntimeError) as error:
        sys.exit(f'Invalid QA output: {error}')
