#!/usr/bin/env python3
"""Report new major versions or publisher-announced security releases."""

import argparse
import html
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
SEVEN_ZIP_HISTORY = 'https://www.7-zip.org/history.txt'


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


def github_releases(name):
    candidates = []
    for release in fetch(f'{GITHUB}{name}/releases?per_page=100'):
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
        candidates.append((version, tag, release))
    if not candidates:
        raise ValueError('No stable release with a recognizable version')
    return candidates


def github_target(name):
    # A project's latest regular release can be ahead of its LTS line.
    # Only accept a designation on the release itself, never a mention of
    # another project's LTS runtime in the changelog.
    project = re.escape(name.split('/')[-1])
    candidates = []
    for version, tag, release in github_releases(name):
        title = (release.get('name') or '').strip()
        base = LTS_SUFFIX.sub('', tag)
        number = re.escape(base.removeprefix('v'))
        label = re.sub(rf'^(?:{project}\s+)?v?{number}\s*[-:]?\s*', '', title, flags=re.I)
        lts = base != tag or label.strip('()[] ').casefold() in ('lts', 'long term support', 'long-term support')
        candidates.append((lts, version, tag))
    return max(candidates)  # Prefer LTS, then the highest matching version.


def resolve_pin(kind, name, pin):
    if kind != 'git':
        return pin
    tags = fetch(f'{GITHUB}{name}/tags?per_page=100')
    for tag in tags:
        if tag['commit']['sha'] == pin:
            return tag['name']
    raise ValueError(f'No release tag for {pin}')


def release_text(url):
    # Both publishers host their full release notes outside GitHub.
    with urlopen(url, timeout=20) as response:
        return response.read().decode('utf-8', errors='replace')


def security_notice(text):
    """Match published release announcements. Never copy their prose into an issue."""
    for line in text.splitlines():
        if re.search(r'\b(?:no|without)\s+(?:known\s+)?security\b', line, re.I):
            continue
        if re.search(r'\bsecurity[ -]+(?:fix(?:es)?|updates?|patch(?:es)?|releases?|issues?|vulnerabilit(?:y|ies))\b'
                     r'|^\s*(?:#{1,6}\s+)?security\s*(?::|$)|\bCVE-\d{4}-\d{4,}\b'
                     r'|\bGHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}\b', line, re.I):
            return True
    return False


def security_releases(kind, name, pin):
    current = Version(LTS_SUFFIX.sub('', resolve_pin(kind, name, pin).removeprefix('boost-')))
    # Check every newer stable announcement, even when a later routine
    # release has superseded a patch or the project also publishes LTS.
    history = None
    rows = []
    for version, tag, release in github_releases(name):
        if version <= current:
            continue
        notes = (release.get('name') or '') + '\n' + (release.get('body') or '')
        url = f'https://github.com/{name}/releases/tag/{quote(tag, safe="")}'
        if name == 'ip7z/7zip':
            if history is None:
                parts = re.split(r'(?m)^(\d+\.\d+)[ \t]+\d{4}-\d{2}-\d{2}', release_text(SEVEN_ZIP_HISTORY))
                history = dict(zip(parts[1::2], parts[2::2]))
            notes += '\n' + history[tag]
        elif name == 'boostorg/boost':
            # Boost keeps suffixes such as 1.91.0-1 verbatim in release URLs.
            url = 'https://www.boost.org/releases/' + quote(tag.removeprefix('boost-'), safe='') + '/'
            # The mailing-list invitation below every release mentions
            # "security patches", even when the announcement does not.
            page, footer, _ = release_text(url).partition('<section class="release-detail__bottom-cards"')
            if not footer:
                raise ValueError(f'Could not identify Boost release content for {tag}')
            notes += '\n' + html.unescape(re.sub(r'<[^>]+>', ' ', page))
        if security_notice(notes):
            rows.append(f'| {name} | [{tag}]({url}) |')
    return sorted(set(rows))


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
        pin = resolve_pin(kind, name, pin)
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


def main(output, *, series_only=False, security=False):
    rows = []
    try:
        pins = dependencies()
        if security:
            # Dependabot tracks the exact Python pins in requirements.txt.
            pins = [pin for pin in pins if pin[0] != 'pypi']
    except (OSError, KeyError, TypeError, ValueError) as error:
        print(f'Could not read dependencies: {error}', file=sys.stderr)
        return 1
    for kind, name, pin in pins:
        try:
            if security:
                rows.extend(security_releases(kind, name, pin))
            else:
                row = check(kind, name, pin, series_only=series_only)
                if row:
                    rows.append(row)
        except (OSError, KeyError, TypeError, ValueError) as error:
            print(f'Could not check {name}: {error}', file=sys.stderr)
            return 1
    report = ''
    if rows:
        header = ('| Dependency | Security release |\n| --- | --- |' if security else
                  '| Dependency | Current | New major | Channel |\n| --- | --- | --- | --- |')
        report = '\n'.join([header, *rows, ''])
    output.write_text(report, encoding='utf-8')
    label = 'security announcement' if security else 'major update'
    print(f'Checked {len(pins)} dependencies and found {len(rows)} {label}{"s" if len(rows) != 1 else ""}.')
    print(report, end='')
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--series-only', action='store_true', help='Group notifications by major version')
    mode.add_argument('--security', action='store_true', help='Check upstream security release notices')
    args = parser.parse_args()
    sys.exit(main(args.report, series_only=args.series_only, security=args.security))
