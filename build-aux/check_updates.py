#!/usr/bin/env python3
"""Report new major versions, preferring releases explicitly marked LTS."""

import argparse
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from packaging.utils import parse_sdist_filename, parse_wheel_filename
from packaging.version import InvalidVersion, Version


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / 'io.github.derlocke_ng.AppShelf.json'
GITHUB = 'https://api.github.com/repos/'
LTS_SUFFIX = re.compile(r'[-.]lts$', re.I)


def sources(module, directory):
    if isinstance(module, str):
        path = directory / module
        module = json.loads(path.read_text())
        directory = path.parent
    for child in module.get('modules', []):
        yield from sources(child, directory)
    for source in module.get('sources', []):
        if 'url' not in source:
            continue
        url = urlsplit(source['url'])
        path = url.path.strip('/')
        if url.hostname == 'files.pythonhosted.org':
            filename = path.split('/')[-1]
            parse = parse_wheel_filename if filename.endswith('.whl') else parse_sdist_filename
            name, version = parse(filename)[:2]
            yield 'pypi', name, str(version)
        elif url.hostname == 'archives.boost.io':
            yield 'github', 'boostorg/boost', path.split('/')[1]
        elif url.hostname == 'github.com':
            if source['type'] == 'git':
                repo = path.removesuffix('.git')
                if repo != 'derlocke-ng/appshelf':
                    yield 'git', repo, source['commit']
            else:
                match = re.fullmatch(
                    r'([^/]+/[^/]+)/(?:releases/download/([^/]+)/.+|archive/refs/tags/([^/]+)\.tar\.gz)',
                    path
                )
                if not match:
                    raise ValueError(f'Unsupported GitHub archive: {path}')
                repo, release, archive = match.groups()
                yield 'github', repo, release or archive
        else:
            raise ValueError(f'Unsupported source: {source["url"]}')


def actions(workflow):
    for line in workflow.splitlines():
        match = re.match(r'^\s*(?:-\s*)?uses:\s+([\w.-]+/[\w.-]+)@[a-f0-9]{40}(.*)$', line)
        if match:
            repo, comment = match.groups()
            if not comment.strip().startswith('#'):
                raise ValueError(f'Missing version comment for {repo}')
            yield 'github', repo, comment.strip()[1:].strip()


def dependencies():
    pins = set(sources(MANIFEST.name, MANIFEST.parent))
    for workflow in (ROOT / '.github/workflows').glob('*.yml'):
        pins.update(actions(workflow.read_text()))
    return sorted(pins, key=lambda pin: pin[1:])


def fetch(url):
    request = Request(url, headers={'User-Agent': 'AppShelf-update-checker'})
    if url.startswith(GITHUB) and os.getenv('GH_TOKEN'):
        request.add_unredirected_header('Authorization', 'Bearer ' + os.environ['GH_TOKEN'])
    with urlopen(request, timeout=20) as response:
        return json.load(response)


def github_target(name):
    # A project's latest regular release can be ahead of its LTS line.
    # Only accept a designation on the release itself, never a mention of
    # another project's LTS runtime in the changelog.
    releases = fetch(f'{GITHUB}{name}/releases?per_page=100')
    project = re.escape(name.split('/')[-1])
    candidates = []
    for release in releases:
        if release.get('prerelease') or release.get('draft'):
            continue
        tag = release['tag_name']
        base = LTS_SUFFIX.sub('', tag)
        try:
            version = Version(base.removeprefix('boost-'))
        except InvalidVersion:
            continue  # Older tags may use a different naming scheme.
        if version.is_prerelease:
            continue
        title = (release.get('name') or '').strip()
        number = re.escape(base.removeprefix('v'))
        label = re.sub(rf'^(?:{project}\s+)?v?{number}\s*[-:]?\s*', '', title, flags=re.I)
        lts = base != tag or label.strip('()[] ').casefold() in ('lts', 'long term support', 'long-term support')
        candidates.append((lts, version, tag))
    if not candidates:
        raise ValueError('No stable release with a recognizable version')
    return max(candidates)  # Prefer LTS, then the highest matching version.


def check(kind, name, pin, *, series_only=False):
    if kind == 'pypi':
        info = fetch(f'https://pypi.org/pypi/{name}/json')['info']
        tag = info['version']
        if info.get('yanked'):
            raise ValueError(f'Latest PyPI release {tag} is yanked')
        latest = Version(tag)
        lts = False  # None of the tracked Python packages publishes an LTS channel.
        url = f'https://pypi.org/project/{name}/'
        if not series_only:
            url += quote(tag, safe='') + '/'
    else:
        if kind == 'git':
            tags = fetch(f'{GITHUB}{name}/tags?per_page=100')
            tag = next((t['name'] for t in tags if t['commit']['sha'] == pin), None)
            if tag is None:
                raise ValueError(f'No release tag for {pin}')
            pin = tag
        lts, latest, tag = github_target(name)
        url = f'https://github.com/{name}/releases'
        if not series_only:
            url += '/tag/' + quote(tag, safe='')

    current = Version(LTS_SUFFIX.sub('', pin.removeprefix('boost-')))
    if name in ('certifi', 'ip7z/7zip') or latest.is_prerelease or latest.major <= current.major:
        return None
    if series_only:
        # A patch to an already reported major must not generate another alert.
        pin, tag = f'{current.major}.x', f'{latest.major}.x'
    channel = 'LTS' if lts else 'Stable'
    return f'| [{name}]({url}) | `{pin}` | `{tag}` | {channel} |'


def main(output, *, series_only=False):
    rows = []
    try:
        pins = dependencies()
    except (OSError, KeyError, TypeError, ValueError) as error:
        print(f'Could not read dependencies: {error}', file=sys.stderr)
        return 1
    for kind, name, pin in pins:
        try:
            row = check(kind, name, pin, series_only=series_only)
        except (OSError, KeyError, TypeError, ValueError) as error:
            print(f'Could not check {name}: {error}', file=sys.stderr)
            return 1
        if row:
            rows.append(row)

    report = ''
    if rows:
        report = '\n'.join([
            '| Dependency | Current | New major | Channel |',
            '| --- | --- | --- | --- |',
            *rows,
            '',
        ])
    output.write_text(report, encoding='utf-8')
    print(f'Checked {len(pins)} dependencies and found {len(rows)} major update{"s" if len(rows) != 1 else ""}.')
    print(report, end='')
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', type=Path)
    parser.add_argument('--series-only', action='store_true', help='Group notifications by major version')
    args = parser.parse_args()
    sys.exit(main(args.report, series_only=args.series_only))
