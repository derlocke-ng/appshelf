"""Prepare AppShelf metadata and GitHub release notes without publishing anything."""
import argparse
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree
from xml.sax.saxutils import escape


MESON = Path('meson.build')
METAINFO = Path('data/io.github.derlocke_ng.AppShelf.metainfo.xml.in')
README = Path('README.md')
INSTALL = '[Installation instructions and permissions](https://github.com/derlocke-ng/appshelf#get-appshelf)'
PARTS = ('major', 'minor', 'patch')


def commit_notes(version):
    try:
        log = subprocess.check_output(
            ['git', 'log', '--no-merges', '-100', '--format=%an%x09%s', f'refs/tags/v{version}..HEAD', '--'],
            text=True, errors='replace', stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        return ''

    notes = []
    for line in log.splitlines():
        author, _, subject = line.partition('\t')
        if re.search(r'\[bot\]|dependabot|renovate', author, re.I):
            continue
        if re.search(r'^(chore|ci|docs|test)(\(.+?\))?:|^(bump|pin|release)\b|'
                     r'commit hash|version pin|AppShelf\.json|JSON config', subject, re.I):
            continue
        subject = re.sub(r'^(feat|fix|perf)(\(.+?\))?!?:\s*', '', subject, flags=re.I).strip()
        if not subject or len(subject) > 160:
            continue
        sentence = subject[0].upper() + subject[1:]
        if sentence[-1] not in '.!?':
            sentence += '.'
        if sentence not in notes:
            notes.append(sentence)
        if len(notes) == 4:
            break
    return ' '.join(notes)


def prepare(bump):
    meson = MESON.read_text()
    xml = METAINFO.read_text()
    release = ElementTree.fromstring(xml).find('releases/release')
    match = re.search(r"\bversion\s*:\s*'(\d+\.\d+\.\d+)'", meson)
    if not match or release is None or release.get('version') != match[1]:
        raise SystemExit('The latest AppStream release must match the X.Y.Z version in meson.build')
    current = match[1]
    if os.getenv('GITHUB_REF_TYPE') == 'tag':
        if bump != 'none' or os.getenv('GITHUB_REF_NAME') != 'v' + current:
            raise SystemExit('Build the existing version from tag v' + current)
    if bump == 'none':
        return release

    parts = list(map(int, current.split('.')))
    index = PARTS.index(bump)
    parts[index] += 1
    parts[index + 1:] = [0] * (2 - index)
    version = '.'.join(map(str, parts))
    note = (os.getenv('RELEASE_NOTES', '').strip() or commit_notes(current)
            or f'AppShelf {version} is now available.')
    date = datetime.now(timezone.utc).date()
    entry = f'''        <release type="stable" version="{version}" date="{date}">
            <description>
                <p>{escape(note)}</p>
            </description>
        </release>'''
    xml = xml.replace('<releases>', '<releases>\n' + entry, 1)
    release = ElementTree.fromstring(xml).find('releases/release')
    if release.get('version') != version:
        raise SystemExit('Could not insert a new AppStream release')

    readme = README.read_text()
    section = re.search(r'(?ms)^## Get AppShelf\n.*?(?=^## |\Z)', readme)
    if not section:
        raise SystemExit('Missing README installation section')
    instructions = re.sub(r'(For version |appshelf-)\d+\.\d+\.\d+(?=,|-x86_64\.flatpak)',
                          rf'\g<1>{version}', section[0])
    README.write_text(readme[:section.start()] + instructions + readme[section.end():])
    MESON.write_text(meson[:match.start(1)] + version + meson[match.end(1):])
    METAINFO.write_text(xml)
    return release


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bump', choices=('none', *PARTS), default='none')
    args = parser.parse_args()
    notes_path = Path(os.environ['RUNNER_TEMP'], 'release-notes.md')
    output = Path(os.environ['GITHUB_OUTPUT'])
    release = prepare(args.bump)
    notes = [''.join(p.itertext()) for p in release.findall('description/p')]
    notes_path.write_text('\n\n'.join([*notes, INSTALL]) + '\n')
    with output.open('a') as out:
        print('version=' + release.get('version'), file=out)
        print('prerelease=' + str(release.get('type') == 'development').lower(), file=out)


if __name__ == '__main__':
    main()
