#!/usr/bin/env python3
"""Keep the findings, verdicts and counts of one cross review consistent.

  claims   --ledger L [--plan P] --for claude|codex --output F   write the blind claims that side must try to refute
  verdicts --claims F --answer A [--answer RETRY]     check a refuter's answer, and its one retry
  check    --ledger L [--plan P] --head SHA --base SHA           reconcile the ledger before the report
           [--range-invalid]                          the PR no longer holds exactly what was reviewed

The ledger is one JSON file in the run's scratchpad, written by the host and never reused
for another run; SKILL.md section 3 gives its fields. A claim holds exactly id, severity,
location, claim and failure_scenario, so the refuter learns nothing about who raised it.

Each command prints one JSON object. Exit 0: usable; 1: the answer holds no usable verdict,
or the ledger does not reconcile; 2: the input was rejected. Uses only the Python standard
library; runs on Windows, macOS and Linux.
"""
import argparse
import json
from pathlib import Path
import re
import sys
import tempfile
import unicodedata

import review_plan
from review_plan import SIDES, SEVERITIES, INTRODUCED, COMMIT

VERDICTS = ('CONFIRMED', 'REFUTED', 'UNCERTAIN')
CLAIM_FIELDS = ('id', 'severity', 'location', 'claim', 'failure_scenario')
VERDICT_FIELDS = ('id', 'verdict', 'evidence', 'introduced_by_pr', 'severity')
# ASCII token edges also recognize markers directly adjacent to Chinese prose.
ACTOR = r'(?:claude(?: code)?|codex|[cx][0-9]+)'
METADATA = re.compile(r"""(?<![a-z0-9_])(reviewer(?:[ _-]?id)?|plan[ _-]?id|raw[ _-]?ids?|lens|confidence|source|model)
                          ["']?\s*[:=]\s*["']?""", re.X)
ATTRIBUTION = re.compile(
    rf'(?<![a-z0-9_])(?:[cx]-(?:general|[1-6])(?![a-z0-9_])|'
    rf'{ACTOR}(?![a-z0-9_])[\s,:、-]*(?:(?:reported|found|identified|says|flagged)(?![a-z])|發現|发现|指出|回報|報告|报告)|'
    rf'(?:reported|found|identified|flagged) by {ACTOR}(?![a-z0-9_]))')
REVIEW_VALUES = {
    'confidence': {'low', 'medium', 'high'},
    'lens': {*review_plan.TOOLKIT, 'general', 'compatibility', 'privacy', 'security', 'performance', 'reliability'},
}


def normalize(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def has_attribution(value, lenses):
    normalized = normalize(value)
    if ATTRIBUTION.search(normalized):
        return True
    for match in METADATA.finditer(normalized):
        key = match[1]
        tail = normalized[match.end():]
        if key in ('source', 'model'):
            if re.match(rf'(?:{ACTOR}(?![a-z0-9_])|gpt-)', tail):
                return True
        elif key in REVIEW_VALUES:
            values = REVIEW_VALUES[key] | lenses if key == 'lens' else REVIEW_VALUES[key]
            if any(tail.startswith(v) and not re.match('[a-z0-9_-]', tail[len(v):]) for v in values):
                return True
        else:
            return True
    return False


CLAIM_ID = re.compile(r'F-\d{3}')
REFUTATIONS = ('confirmed', 'refuted', 'uncertain', 'no verdict', 'not run')
FINALS = ('confirmed', 'refuted', 'uncertain')
SCOPES = ('introduced', 'pre-existing', 'unclear')
PRIORITIES = ('must fix', 'should fix', 'optional')
# An answer that is only one of these gives no reason.
BARE = {'ok', 'okay', 'yes', 'no', 'agree', 'agreed', 'lgtm', 'correct', 'true', 'false', 'none', 'n/a', 'na',
        'confirmed', 'refuted', 'uncertain', '同意', '不同意', '沒問題', '没问题', '正確', '正确', '是', '否', '無', '无'}


def fail(message):
    raise ValueError(message)


def has_reason(text):
    """Is text a non-blank string that says more than yes or no?"""
    return isinstance(text, str) and bool(text.strip()) and text.strip(' \t\r\n.!。！').casefold() not in BARE


def check_claims(claims):
    """Reject anything but a list of claims with the five fields, so that nothing else can reach a refuter."""
    if not isinstance(claims, list) or not claims or not all(isinstance(claim, dict) for claim in claims):
        fail('Claims must be a non-empty JSON list of objects')
    for claim in claims:
        extra = sorted(set(claim) - set(CLAIM_FIELDS))
        if 'source' in extra:
            fail('Remove "source" from the claims: the judge must not know who raised them')
        if extra:
            fail(f'Remove {", ".join(extra)} from the claims: a claim holds only {", ".join(CLAIM_FIELDS)}')
        if not all(isinstance(claim.get(name), str) and claim[name].strip() for name in CLAIM_FIELDS):
            fail(f'Every claim needs {", ".join(CLAIM_FIELDS)} as non-empty text')
        if not CLAIM_ID.fullmatch(claim['id']):
            fail(f'Claim id {claim["id"]!r} is not neutral: use F-001, F-002, ...')
        if claim['severity'] not in SEVERITIES:
            fail(f'Claim {claim["id"]} has the severity {claim["severity"]!r}; use one of {", ".join(SEVERITIES)}')
    if len({claim['id'] for claim in claims}) != len(claims):
        fail('The claims contain duplicate ids')
    return claims


def check_blind_claims(claims, lenses=frozenset()):
    check_claims(claims)
    for claim in claims:
        for field in ('location', 'claim', 'failure_scenario'):
            if has_attribution(claim[field], lenses):
                fail(f'{claim["id"]}: rewrite {field} without reviewer attribution and validate again')
    return claims


def usable(entry):
    return (isinstance(entry, dict) and isinstance(entry.get('id'), str) and entry.get('verdict') in VERDICTS
            and has_reason(entry.get('evidence')) and entry.get('introduced_by_pr') in INTRODUCED
            and entry.get('severity') in SEVERITIES)


def check_verdicts(ids, answers):
    """Keep the verdicts that can be trusted from a refuter's answer and from its one retry.

    A verdict counts when it is the only entry for a claim that still lacks one and it gives a
    reason. Returns the verdicts in claim order, the ids without one, and warnings.
    """
    kept, warnings = {}, []
    for number, entries in enumerate(answers[:2], 1):
        entries = entries if isinstance(entries, list) else []
        named = [entry['id'] for entry in entries if isinstance(entry, dict) and isinstance(entry.get('id'), str)]
        unknown = sorted({name for name in named if name not in ids})
        if unknown:
            warnings.append(f'Answer {number} gave verdicts for ids that were not asked about, which are ignored: '
                            f'{", ".join(unknown)}')
        wanted = [name for name in ids if name not in kept]
        for entry in entries:
            if usable(entry) and entry['id'] in wanted and named.count(entry['id']) == 1:
                kept[entry['id']] = {name: entry[name] for name in VERDICT_FIELDS}
        if not wanted:
            break
    return [kept[name] for name in ids if name in kept], [name for name in ids if name not in kept], warnings


def run_failed(value):
    """Does this report of a reviewer's run say that the run failed?

    Codex's task report (the one with "rawOutput") must carry the exit status 0: a killed process has
    none. Any other object fails on a "status" that is not 0 or on an "error".
    """
    status = value.get('status', None if 'rawOutput' in value else 0)
    return type(status) is not int or status != 0 or value.get('error') not in (None, '', False)


def verdict_entries(value):
    """Find the verdicts list in an answer: bare, inside a reviewer's own JSON report, or inside its text.

    Nothing is taken from the report of a failed run, however well formed the text it left behind.
    """
    if isinstance(value, dict):
        if isinstance(value.get('verdicts'), list):
            # The refuter's own answer, not a report about a run: a "status" in it is the refuter's word.
            return value['verdicts']
        if run_failed(value):
            return None
        for name in ('result', 'structured_output', 'rawOutput'):
            found = verdict_entries(value.get(name))
            if found is not None:
                return found
    if isinstance(value, str):
        start, end = value.find('{'), value.rfind('}')
        try:
            return verdict_entries(json.loads(value[start:end + 1])) if 0 <= start < end else None
        except ValueError:
            return None
    return None


def load(path, as_json=True):
    """Read a JSON file; with as_json False, a file that is not JSON is returned as its text."""
    try:
        text = Path(path).read_text(encoding='utf-8-sig')
        return json.loads(text)
    except OSError as error:
        fail(f'Cannot read {path}: {error}')
    except ValueError as error:
        return fail(f'{path} is not JSON: {error}') if as_json else text


def entries(ledger, name):
    """The objects of the ledger's list name; a ledger without that list holds none."""
    value = ledger.get(name)
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


def raised_by(ledger):
    """Map each issue id to the sides whose raw findings it holds."""
    sides = {}
    for raw in entries(ledger, 'raw'):
        if isinstance(raw.get('issue'), str):
            sides.setdefault(raw['issue'], []).append(raw)
    return sides


def planned(ledger):
    markers = {'version', 'plan_id', 'results', 'plan', 'coverage', 'requested_mode', 'effective_mode'}
    return isinstance(ledger, dict) and (bool(markers.intersection(ledger)) or any(
        'reviewer_id' in r or 'lens' in r for r in entries(ledger, 'raw')))


def blind_claims(ledger, side):
    """The claims that side did not raise itself, with the five fields and nothing else."""
    # A ledger that lost its findings would otherwise read as "nothing to refute".
    for name in ('raw', 'issues'):
        if not isinstance(ledger, dict) or not isinstance(ledger.get(name), list):
            fail(f'The ledger has no "{name}" list; write an empty list when there is none')
    if any(not isinstance(i, dict) or not isinstance(i.get('id'), str) for i in ledger['issues']):
        fail('Invalid issue ID')
    raws = raised_by(ledger)
    claims = [{name: issue.get(name) for name in CLAIM_FIELDS} for issue in ledger['issues'] if isinstance(issue, dict)
              and raws.get(issue.get('id')) and all(raw.get('source') != side for raw in raws[issue['id']])]
    if claims and ledger.get('version') == 2:
        lenses = {normalize(r['lens']) for r in entries(ledger, 'raw') if review_plan.text(r.get('lens'))}
        return check_blind_claims(claims, lenses)
    return check_claims(claims) if claims else []


def clear_previous_export(output):
    """Invalidate a prior claims batch even if this run fails or has no claims."""
    if output.exists() and output.stat().st_size:
        # Never remove arbitrary files such as a plan or the ledger on a path mix-up.
        check_claims(load(output))
        output.unlink()


def write_claims(output, claims):
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        staged = Path(folder) / 'claims.json'
        staged.write_text(json.dumps(claims, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        staged.replace(output)


def reconcile(ledger, head, base, range_valid=True, plan=None):
    """Return the problems, the counts and the issue ids that decide the verdict.

    range_valid is the host's finding, from section 5 of the skill, that the PR still holds what was reviewed.
    """
    problems = []
    said = problems.append
    if not isinstance(ledger, dict):
        fail('The ledger is not a JSON object')
    for name, given in (('head', head), ('base', base)):
        if not isinstance(ledger.get(name), str) or not COMMIT.fullmatch(ledger[name]):
            said(f'"{name}" is not a full commit id')
        elif ledger[name] != given:
            said(f'The ledger is for {name} {ledger[name]}, not {given}: it belongs to another run')
    reviews = ledger.get('reviews') if isinstance(ledger.get('reviews'), dict) else {}
    incomplete = [side for side in SIDES if reviews.get(side) != 'complete']
    for side in SIDES:
        if reviews.get(side) not in ('complete', 'failed'):
            said(f'"reviews.{side}" must be "complete" or "failed"')
    raws, issues = entries(ledger, 'raw'), entries(ledger, 'issues')
    for name, found in (('raw', raws), ('issues', issues)):
        # Only a list that is there and empty says "none": a missing one is a ledger that lost its findings.
        if not isinstance(ledger.get(name), list):
            said(f'"{name}" must be a list; write an empty list when there is none')
        elif len(found) != len(ledger[name]):
            said(f'"{name}" must be a list of objects')
    coverage = None
    if plan is not None or planned(ledger):
        try:
            coverage = review_plan.coverage(plan, ledger)
        except ValueError as error:
            said(str(error))
    for label, found in (('raw finding', raws), ('issue', issues)):
        names = [entry.get('id') for entry in found]
        for name in sorted({str(name) for name in names if names.count(name) > 1 or not isinstance(name, str)}):
            said(f'The {label} id {name} is missing, not text, or used twice')
    issues = [issue for issue in issues if isinstance(issue.get('id'), str)]
    known = {issue['id'] for issue in issues}
    for raw in raws:
        name = raw.get('id')
        if raw.get('source') not in SIDES:
            said(f'{name}: "source" must be one of {", ".join(SIDES)}')
        if raw.get('severity') not in SEVERITIES:
            said(f'{name}: "severity" must be one of {", ".join(SEVERITIES)}')
        if raw.get('introduced', 'unclear') not in INTRODUCED:
            said(f'{name}: "introduced" must be one of {", ".join(INTRODUCED)}')
        mapped, excluded = raw.get('issue'), raw.get('excluded')
        if (mapped is None) == (excluded is None):
            said(f'{name}: give either the "issue" it belongs to or the reason it was "excluded"')
        elif mapped is not None and (not isinstance(mapped, str) or mapped not in known):
            said(f'{name}: its issue {mapped} is not in the ledger')
        elif excluded is not None and not has_reason(excluded):
            said(f'{name}: "excluded" gives no reason')
    sides = raised_by(ledger)
    blocking, unsettled = [], []
    rulings = []
    for issue in issues:
        name = issue.get('id')
        try:
            check_claims([{field: issue.get(field) for field in CLAIM_FIELDS}])
        except ValueError as error:
            said(f'{name}: {error}')
        mine = sides.get(name, [])
        sources = {raw['source'] for raw in mine if raw.get('source') in SIDES}
        if not mine:
            said(f'{name}: no raw finding belongs to it')
        conflicts = issue.get('conflicts', [])
        if not isinstance(conflicts, list) or not all(has_reason(conflict) for conflict in conflicts):
            said(f'{name}: "conflicts" must be a list of sentences')
        elif len(sources) > 1 and not conflicts:
            # Both raised it, yet they disagree on what decides the merge: that must not be averaged away.
            if {'yes', 'no'} <= {raw['introduced'] for raw in mine if raw.get('introduced') in INTRODUCED}:
                said(f'{name}: the reviewers disagree on whether the PR introduced it; record that in "conflicts"')
            if len({raw.get('severity') in SEVERITIES[:2] for raw in mine}) > 1:
                said(f'{name}: the reviewers disagree on whether it is serious enough to block; record that in "conflicts"')
        refutation = issue.get('refutation') if isinstance(issue.get('refutation'), dict) else {}
        status = refutation.get('status')
        if status not in REFUTATIONS:
            said(f'{name}: "refutation.status" must be one of {", ".join(REFUTATIONS)}')
        elif status == 'not run' and len(sources) < 2:
            said(f'{name}: only an issue both reviewers raised can skip the refutation; use "no verdict" if it failed')
        elif status in FINALS and not has_reason(refutation.get('evidence')):
            said(f'{name}: the refutation is "{status}" without evidence')
        final = issue.get('final') if isinstance(issue.get('final'), dict) else {}
        rulings.append((final, refutation))
        verdict, priority = final.get('verdict'), final.get('severity')
        if verdict not in FINALS:
            said(f'{name}: "final.verdict" must be one of {", ".join(FINALS)}')
        if not has_reason(final.get('reason')):
            said(f'{name}: "final.reason" is missing')
        if final.get('scope') not in SCOPES:
            said(f'{name}: "final.scope" must be one of {", ".join(SCOPES)}')
        if priority not in PRIORITIES and (verdict != 'refuted' or priority is not None):
            said(f'{name}: "final.severity" must be one of {", ".join(PRIORITIES)}')
        # Only a defect shown to come from this PR blocks it; one whose origin is unclear is still open.
        if priority == 'must fix' and verdict == 'confirmed' and final.get('scope') == 'introduced':
            blocking.append(name)
        if priority == 'must fix' and (verdict == 'uncertain' or verdict == 'confirmed' and final.get('scope') == 'unclear'):
            unsettled.append(name)

    def count(test):
        return sum(1 for final, refutation in rulings if test(final, refutation))

    counts = {side: sum(1 for raw in raws if raw.get('source') == side) for side in SIDES}
    counts.update(
        excluded=sum(1 for raw in raws if raw.get('excluded') is not None), issues=len(issues),
        overlapping=sum(1 for mine in sides.values() if len({raw['source'] for raw in mine if raw.get('source') in SIDES}) > 1),
        confirmed=count(lambda final, _: final.get('verdict') == 'confirmed'),
        refuted=count(lambda final, _: final.get('verdict') == 'refuted'),
        uncertain=count(lambda final, _: final.get('verdict') == 'uncertain'),
        pre_existing=count(lambda final, _: final.get('scope') == 'pre-existing'),
        no_verdict=count(lambda _, refutation: refutation.get('status') == 'no verdict'))
    if blocking:
        allowed = ['merge after fixes', 'needs a redesign']
    elif problems or incomplete or unsettled or not range_valid or (coverage and coverage['missing']):
        allowed = ['needs clarification']
    else:
        allowed = ['ready to merge'] if not counts['confirmed'] else ['ready to merge', 'merge after fixes']
    report = {'consistent': not problems, 'problems': problems, 'counts': counts, 'incomplete_reviews': incomplete,
              'range_valid': range_valid, 'blocking': blocking, 'unsettled': unsettled, 'allowed_verdicts': allowed}
    if coverage:
        report['coverage'] = coverage
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    sub = commands.add_parser('claims')
    sub.add_argument('--ledger', required=True)
    sub.add_argument('--plan', help='verify dispatch provenance before exporting planned claims')
    sub.add_argument('--for', dest='side', required=True, choices=SIDES, help='the side that will try to refute')
    sub.add_argument('--output', required=True, help='where to write the claims; not written when there are none')
    sub = commands.add_parser('verdicts')
    sub.add_argument('--claims', required=True)
    sub.add_argument('--answer', required=True, action='append', help="the refuter's answer; give the retry's as a second one")
    sub = commands.add_parser('check')
    sub.add_argument('--ledger', required=True)
    sub.add_argument('--head', required=True, help='the commit that was reviewed')
    sub.add_argument('--base', required=True, help='the merge base it was reviewed against')
    sub.add_argument('--plan', help='required for every new run, including Standard')
    sub.add_argument('--view', choices=review_plan.OUTPUTS, help='add selected report facts for a planned run')
    sub.add_argument('--range-invalid', action='store_true',
                     help='the head moved, or the PR now holds commits nobody reviewed: rules out "ready to merge"')
    args = parser.parse_args()
    try:
        if args.command == 'claims':
            output = Path(args.output)
            clear_previous_export(output)
            ledger = load(args.ledger)
            if args.plan or planned(ledger):
                if not args.plan:
                    fail('Planned claims require the saved --plan')
                review_plan.coverage(load(args.plan), ledger)
            claims = blind_claims(ledger, args.side)
            if claims:
                write_claims(output, claims)
            report, code = {'claims': [claim['id'] for claim in claims], 'output': args.output if claims else None}, 0
        elif args.command == 'verdicts':
            if len(args.answer) > 2:
                fail('Give at most two answers: the first and its one retry')
            ids = [claim['id'] for claim in check_claims(load(args.claims))]
            loaded = [load(path, as_json=False) for path in args.answer]
            answers = [verdict_entries(answer) for answer in loaded]
            verdicts, missing, warnings = check_verdicts(ids, answers)
            for number, (answer, found) in enumerate(zip(loaded, answers), 1):
                if found is None and isinstance(answer, dict) and run_failed(answer):
                    warnings.append(f'Answer {number} comes from a run that failed, so nothing in it is used')
                elif found is None:
                    warnings.append(f'Answer {number} holds no list of verdicts')
            retried = len(args.answer) == 2
            report = {'verdicts': verdicts, 'retry': [] if retried else missing, 'no_verdict': missing if retried else [],
                      'warnings': warnings}
            code = 0 if verdicts else 1
        else:
            ledger = load(args.ledger)
            plan = load(args.plan) if args.plan else None
            if args.plan and not isinstance(plan, dict):
                fail('Invalid plan file')
            report = reconcile(ledger, args.head, args.base, not args.range_invalid, plan)
            if args.view and report['consistent']:
                if not args.plan:
                    fail('--view requires --plan')
                report['view'] = review_plan.view(report, ledger, args.view)
            code = 0 if report['consistent'] else 1
    except (ValueError, OSError) as error:
        print(f'FAIL: {error}', file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return code


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding='utf-8', errors='backslashreplace')
    sys.exit(main())
