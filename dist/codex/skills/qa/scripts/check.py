"""Check a local QA run directory for consistency. Reads local files only.

Exit 0 prints a JSON summary. Exit 1 names the first inconsistency in the run's files.
Exit 2 means the checker could not run. A traceback is a checker bug, never a data error.
"""
from collections import Counter
from datetime import datetime
import errno
import html
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
from urllib.parse import unquote

TEMPLATES = Path(__file__).resolve().parent.parent / 'templates'
ARTIFACTS = ('coverage.json', 'issues.json', 'report.md')
COVERAGE_FIELDS = ('schema_version run_id target mode scope environment started_at ended_at '
                   'budget stop_reason run_status scenarios').split()
BUDGET_NUMBERS = ('seconds', 'actions', 'used_seconds', 'used_actions')
SCENARIO_FIELDS = ('id feature case expected expectation_source actual status reason '
                   'issue_ids evidence').split()
ISSUE_FIELDS = ('id title category severity impact scenario_ids preconditions steps expected '
                'expectation_source actual verification attempts counterevidence evidence '
                'limitations').split()
MODES = ('Exploratory', 'Targeted')
STATUSES = ('PASS', 'FAIL', 'BLOCKED', 'UNTESTED', 'N/A')
VERDICTS = ('CONFIRMED', 'UNVERIFIED', 'REJECTED')
SEVERITIES = ('critical', 'high', 'medium', 'low')
RESULTS = ('observed', 'absent', 'inconclusive')
EVIDENCE_DIRS = ('screenshots', 'videos', 'traces')


class Invalid(Exception):
    """The run's files are inconsistent."""


def require(condition, message):
    if not condition:
        raise Invalid(message)


def fields(row, names, where):
    require(isinstance(row, dict), f'{where} must be an object')
    missing = sorted(set(names) - row.keys())
    require(not missing, f'{where} lacks {", ".join(missing)}')


def text(row, key, where):
    value = row[key]
    require(isinstance(value, str) and value.strip(), f'{where} {key} must be a non-blank string')
    return value


def strings(row, key, where, nonempty=False, unique=True):
    value = row[key]
    require(isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value),
            f'{where} {key} must be an array of non-blank strings')
    require(value or not nonempty, f'{where} {key} is empty')
    require(not unique or len(set(value)) == len(value), f'{where} {key} repeats a value')
    return value


def choice(row, key, allowed, where):
    value = row[key]
    require(isinstance(value, str) and value in allowed,
            f'{where} {key} must be one of {", ".join(allowed)}')
    return value


def moment(row, key):
    # One spelling only, so every supported Python version judges a time the same way.
    value = text(row, key, 'coverage.json')
    match = re.fullmatch(r'(\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d)(?:\.\d{1,6})?(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)', value)
    try:
        parsed = datetime.fromisoformat(match[1] + ('+00:00' if match[2] == 'Z' else match[2])) if match else None
    except ValueError:
        parsed = None
    require(parsed, f'coverage.json {key} must be an ISO 8601 time with a timezone, like 2026-01-01T10:00:00+08:00')
    return parsed


def read(root, name):
    """The text of an artifact, opened once. A link is not followed, and a pipe, device or
    directory is refused on the open descriptor, so nothing can be swapped in after the check."""
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
    special = f'{name} must be a regular file in the run directory, not a link or a special file'
    try:
        # Checked by name first where the platform cannot refuse a link or a directory at open.
        # There, a file swapped for a link between this check and the open would still be read.
        if (root / name).is_symlink() or (root / name).is_dir():
            raise Invalid(special)
        handle = os.open(root / name, flags)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.EMLINK, errno.ENXIO):
            raise Invalid(special) from None
        raise
    if not stat.S_ISREG(os.fstat(handle).st_mode):
        os.close(handle)
        raise Invalid(special)
    with os.fdopen(handle, 'rb') as file:
        return file.read().decode('utf-8-sig')


def load(root, name):
    def pairs(items):
        repeated = [key for key, count in Counter(key for key, _ in items).items() if count > 1]
        require(not repeated, f'{name} repeats the key {repeated[0] if repeated else ""}')
        return dict(items)
    try:
        data = json.loads(read(root, name), object_pairs_hook=pairs)
    except OSError as error:
        raise Invalid(f'{name} cannot be read: {error.strerror}') from None
    except UnicodeDecodeError:
        raise Invalid(f'{name} is not UTF-8') from None
    except json.JSONDecodeError as error:
        raise Invalid(f'{name} is not valid JSON at line {error.lineno} column {error.colno}: {error.msg}') from None
    except (ValueError, RecursionError):
        raise Invalid(f'{name} is not valid JSON: a number is too long or the nesting too deep') from None
    require(isinstance(data, dict), f'{name} must hold a JSON object')
    return data


def index(rows, names, kind):
    require(isinstance(rows, list), f'{kind} list must be an array')
    result = {}
    for row in rows:
        require(isinstance(row, dict), f'{kind} entries must be objects')
        key = row.get('id')
        require(isinstance(key, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', key),
                f'{kind} ID must start with a letter or digit and use only letters, digits, hyphen and underscore')
        fields(row, names, f'{kind} {key}')
        require(key not in result, f'duplicate {kind} ID {key}')
        result[key] = row
    return result


def inside(root, name, what):
    try:
        path = (root / name).resolve()
        found = path.is_relative_to(root) and path.is_file() and path.stat().st_size > 0
    except (OSError, ValueError, RuntimeError):
        found = False
    shown = name if len(name) <= 120 else name[:117] + '...'
    require(found, f'{what} {shown} is missing, empty or outside the run directory')


# Tokens are ASCII, so only ASCII neighbours can extend them. A CJK character next to one cannot.
EDGE = '[A-Za-z0-9_-]'


def mentions(token, where):
    return re.search(rf'(?<!{EDGE}){re.escape(token)}(?!{EDGE})', where)


def strings_in(value):
    if isinstance(value, str):
        yield value
    for item in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
        yield from strings_in(item)


SPAN = r'(?<!\\)(`+)(?!`).*?(?<!`)\1(?!`)'


def quotations_removed(report):
    """The report without fenced blocks, indented code blocks and HTML comments."""
    # insets holds where the text of each open list item starts, outermost first.
    kept, fence, insets, blank, code = [], None, [], True, False
    for line in report.split('\n'):
        line = line.rstrip('\r')
        indented = re.match(r' {0,3}\t| {4}', line)
        # A fence may sit inside a blockquote or open on a list-marker line, and only a list
        # item lets it sit deeper than three spaces. A closing fence carries no list marker.
        marker = re.match(r'((?:[ \t]*>)*)[ \t]*((?:(?:[-*+]|\d+[.)])[ \t]+)*)(`{3,}|~{3,})(.*)', line)
        lead = len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip(' '))
        if fence:
            # Four spaces deeper than the opening line is content, not a closing fence.
            if (marker and bool(marker[1]) == fence[1] and not marker[2] and marker[3][0] == fence[0][0]
                    and len(marker[3]) >= len(fence[0]) and not marker[4].strip()
                    and (marker[1] or lead < fence[2] + 4)):
                fence = None
            kept.append('')
            continue
        if not line.strip():
            blank = True
            kept.append('')
            continue
        item = re.match(r'([ \t]*(?:[-*+]|\d+[.)])[ \t]+)' if insets else r'( {0,3}(?:[-*+]|\d+[.)])[ \t]+)', line)
        if item or blank:
            # A new item closes deeper ones. After a blank line, so does text left of an item's own text.
            while insets and lead < insets[-1]:
                insets.pop()
        if item:
            insets.append(len(item[1].expandtabs(4)))
        inset = bool(insets)
        if indented and not inset and (blank or code):
            # Indented code starts after a blank line. Under a list item it is a continuation.
            code = True
            kept.append('')
        elif marker and (inset or not indented) and not (marker[3][0] == '`' and '`' in marker[4]):
            # A backtick fence cannot carry backticks after it. That line is a code span.
            fence = (marker[3], bool(marker[1]), lead)
            kept.append('')
        else:
            code = False
            kept.append(line)
        # Indented code cannot interrupt a paragraph, but it can follow a heading directly.
        blank = bool(re.match(r' {0,3}(?:#|(?:=+|-+)[ \t]*$)', line))
    text = '\n'.join(kept)
    # A comment marker quoted in a code span does not open or close a comment. An unclosed
    # comment at the start of a line hides the rest of the page. Elsewhere it is plain text.
    masked = re.sub(SPAN, lambda match: 'x' * len(match[0]), text)
    for match in reversed(list(re.finditer(r'(?s)<!--.*?-->|(?m:^ {0,3})<!--.*\Z', masked))):
        start = text.rfind('\n', 0, match.start()) + 1
        end = text.find('\n', match.end())
        around = text[start:match.start()] + text[match.end():end if end >= 0 else len(text)]
        if '\n' not in match[0] and '|' in match[0] and '|' in around:
            continue  # a table splits cells at this pipe before it sees the comment, so keep it
        text = text[:match.start()] + text[match.end():]
    return text


LABEL = r'((?:[^\[\]\n]|\n(?![ \t]*\n)|\[[^\[\]\n]*\])*)'
INNER = r'(?:\\.|[^{}\n\\]|\n(?![ \t]*\n))*'  # a title may wrap, but not across a blank line
TITLE = rf"""(?:\s+(?:"{INNER.format('"')}"|'{INNER.format("'")}'|\({INNER.format('()')}\)))?"""
INLINE = re.compile(rf'(!?)\[{LABEL}\]\(\s*(<[^<>\n]*>|(?:[^()\s]|\((?:[^()\s]|\([^()\s]*\))*\))+){TITLE}\s*\)')
DEFINITION = rf'(?m)^ {{0,3}}\[(?!\^)[^\]\n]+\]:[ \t]*\n?[ \t]*(<[^<>\n]*>|\S+){TITLE}[ \t]*$'


class Loads(HTMLParser):
    """Addresses an HTML tag would load when the report opens. An anchor only waits for a click."""
    LOADING = ('src', 'srcset', 'poster', 'data', 'background')

    @classmethod
    def found(cls, text):
        parser = cls()
        parser.remote = set()
        try:
            parser.feed(text)
            parser.close()
        except (AssertionError, ValueError):  # markup the parser gives up on: keep what it found
            pass
        return parser.remote

    def handle_starttag(self, tag, attributes):
        for name, value in attributes:
            if value and (name in self.LOADING or name == 'href' and tag != 'a'):
                for part in value.split(',') if name == 'srcset' else [value]:
                    if re.match(r'\s*(?:[a-zA-Z][a-zA-Z0-9+.-]*:|[/\\]{2})', part):
                        self.remote.add(part.strip())


def loads(text):
    """Remote addresses a viewer would fetch when it opens the text, by loose patterns: an image
    whose address starts remote, whatever its label or the rest of the address looks like, a
    definition, also inside a blockquote or split over two lines, and loading HTML attributes."""
    away = r'(?:[a-zA-Z][a-zA-Z0-9+.-]*:|[/\\]{2}|%2[fF]%2[fF])'
    found = set()
    for match in re.finditer(rf'\]\(\s*<?\s*({away}[^\s)>]*)', text):
        depth, at = 1, match.start()
        while depth and at:  # walk back to the bracket that opens this label
            at -= 1
            depth += (text[at] == ']') - (text[at] == '[')
        if not depth and text[at - 1:at] == '!':
            found.add(match[1])
    found.update(re.findall(
        rf'(?m)^(?:[ \t]*>)*[ \t]*\[(?!\^)[^\]\n]+\]:[ \t]*(?:\n(?:[ \t]*>)*)?[ \t]*<?({away}\S*)', text))
    # An image can also take its address from a definition, by a full, collapsed or shortcut
    # reference. That definition may sit in a list item, and its label may start with a caret,
    # so once such an image exists every remote definition counts, wherever it is written.
    referenced = False
    for match in re.finditer(r'!\[', text):
        depth, at = 1, match.end()
        while depth and at < len(text):
            depth += (text[at] == '[') - (text[at] == ']')
            at += 1
        referenced = referenced or not depth and text[at:at + 1] != '('
    if referenced:
        found.update(re.findall(rf'\]:[ \t]*(?:\n(?:[ \t]*>)*)?[ \t]*<?({away}\S*)', text))
    return found | Loads.found(text)


def surely_quoted_removed(report):
    """The report without the quotations no renderer could read otherwise: a fence that opens
    and closes at the left margin, and a one-line code span that holds no pipe. Anything less
    certain stays, so a remote image cannot hide behind markup the checker and a renderer
    read differently."""
    lines, fence = report.replace('\r', '').split('\n'), None
    for number, line in enumerate(lines):
        marker = re.match(r' {0,3}(`{3,}|~{3,})(.*)', line)
        if fence is None:
            if marker and not (marker[1][0] == '`' and '`' in marker[2]):
                closes = any(re.fullmatch(rf' {{0,3}}{re.escape(marker[1][0])}{{{len(marker[1])},}}[ \t]*', later)
                             for later in lines[number + 1:])
                if closes:
                    fence = marker[1]
                    lines[number] = ''
        else:
            closing = marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip()
            lines[number] = ''
            if closing:
                fence = None
    return re.sub(SPAN, lambda match: match[0] if '|' in match[0] else 'x', '\n'.join(lines))


def link_targets(blocks):
    """Relative link targets as (shown, defined, every), then the remote targets a viewer would load.
    Shown ones are inline links a reader can see and follow: an image, or a link with text.
    Definitions and HTML tags are not."""
    # Code spans become a letter, so one can be link text but cannot hold a link. A span may
    # run over lines inside a paragraph. Escaped brackets cannot open or close a link.
    text = re.sub(r'(?s)(?<!\\)(`+)(?!`)(?:(?!\n[ \t]*\n).)*?(?<!`)\1(?!`)', 'x', blocks)
    text = text.replace('\\(', '%28').replace('\\)', '%29')
    text = re.sub(r'\\[\\\[\]<>!]', 'x', text)
    defined = re.findall(DEFINITION, text)
    # A viewer loads an image when the report opens. A definition can stand behind one.
    shown, hidden, loaded, pending = [], [], list(defined), [re.sub(DEFINITION, '', text)]
    while pending:
        for image, label, target in INLINE.findall(pending.pop()):
            (shown if image or label.strip() else hidden).append(target)
            if image:
                loaded.append(target)
            pending.append(label)  # an image inside the link text is a link of its own
    for tag, name, double, single, bare in re.findall(
            r"""(?i)<([a-z][a-z0-9]*)[^<>]*?\s(src|srcset|poster|href)\s*=\s*(?:"([^"\n]*)"|'([^'\n]*)'|([^\s"'<>]+))""", text):
        hidden.append(double or single or bare)
        if name.lower() != 'href' or tag.lower() != 'a':  # only an anchor waits for a click
            loaded.append(double or single or bare)

    def plain(item):
        return unquote((item[1:-1] if item.startswith('<') else item).strip().split('#')[0])

    def remote(target):
        # A scheme, or the //host form that borrows one, leaves the run directory.
        return re.match(r'[a-zA-Z][a-zA-Z0-9+.-]*:|[/\\]{2}', target)

    def relative(items):
        return {plain(item).removeprefix('./') for item in items if plain(item) and not remote(plain(item))}
    external = {plain(item) for item in loaded if remote(plain(item))}
    external.update(loads(text))
    return relative(shown), relative(defined), relative(shown + hidden + defined), external


def visible(line):
    """The line with each link reduced to the text a reader sees."""
    for _ in range(3):  # an image inside a link inside a cell
        line = INLINE.sub(lambda match: match[2], line)
        line = re.sub(r'!?\[([^\[\]\n]*)\]\[[^\[\]\n]*\]', r'\1', line)
    return html.unescape(re.sub(r'(?<!\\)\[([^\[\]\n]*)\](?![(\[:])', r'\1', line))


def check_report(root, coverage, issues, scenarios, findings, counts, fraction, evidence, placeholders):
    try:
        report = read(root, 'report.md')
    except FileNotFoundError:
        raise Invalid('report.md is missing') from None
    except OSError as error:
        raise Invalid(f'report.md cannot be read: {error.strerror}') from None
    except ValueError:
        raise Invalid('report.md is not UTF-8') from None
    # Code blocks and comments are never structure. Code spans stay on one line, so a stray
    # backtick cannot swallow a row, and they only matter for links and quoted placeholders.
    blocks = quotations_removed(report)
    prose = re.sub(SPAN, '', blocks)
    try:
        quoted = list(strings_in([coverage, issues]))
    except RecursionError:
        raise Invalid('the JSON files are nested too deeply') from None
    for placeholder in sorted(placeholders):
        # A token the page really showed is quoted in code, or sits inside a longer JSON value.
        require(placeholder not in prose
                or any(placeholder in value and value.strip() != placeholder for value in quoted),
                f'report.md still holds the template placeholder {placeholder}')
    require(mentions(coverage['run_id'], report), f'report.md does not mention the run ID {coverage["run_id"]}')
    source = blocks.split('\n')
    lines = [visible(line) for line in source]
    state = coverage['run_status']
    body = [line.strip() for line in lines if line.strip() and not line.lstrip().startswith('#')]
    require(body and re.match(rf'[*_`]*{state}(?![A-Za-z0-9-])', body[0]),
            f'report.md summary line must start with the run status {state}')

    tally = {status: re.compile(rf'(?<![A-Za-z0-9_/-]){re.escape(status)}[*_`]*[ \t]*[:：]?[ \t]*[*_`]*(\d+)(?!{EDGE})') for status in STATUSES}
    tallies = [line for line in lines if all(pattern.search(line) for pattern in tally.values())]
    require(tallies, 'report.md needs a coverage line that states ' + ', '.join(f'{status} n' for status in STATUSES))
    fractions = 0
    for line in tallies:
        end = 0
        for status in STATUSES:
            match = tally[status].search(line)
            require((match[1].lstrip('0') or '0') == str(counts[status]),
                    f'report.md coverage line must state "{status} {counts[status]}"')
            end = max(end, match.end())
        shown = re.search(r'(?<![A-Za-z0-9_/-])(\d+/\d+|N/A)(?![A-Za-z0-9_/-])', line[end:])
        require(not shown or shown[1] == fraction,
                f'report.md coverage line must state the conclusive fraction {fraction} after the counts')
        fractions += bool(shown)
    require(fractions, f'report.md coverage line must state the conclusive fraction {fraction} after the counts')

    def split(line):
        # Drop one outer pipe on each side. A second one is an empty cell and shifts the columns.
        inner = re.sub(r'(?<!\\)\|$', '', line.strip().removeprefix('|'))
        # A table splits at pipes before it reads links, so reduce links cell by cell.
        return [visible(cell).strip() for cell in re.split(r'(?<!\\)\|', inner)]

    rows, width, tabled = {}, None, set()
    for number, line in enumerate(source):
        pipes = len(re.findall(r'(?<!\\)\|', line))
        # Outside a table a pipe quoted in a code span is only text.
        loose = len(re.findall(r'(?<!\\)\|', re.sub(SPAN, '', line)))
        below = ''.join(source[number + 1:number + 2])
        heading = pipes and '|' in below and re.fullmatch(r'[ \t|:-]*-[ \t|:-]*', below)
        if not line.strip() or not pipes and not width:
            width = None  # a blank line ends a table, and so does a pipe-less line when no header set a width
        if not line.strip() or not (line.lstrip().startswith('|') or loose >= 4 or width or heading):
            continue  # not in a table, no leading pipe and too narrow to hold a status
        if width or heading:
            tabled.add(number)  # a real table row, so a line of dashes below it is no underline
        # Drop one outer pipe on each side. A second one is an empty cell and shifts the columns.
        plain = split(line)
        cells = [cell.strip('*_`') for cell in plain]
        key = plain[0] if plain[0] in scenarios else cells[0]
        # A header opens a table and sits on a delimiter row with pipes. A bare --- is a rule.
        if width is None and heading:
            width = len(split(below))
            continue
        if width is None:
            width = 0  # a table without a header, or the delimiter row itself
        # A renderer drops cells beyond the header's, and anything linked in them.
        require(not width or len(plain) <= width, f'report.md table row {key} has more cells than its header')
        if key in scenarios:
            require(key not in rows, f'report.md has more than one table row for {key}')
            rows[key] = cells
        else:
            require(len(cells) < 5 or not any(re.match(rf'{re.escape(status)}(?![A-Za-z0-9/-])', cells[4])
                                              for status in STATUSES[:4]),
                    f'report.md table row {key} shows a scenario status but is not in coverage.json')
    for key, scenario in scenarios.items():
        require(key in rows, f'report.md has no coverage table row for {key}')
        status = scenario['status']
        require(len(rows[key]) > 4 and re.match(rf'{re.escape(status)}(?![A-Za-z0-9/-])', rows[key][4]),
                f'report.md row {key} must begin its fifth cell with the status {status}')

    # A line underlined with = or - is a heading too. Present it the way the # form reads.
    titles = []
    for number, line in enumerate(lines):
        under = re.fullmatch(r' {0,3}(?:=+|-+)[ \t]*', ''.join(lines[number + 1:number + 2]))
        if under and line.strip() and number not in tabled and not re.match(r' {0,3}#', line):
            first = number
            while first and lines[first - 1].strip() and not re.match(r' {0,3}(?:#|[-=]+[ \t]*$)', lines[first - 1]):
                first -= 1
            line = '# ' + ' '.join(part.strip() for part in lines[first:number + 1])
        titles.append(line)
    heads = {}
    for line in titles:
        match = re.match(rf' {{0,3}}#+\s+[*_`]*([A-Za-z0-9_-]+)(?![A-Za-z0-9_-])([^A-Za-z0-9\n]*)'
                         rf'({"|".join(VERDICTS)})(?![A-Za-z0-9-])', line)
        # With the template's separator any first word is an ID. With another separator only a
        # word that mixes letters and digits is, so "3. CONFIRMED" and "Issues: CONFIRMED" stay free.
        if match and ('·' in match[2] or re.search('[A-Za-z]', match[1]) and re.search(r'\d', match[1])):
            require(match[1] in findings, f'report.md heading presents {match[1]} as an issue that issues.json lacks')
        match = re.match(r' {0,3}#+\s+[*_`]*([A-Za-z0-9_-]+)(?![A-Za-z0-9_-])', line)
        if match and match[1] in findings:
            heads.setdefault(match[1], []).append(line)
    for key, issue in findings.items():
        # Sub-headings may start with the ID too. Exactly one heading states the verification.
        titled = [line for line in heads.get(key, ())
                  if re.match(rf' {{0,3}}#+\s+[*_`]*{re.escape(key)}[\W_]*(?:{"|".join(VERDICTS)})(?![A-Za-z0-9-])', line)]
        require(len(titled) == 1,
                f'report.md needs exactly one heading that starts with the issue ID {key} and its verification')
        verdict = issue['verification']
        require(re.match(rf' {{0,3}}#+\s+[*_`]*{re.escape(key)}[\W_]*{verdict}(?![A-Za-z0-9-])', titled[0]),
                f'report.md heading for {key} must read "{key} · {verdict}" before the title')

    shown, defined, targets, external = link_targets(blocks)
    external |= loads(re.sub(r'\\[\\\[\]<>!]', 'x', surely_quoted_removed(report)))
    # A viewer may fetch a remote image as soon as the report opens. The address itself can be
    # sensitive, so it is not echoed.
    require(not external, f'report.md has {len(external)} image or link definition target(s) outside the run '
                          'directory. Write an address as plain text, a code span or an ordinary link')
    for name in evidence:
        require(name in shown, f'report.md does not link {name} with an inline image or a link that has text')
    for target in sorted(targets):
        # A line such as "[error]: Failed" is a link definition and renders as nothing.
        inside(root, target, 'report.md link' if target in shown or target not in defined else
               'report.md has a line that reads as a link definition (quote such text in a code span), and its target')


def unreferenced(root, evidence):
    """What the run left behind that neither JSON file lists as evidence. A linked trace keeps
    its whole tree. A directory that cannot be read, or is a link, is listed with a slash."""
    keep = set(ARTIFACTS) | set(evidence)
    trees = tuple('/'.join(name.split('/')[:2]) + '/' for name in evidence
                  if name.startswith('traces/') and name.count('/') > 1)
    extra = []

    def unreadable(error):
        extra.append(Path(error.filename).relative_to(root).as_posix() + '/')
    for folder, folders, names in os.walk(root, onerror=unreadable):
        for name in folders:
            if Path(folder, name).is_symlink():
                extra.append(Path(folder, name).relative_to(root).as_posix() + '/')
        for name in names:
            relative = Path(folder, name).relative_to(root).as_posix()
            if relative not in keep and not relative.startswith(trees):
                extra.append(relative)
    return sorted(extra)


def optional(row, key, where):
    require(row[key] is None or isinstance(row[key], str) and row[key].strip(),
            f'{where} {key} must be a non-blank string or null')


def check(root, placeholders=(), sample_id=None):
    root = root.resolve()
    coverage, issues = load(root, 'coverage.json'), load(root, 'issues.json')
    fields(coverage, COVERAGE_FIELDS, 'coverage.json')
    fields(issues, ('schema_version', 'run_id', 'issues'), 'issues.json')
    require(coverage['schema_version'] == '1.0' and issues['schema_version'] == '1.0',
            'schema_version must be "1.0" in both files')
    run_id = text(coverage, 'run_id', 'coverage.json')
    require(run_id == issues['run_id'], 'run_id differs between files')
    require(run_id != sample_id, f'run_id {run_id} is the template sample, use the ID of this run')
    choice(coverage, 'mode', MODES, 'coverage.json')
    text(coverage, 'target', 'coverage.json')
    text(coverage, 'stop_reason', 'coverage.json')
    scope = coverage['scope']
    fields(scope, ('includes', 'exclusions', 'origins', 'role'), 'scope')
    for name in ('includes', 'exclusions', 'origins'):
        strings(scope, name, 'scope')
    optional(scope, 'role', 'scope')
    environment, budget = coverage['environment'], coverage['budget']
    fields(environment, ('os', 'browser', 'cli_version'), 'environment')
    for name in ('os', 'browser', 'cli_version'):
        optional(environment, name, 'environment')
    version = environment['cli_version']
    fields(budget, (*BUDGET_NUMBERS, 'estimated'), 'budget')
    for name in BUDGET_NUMBERS:
        value = budget[name]
        require(isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < math.inf,
                f'budget {name} must be a number of zero or more')
    require(isinstance(budget['estimated'], bool), 'budget estimated must be true or false')
    require(moment(coverage, 'started_at') <= moment(coverage, 'ended_at'),
            'coverage.json ended_at is earlier than started_at')
    scenarios = index(coverage['scenarios'], SCENARIO_FIELDS, 'scenario')
    findings = index(issues['issues'], ISSUE_FIELDS, 'issue')
    shared = sorted(scenarios.keys() & findings.keys())
    require(not shared, f'{shared[0] if shared else ""} is both a scenario ID and an issue ID')

    for key, issue in findings.items():
        where = f'issue {key}'
        for name in ('title', 'category', 'impact', 'expected', 'expectation_source', 'actual'):
            text(issue, name, where)
        choice(issue, 'severity', SEVERITIES, where)
        verdict = choice(issue, 'verification', VERDICTS, where)
        strings(issue, 'scenario_ids', where, nonempty=True)
        strings(issue, 'steps', where, nonempty=True, unique=False)  # a step may recur
        strings(issue, 'preconditions', where)
        strings(issue, 'limitations', where)
        trials = issue['attempts']
        require(isinstance(trials, list) and trials, f'{where} records no attempt')
        for number, trial in enumerate(trials, 1):
            fields(trial, ('session', 'result', 'note'), f'{where} attempt {number}')
            require(trial['session'] == ('initial' if number == 1 else 'fresh'),
                    f'{where} attempts must be one "initial" session followed by "fresh" sessions')
            choice(trial, 'result', RESULTS, f'{where} attempt {number}')
            text(trial, 'note', f'{where} attempt {number}')
        seen = [trial['result'] == 'observed' for trial in trials]
        counter = issue['counterevidence']
        require(counter is None or isinstance(counter, str),
                f'{where} counterevidence must be a string or null')
        if verdict == 'CONFIRMED':
            require(issue['evidence'], f'{where} is CONFIRMED without evidence')
            require(seen[0] and any(seen[1:]),
                    f'{where} is CONFIRMED without "observed" in both the initial and a fresh session')
        if verdict == 'REJECTED':
            require(counter and counter.strip(), f'{where} is REJECTED without counterevidence')
            # A deviation seen twice is real. If only the expectation is in doubt it stays open.
            require(not (seen[0] and any(seen[1:])),
                    f'{where} is REJECTED although "observed" in the initial and a fresh session, use UNVERIFIED')

    counts = Counter()
    for key, scenario in scenarios.items():
        where = f'scenario {key}'
        for name in ('feature', 'case', 'expected', 'expectation_source', 'reason'):
            text(scenario, name, where)
        status = choice(scenario, 'status', STATUSES, where)
        actual = scenario['actual']
        require(actual is None or isinstance(actual, str), f'{where} actual must be a string or null')
        require(status not in ('PASS', 'FAIL') or actual and actual.strip(),
                f'{where} is {status} without an observed result in actual')
        counts[status] += 1
        verdicts = set()
        for ref in strings(scenario, 'issue_ids', where):
            require(ref in findings, f'{where} links unknown issue {ref}')
            require(key in findings[ref]['scenario_ids'], f'issue {ref} does not link back to scenario {key}')
            verdicts.add(findings[ref]['verification'])
        require((status == 'FAIL') == ('CONFIRMED' in verdicts),
                f'{where}: FAIL needs a linked CONFIRMED issue, and a CONFIRMED issue needs FAIL')
        require('UNVERIFIED' not in verdicts or status == 'BLOCKED',
                f'{where} links an UNVERIFIED issue and must be BLOCKED')
    for key, issue in findings.items():
        for ref in issue['scenario_ids']:
            require(ref in scenarios, f'issue {key} links unknown scenario {ref}')
            require(key in scenarios[ref]['issue_ids'], f'scenario {ref} does not link back to issue {key}')

    evidence = []
    for kind, rows in (('scenario', scenarios), ('issue', findings)):
        for key, row in rows.items():
            for name in strings(row, 'evidence', f'{kind} {key}'):
                parts = name.split('/')
                require(parts[0] in EVIDENCE_DIRS and len(parts) > 1
                        and not {'', '.', '..'}.intersection(parts)
                        and '\\' not in name and ':' not in name,
                        f'{kind} {key} evidence must be a relative path under {", ".join(EVIDENCE_DIRS)}')
                inside(root, name, 'evidence')
                evidence.append(name)

    done = counts['PASS'] + counts['FAIL']
    total = done + counts['BLOCKED'] + counts['UNTESTED']
    state = choice(coverage, 'run_status', ('COMPLETE', 'PARTIAL', 'BLOCKED'), 'coverage.json')
    expected = 'BLOCKED' if not done else 'COMPLETE' if done == total else 'PARTIAL'
    require(state == expected,
            f'run_status {state} does not fit {done} conclusive of {total} scenarios, which is {expected}')
    require(not done or version, 'PASS or FAIL results need environment cli_version')
    require(not done or budget['used_actions'] >= 1, 'PASS or FAIL results need budget used_actions above zero')
    fraction = f'{done}/{total}' if total else 'N/A'
    check_report(root, coverage, issues, scenarios, findings, counts, fraction, evidence, placeholders)
    extra = unreferenced(root, evidence)
    return {'counts': {status: counts[status] for status in STATUSES}, 'conclusive': fraction,
            'issues': dict(Counter(issue['verification'] for issue in findings.values())),
            'unreferenced_files': len(extra), 'unreferenced_sample': extra[:20]}


def main(arguments):
    sys.stderr.reconfigure(errors='backslashreplace')
    if sys.version_info < (3, 10):
        print('check.py needs Python 3.10 or newer. Record that the checker did not run.', file=sys.stderr)
        return 2
    if len(arguments) != 1:
        print('Usage: check.py RUN_DIRECTORY', file=sys.stderr)
        return 2
    try:
        placeholders = set(re.findall(r'\{[^{}\n]+\}', (TEMPLATES / 'report.md').read_text(encoding='utf-8')))
        sample_id = json.loads((TEMPLATES / 'coverage.json').read_text(encoding='utf-8'))['run_id']
    except (OSError, ValueError, KeyError) as error:
        print(f'check.py cannot read its templates ({error}). Record that the checker did not run.',
              file=sys.stderr)
        return 2
    try:
        root = Path(arguments[0])
        found = bool(arguments[0]) and root.is_dir()
    except (OSError, ValueError):
        found = False
    if not found:
        print('check.py: RUN_DIRECTORY is not a directory. Usage: check.py RUN_DIRECTORY', file=sys.stderr)
        return 2
    try:
        print(json.dumps(check(root, placeholders, sample_id)))
    except Invalid as error:
        print(f'Invalid QA output: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
