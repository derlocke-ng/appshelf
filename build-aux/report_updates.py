"""Merge a successful scheduled check into the shared AppShelf issue."""
import argparse
import json
import os
import subprocess
from pathlib import Path


MARKER = '<!-- appshelf-dependency-report -->'
EMPTY = 'No updates reported.'
HEADINGS = {'major': '## Major updates', 'security': '## Upstream security releases'}
HEADERS = {
    'major': '| Dependency | Current | New major | Channel |',
    'security': '| Dependency | Security release |',
}


def table(channel, text):
    if not text:
        return ''
    lines = text.strip().splitlines()
    columns = HEADERS[channel].count('|') - 1
    if (len(lines) < 3 or lines[0] != HEADERS[channel] or lines[1] != '| --- ' * columns + '|'
            or any(not row.startswith('| ') or not row.endswith(' |') or row.count('|') != columns + 1
                   for row in lines[2:])):
        raise ValueError(f'Invalid {channel} report')
    return '\n'.join([*lines[:2], *sorted(set(lines[2:]))])


def sections(body):
    parts = body.replace('\r\n', '\n').rstrip().split('\n\n')
    # The original monthly reporter owned the entire issue.
    if parts == [MARKER + '\nNo new major versions match the LTS preference.']:
        return {'major': '', 'security': ''}
    if len(parts) == 2 and parts[0].startswith(MARKER + '\nNew major versions are available.'):
        return {'major': table('major', parts[1]), 'security': ''}
    if len(parts) != 5 or parts[1::2] != list(HEADINGS.values()):
        raise ValueError('Unrecognized dependency issue format. Leaving the issue unchanged.')
    return {key: '' if text == EMPTY else table(key, text)
            for key, text in zip(HEADINGS, parts[2::2])}


def find_issue(issues):
    pages = json.loads(subprocess.check_output(
        ['gh', 'api', '--paginate', '--slurp', f'{issues}?state=all&per_page=100'], text=True))
    if not pages or not all(isinstance(page, list) for page in pages):
        raise ValueError('Incomplete issue lookup')
    matches = [issue for page in pages for issue in page
               if 'pull_request' not in issue and (issue['user'] or {}).get('login') == 'github-actions[bot]'
               and (issue['body'] or '').startswith(MARKER)]
    if len(matches) > 1:
        raise ValueError('Multiple dependency issues found. Leaving them unchanged.')
    return matches[0] if matches else None


def write(method, path, **fields):
    subprocess.run(['gh', 'api', '--silent', '-X', method, path, '--input', '-'],
                   input=json.dumps(fields), text=True, check=True)


def publish(channel, text):
    report = table(channel, text)
    repo = os.environ['GITHUB_REPOSITORY']
    issues = f'repos/{repo}/issues'
    # The workflow serializes this read/modify/write for both schedules.
    issue = find_issue(issues)
    reports = sections(issue['body']) if issue else {'major': '', 'security': ''}
    if reports[channel] == report:
        return
    added = set(report.splitlines()[2:]) - set(reports[channel].splitlines()[2:])
    reports[channel] = report
    body = (f'{MARKER}\nAppShelf prefers LTS for major updates where available. '
            f'Run the [manual check](https://github.com/{repo}/actions/workflows/dependencies.yml) '
            'for exact versions. No updates are installed automatically.')
    for key, heading in HEADINGS.items():
        body += f'\n\n{heading}\n\n{reports[key] or EMPTY}'

    if not issue:
        write('POST', issues, title='AppShelf dependency updates', body=body,
              assignees=[os.environ['GITHUB_REPOSITORY_OWNER']])
        return

    path = f"{issues}/{issue['number']}"
    write('PATCH', path, body=body, state='open' if any(reports.values()) else 'closed')
    if added and issue['state'] == 'open':
        message = ('New major versions are available.' if channel == 'major'
                   else 'Upstream projects announced new security releases.')
        write('POST', path + '/comments', body=message + ' See the table at the top of this issue.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('channel', choices=HEADINGS)
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    publish(args.channel, args.report.read_text(encoding='utf-8'))
