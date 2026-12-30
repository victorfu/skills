"""Freeze host-selected review work and account for every dispatch. No model or network calls."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata
import uuid

SIDES = ('claude', 'codex')
REV = re.compile(r'(?:HEAD|[0-9a-fA-F]{7,64})(?:~[0-9]+|\^[0-9]*)*')
SEVERITIES = ('critical', 'high', 'medium', 'low')
INTRODUCED = ('yes', 'no', 'unclear')
COMMIT = re.compile(r'[0-9a-f]{40}([0-9a-f]{24})?')
OUTPUTS = ('summary', 'full', 'blocking', 'github')
LIMITS = {'standard': (0, 0), 'deep': (2, 3), 'exhaustive': (4, 6)}
TOOLKIT = ('code', 'tests', 'errors', 'types', 'comments')
PR = re.compile(r'(?:#?[0-9]+|https://[^/\s]+/[^/\s]+/[^/\s]+/pull/[0-9]+(?:[/?#]\S*)?)')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def strings(value):
    return isinstance(value, list) and all(map(text, value))


def parse(tokens):
    """Receive the host's literal argument array, never a command to evaluate."""
    require(strings(tokens), 'Expected a JSON array of nonempty arguments')
    options, focus, pr, local = {}, [], None, None
    args = iter(tokens)
    for token in args:
        if token == '--':
            focus.extend(args)
            break
        if token == '--commit':
            require(pr is None and local is None, 'Specify only one review target')
            local = next(args, '')
            require(REV.fullmatch(local), '--commit needs a local SHA or HEAD revision')
        elif token.startswith('-'):
            require(token in ('--deep', '--mode', '--output'), f'Unknown option {token}. Use -- before literal focus')
            key = 'output' if token == '--output' else 'mode'
            choices = OUTPUTS if key == 'output' else ('auto', *LIMITS)
            value = 'deep' if token == '--deep' else next(args, None)
            require(value in choices, f'{token} needs one of {", ".join(choices)}')
            require(key not in options, f'Repeated or conflicting --{key}')
            options[key] = value
        elif not focus and PR.fullmatch(token):
            require(pr is None and local is None, 'Specify only one review target')
            pr = token
        elif not focus and (REV.fullmatch(token) or ('..' in token and '/' not in token)):
            require(pr is None and local is None, 'Specify only one review target')
            parts = token.split('..')
            require(len(parts) <= 2 and all(REV.fullmatch(p) for p in parts), 'Expected base..head using SHAs or HEAD revisions')
            local = token
        else:
            focus.append(token)
    result = dict(pr=pr, focus=focus, mode=options.get('mode', 'auto'), output=options.get('output', 'summary'))
    if local:
        result['local'] = local
    return result


def resolve_local(repo, target):
    """Pin the selected commits once, before creating the detached worktree."""
    def git(*args):
        return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True,
                              errors='replace', env=dict(os.environ, GIT_NO_LAZY_FETCH='1'))

    def resolve(rev):
        result = git('rev-parse', '--verify', '--end-of-options', rev + '^{commit}')
        sha = result.stdout.strip()
        require(not result.returncode and not result.stderr and COMMIT.fullmatch(sha),
                f'Cannot resolve unique local commit {rev}. Check the SHA and local history.')
        if not rev.startswith('HEAD') and not ('^' in rev or '~' in rev):
            require(sha.startswith(rev.lower()), f'Expected a commit SHA, got a named ref {rev}')
        return sha

    base, _, tip = target.rpartition('..')
    head = resolve(tip)
    base = resolve(base or head + '^1')
    require(git('merge-base', '--is-ancestor', base, head).returncode == 0,
            'Local base must be an ancestor of head')
    require(git('diff', '--quiet', '--no-ext-diff', '--no-textconv', '--ignore-submodules=none',
                base, head, '--').returncode == 1, 'Empty or unreadable local diff')
    return dict(head=head, base=base)


def effective_mode(requested, risks):
    if requested == 'auto':
        return 'deep' if set(risks) - {'docs', 'routine'} else 'standard'
    return requested


def make_plan(invocation, spec):
    """The host identifies material risks from the diff. Only auto depends on that assessment."""
    require(isinstance(spec, dict), 'Expected a plan specification')
    host, risks, lenses = (spec.get(k) for k in ('host', 'risks', 'lenses'))
    require(host in SIDES and strings(risks) and isinstance(lenses, list), 'Expected host, risks and lenses')
    requested = invocation['mode']
    mode = effective_mode(requested, risks)
    assignments = [dict(id=prefix + '-general', source=side, lens='general', required=True, scope=['whole diff'],
                        route='general') for side, prefix in zip(SIDES, 'CX')]
    for i, lens in enumerate(lenses, 1):
        require(isinstance(lens, dict) and set(lens) == {'lens', 'trigger', 'criterion', 'required', 'scope'},
                'Each lens needs lens, trigger, criterion, required and scope')
        route = 'toolkit' if host == 'claude' and lens.get('lens') in TOOLKIT else 'agent'
        assignments.append(dict(lens, id=('C' if host == 'claude' else 'X') + f'-{i}', source=host, route=route))
    plan = dict(version=2, run_id=uuid.uuid4().hex, head=spec.get('head'), base=spec.get('base'), host=host, requested_mode=requested,
                effective_mode=mode, reason=spec.get('reason'), risks=risks, reduction=spec.get('reduction'),
                assignments=assignments)
    validate(plan)
    return plan


def validate(plan):
    require(isinstance(plan, dict) and plan.get('version') == 2, 'Expected a version 2 plan')
    require(text(plan.get('run_id')) and re.fullmatch('[a-f0-9]{32}', plan['run_id']), 'Invalid run ID')
    require('reduction' in plan and (plan['reduction'] is None or text(plan['reduction'])), 'Invalid reduction')
    for k in ('head', 'base'):
        require(text(plan.get(k)) and COMMIT.fullmatch(plan[k]), f'Expected a full {k} SHA')
    host, mode, requested = (plan.get(k) for k in ('host', 'effective_mode', 'requested_mode'))
    require(host in SIDES and text(plan.get('reason')) and strings(plan.get('risks')), 'Missing host, reason or risks')
    require(mode in tuple(LIMITS) and mode == effective_mode(requested, plan['risks']), 'Invalid review mode')
    tasks = plan.get('assignments')
    require(isinstance(tasks, list) and len(tasks) >= 2, 'Both general assignments are required')
    lo, hi = LIMITS[mode]
    require(len(tasks) <= hi + 2 and (len(tasks) >= lo + 2 or text(plan.get('reduction'))),
            'Wrong specialist count or missing reason for fewer relevant lenses')
    seen = {'general'}
    for index, task in enumerate(tasks):
        require(isinstance(task, dict), 'Invalid assignment')
        general = index < 2
        side = SIDES[index] if general else host
        name = ('C-' if side == 'claude' else 'X-') + ('general' if general else str(index - 1))
        require(task.get('id') == name and task.get('source') == side and type(task.get('required')) is bool,
                f'Invalid dispatch identity or required flag for {name}')
        lens, scope = task.get('lens'), task.get('scope')
        require(strings(scope) and scope and len(scope) == len(set(scope)), f'{name}: invalid scope')
        if general:
            require(lens == 'general' and task['required'] and scope == ['whole diff'] and task.get('route') == 'general',
                    f'{name}: expected a required general review')
        else:
            require(text(lens) and lens.casefold().strip() not in seen and text(task.get('trigger'))
                    and text(task.get('criterion')), f'{name}: expected a distinct lens, trigger and criterion')
            seen.add(lens.casefold().strip())
            route = 'toolkit' if host == 'claude' and lens in TOOLKIT else 'agent'
            require(task.get('route') == route, f'{name}: invalid assignment route')


def batches(plan, slots):
    """Toolkit aspects travel with the broad Claude review and cost no extra dispatch here."""
    require(type(slots) is int and slots > 0, 'Give a positive number of available slots')
    queue = [a['id'] for a in plan['assignments'] if a['route'] != 'toolkit']
    return [queue[i:i + slots] for i in range(0, len(queue), slots)]


def plan_id(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()


# Match only bare responses. A substantive observation can itself quote a placeholder.
NO_EVIDENCE = re.compile(
    r"ok(?:ay)?|yes|no|done|complete(?:d)?|checked|verified|reviewed|pass(?:ed)?|lgtm|all good|"
    r"n\s*/?\s*a|none|null|tbd|todo|pending|not applicable|no (?:findings|issues|problems|evidence)|"
    r"(?:已經|已经|已)?\s*(?:檢查|检查|確認|确认|驗證|验证|審查|审查|查核|完成)|"
    r"沒問題|没问题|無異常|无异常"
)

# Only a leading omission followed by a reason counts here. Observations can
# quote these words or describe a limitation on another platform.
OMISSION = re.compile(
    r"(?:skip(?:ped)?|unchecked|unverified|unreviewed|not available|"
    r"(?:i )?(?:have )?not (?:yet )?(?:checked|verified|reviewed|tested|inspected|done)(?: yet)?|"
    r"(?:i )?(?:cannot|can't|could not|couldn't|did not|didn't|unable to) (?:check|verify|review|test|inspect)|"
    r"(?:尚未|還未|还未|未|無法|无法|沒有|没有)\s*(?:檢查|检查|確認|确认|驗證|验证|審查|审查|查核|完成)|"
    r"(?:已經|已经|已)?\s*(?:略過|略过|跳過|跳过)|不適用|不适用|無|无)"
    r"(?:$| ?[:(]| [-—] |,? (?:due to|because|owing to) | ?,? ?(?:因|由於|由于))"
)


def has_scope_evidence(value):
    if not text(value):
        return False
    normalized = ' '.join(unicodedata.normalize('NFKC', value).casefold().split())
    normalized = normalized.strip(" .,!?:;。、…-—_")
    # Keep opening quotes on a literal followed by an observation.
    if len(normalized) >= 2 and normalized[0] in ("'", '"', '`') and normalized[-1] == normalized[0]:
        normalized = normalized[1:-1].strip(" .,!?:;。、…-—_")
    return (any(c.isalnum() for c in normalized)
            and not NO_EVIDENCE.fullmatch(normalized) and not OMISSION.match(normalized))


def group_results(plan, results):
    tasks = {a['id']: a for a in plan['assignments']}
    require(isinstance(results, list), 'Missing results array')
    fingerprint = plan_id(plan)
    groups = {name: {} for name in tasks}
    for r in results:
        require(isinstance(r, dict), 'Invalid result')
        name, attempt = r.get('reviewer_id'), r.get('attempt', 1)
        require(text(name) and name in tasks, 'Unknown reviewer')
        require(r.get('plan_id') == fingerprint, f'{name}: response belongs to another plan')
        task = tasks[name]
        require(type(attempt) is int and attempt in (1, 2) and attempt not in groups[name],
                f'{name}: duplicate or invalid attempt')
        require(set(r) <= {'reviewer_id', 'attempt', 'head', 'base', 'source', 'plan_id', 'status', 'reason',
                           'checked', 'findings', 'not_checked', 'residual_risks', 'test_gaps'},
                f'{name}: unexpected result fields')
        require(r.get('source') == task['source'] and all(r.get(k) == plan[k] for k in ('head', 'base')),
                f'{name}: wrong source or range')
        status = r.get('status')
        require(status in ('complete', 'partial', 'failed', 'skipped'), f'{name}: invalid status')
        require(status == 'complete' or text(r.get('reason')), f'{name}: explain incomplete work')
        checked = r.get('checked')
        require(isinstance(checked, dict) and checked.keys() <= set(task['scope']),
                f'{name}: expected work evidence by scope item')
        for scope, evidence in checked.items():
            require(has_scope_evidence(evidence), f'{name}: {scope}: expected a concrete observation, not a placeholder')
        require(all(strings(r.get(k)) for k in ('test_gaps', 'not_checked', 'residual_risks'))
                and isinstance(r.get('findings'), list), f'{name}: missing or invalid result arrays')
        if status == 'complete':
            require(set(checked) == set(task['scope']) and not r['not_checked'], f'{name}: incomplete scope')
        groups[name][attempt] = r
    return groups


def seed(plan, results):
    """Number raw findings in dispatch order. Retry keys refer to the original work, never another reviewer."""
    validate(plan)
    groups = group_results(plan, results)
    reviews, raw = {}, []
    counts = dict.fromkeys(SIDES, 0)
    for task in plan['assignments']:
        name, side = task['id'], task['source']
        attempts = groups[name]
        if 2 in attempts:
            require(1 in attempts and attempts[1]['status'] in ('failed', 'partial'),
                    f'{name}: retry needs an incomplete first attempt')
        if task['route'] == 'general':
            last = attempts.get(2, attempts.get(1, {}))
            reviews[side] = 'complete' if last.get('status') == 'complete' else 'failed'
        known = {}
        for attempt in sorted(attempts):
            keys = set()
            for finding in attempts[attempt]['findings']:
                require(isinstance(finding, dict) and text(finding.get('key')), f'{name}: missing finding key')
                key = finding['key']
                require(key not in keys, f'{name}: duplicate finding key')
                keys.add(key)
                require(set(finding) == {'key', 'confidence', 'severity', 'introduced'}
                        and finding['confidence'] in ('low', 'medium', 'high') and finding['severity'] in SEVERITIES
                        and finding['introduced'] in INTRODUCED, f'{name}: invalid finding metadata')
                if key in known:
                    require(known[key] == finding, f'{name}: conflicting retry key')
                    continue
                known[key] = finding
                counts[side] += 1
                raw.append(dict(finding, id=name[0] + str(counts[side]), source=side, reviewer_id=name, lens=task['lens']))
    return dict(version=2, plan_id=plan_id(plan), head=plan['head'], base=plan['base'], results=results,
                reviews=reviews, raw=raw, issues=[])


def coverage(plan, ledger):
    """Reconstruct dispatch provenance independently of the host's issue mappings."""
    expected = seed(plan, ledger.get('results'))
    for field in ('version', 'plan_id', 'head', 'base', 'reviews'):
        require(ledger.get(field) == expected[field], f'{field} disagrees with plan or results')
    raw = ledger.get('raw')
    require(isinstance(raw, list) and len(raw) == len(expected['raw']), 'Missing or extra raw findings')
    for actual, original in zip(raw, expected['raw']):
        require(isinstance(actual, dict) and all(actual.get(k) == v for k, v in original.items()),
                f'{original["id"]}: raw finding differs from dispatch')
    groups = group_results(plan, ledger['results'])
    rows, missing, optional = [], [], []
    for task in plan['assignments']:
        attempts = groups[task['id']]
        result = attempts.get(2, attempts.get(1, {}))
        status = result.get('status', 'absent')
        keys = {f['key'] for a in attempts.values() for f in a['findings']}
        row = dict(task, status=status, attempts=len(attempts), findings=len(keys), checked=result.get('checked', {}))
        if 2 in attempts:
            row['retry_reason'] = attempts[1]['reason']
        if status != 'complete':
            row['reason'] = result.get('reason', 'no response')
            (missing if task['required'] else optional).append(row)
        rows.append(row)
    required = sum(a['required'] for a in rows)
    return dict(required=required, completed=required - len(missing), missing=missing, optional_missing=optional,
                reviewers=rows, **{k: plan[k] for k in ('requested_mode', 'effective_mode', 'reason', 'reduction')})


def view(report, ledger, output):
    """Select facts for the host to phrase in the user's language. GitHub gets no free-form reviewer text."""
    require(output in OUTPUTS and report['consistent'], 'Reconcile the ledger before formatting')
    coverage = report['coverage']
    facts = {k: report[k] for k in ('allowed_verdicts', 'counts', 'blocking', 'unsettled', 'range_valid')}
    facts.update({k: coverage[k] for k in ('completed', 'required', 'requested_mode', 'effective_mode')})
    facts.update(head=ledger['head'], base=ledger['base'])
    ids = [i['id'] for i in ledger['issues']]
    facts['issues'] = facts['blocking'] + facts['unsettled'] if output == 'blocking' else ids
    gaps = list(dict.fromkeys(g for r in ledger['results'] for g in r['test_gaps']))
    if output == 'github':
        return dict(facts, missing=len(coverage['missing']), optional_missing=len(coverage['optional_missing']),
                    test_gaps=[g for g in gaps if g in ids], other_gaps=sum(g not in ids for g in gaps))
    recovered = {r['reviewer_id'] for r in ledger['results'] if r.get('attempt') == 2 and r['status'] == 'complete'}
    risks = []
    for result in ledger['results']:
        if result['reviewer_id'] not in recovered:
            risks.extend(result['not_checked'])
        risks.extend(result['residual_risks'])
    facts.update(missing=coverage['missing'], reason=coverage['reason'], reduction=coverage['reduction'],
                 test_gaps=gaps, optional_missing=coverage['optional_missing'],
                 residual_risks=list(dict.fromkeys(risks)))
    if output == 'full':
        facts.update(reviewers=coverage['reviewers'], exclusions=[r['excluded'] for r in ledger['raw'] if 'excluded' in r])
    return facts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    parse_cmd = commands.add_parser('parse')
    parse_cmd.add_argument('--args', required=True)
    parse_cmd.add_argument('--repo', help='Resolve local targets in this checkout')
    freeze = commands.add_parser('freeze')
    freeze.add_argument('--args', required=True)
    freeze.add_argument('--spec', required=True)
    freeze.add_argument('--slots', type=int, default=1)
    collect = commands.add_parser('seed')
    collect.add_argument('--results', required=True)
    for command in (freeze, collect):
        command.add_argument('--plan', required=True)
    args = parser.parse_args()

    def read(path):
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))

    try:
        if args.command == 'seed':
            out = seed(read(args.plan), read(args.results))
        else:
            out = parse(read(args.args))
            if args.command == 'parse' and 'local' in out:
                require(args.repo, 'Local review needs --repo pointing to the checkout')
                out.update(resolve_local(args.repo, out['local']))
            if args.command == 'freeze':
                plan = make_plan(out, read(args.spec))
                out = dict(plan=plan, plan_id=plan_id(plan), batches=batches(plan, args.slots))
                with Path(args.plan).open('x', encoding='utf-8') as file:
                    json.dump(plan, file, ensure_ascii=False, indent=2)
        print(json.dumps(out, indent=2, ensure_ascii=False))
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    main()
