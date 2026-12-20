"""Offline tests for the metadata prepared by build-aux/release.py."""
import os
import runpy
import tempfile
import unittest
from contextlib import chdir
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree


SCRIPT = Path(__file__).resolve().parents[1] / 'build-aux/release.py'
METAINFO = Path('data/io.github.derlocke_ng.AppShelf.metainfo.xml.in')
MESON = Path('meson.build')
README = Path('README.md')


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(root))
        self.enterContext(patch.dict(os.environ, {'RUNNER_TEMP': root, 'GITHUB_OUTPUT': 'output'}, clear=True))
        self.git = self.enterContext(patch('subprocess.check_output', return_value=''))
        MESON.write_text("project('gearlever', version: '1.2.3', meson_version: '>= 1.0.0')")
        METAINFO.parent.mkdir()
        METAINFO.write_text('''<component>
    <releases>
        <release type="development" version="1.2.3" date="2026-01-01">
            <description><p>First &amp; second.</p><p>Third.</p></description>
        </release>
    </releases>
</component>''')
        README.write_text('''## Get AppShelf
For version 1.2.3, run
sha256sum --check appshelf-1.2.3-x86_64.flatpak.sha256
flatpak install ./appshelf-1.2.3-x86_64.flatpak
## History
For version 1.2.3, see appshelf-1.2.3-x86_64.flatpak.
''')
        self.before = [p.read_text() for p in (MESON, METAINFO, README)]

    def prepare(self, *args):
        with patch('sys.argv', [str(SCRIPT), *args]):
            runpy.run_path(str(SCRIPT), run_name='__main__')
        return Path('release-notes.md').read_text()

    def test_existing_tag_preserves_prerelease_and_sources(self):
        os.environ.update(GITHUB_REF_TYPE='tag', GITHUB_REF_NAME='v1.2.3')
        notes = self.prepare()
        self.assertIn('First & second.\n\nThird.', notes)
        self.assertIn('https://github.com/derlocke-ng/appshelf#get-appshelf', notes)
        self.assertEqual(Path('output').read_text(), 'version=1.2.3\nprerelease=true\n')
        self.assertEqual([p.read_text() for p in (MESON, METAINFO, README)], self.before)
        self.git.assert_not_called()

    def test_mismatch_fails_before_changes(self):
        os.environ.update(GITHUB_REF_TYPE='tag', GITHUB_REF_NAME='v1.2.4')
        with self.assertRaisesRegex(SystemExit, 'tag v1.2.3'):
            self.prepare('--bump', 'none')
        os.environ['GITHUB_REF_TYPE'] = 'branch'
        MESON.write_text(self.before[0].replace('1.2.3', '1.2.4'))
        with self.assertRaisesRegex(SystemExit, 'AppStream'):
            self.prepare('--bump', 'patch')
        self.assertEqual([METAINFO.read_text(), README.read_text()], self.before[1:])
        self.assertFalse(Path('output').exists())

    def test_patch_escapes_notes_and_preserves_history(self):
        text = 'Check A & B for <updates>.'
        os.environ['RELEASE_NOTES'] = text
        today = datetime.now(timezone.utc).date()
        self.assertIn(text, self.prepare('--bump', 'patch'))
        first = ElementTree.parse(METAINFO).find('releases/release')
        self.assertEqual(first.get('type'), 'stable')
        self.assertEqual(first.get('version'), '1.2.4')
        self.assertIn(first.get('date'), {str(today), str(datetime.now(timezone.utc).date())})
        self.assertEqual(first.findtext('description/p'), text)
        self.assertTrue(METAINFO.read_text().endswith(self.before[1].split('<releases>')[1]))
        self.assertEqual(MESON.read_text(), self.before[0].replace('1.2.3', '1.2.4'))
        self.assertEqual(README.read_text(), self.before[2].replace('1.2.3', '1.2.4', 3))
        self.assertEqual(Path('output').read_text(), 'version=1.2.4\nprerelease=false\n')
        self.git.assert_not_called()

    def test_minor_uses_filtered_commit_subjects(self):
        os.environ['RELEASE_NOTES'] = '  '
        self.git.return_value = ('build[bot]\tUpdate dependencies\nDev\tUpdate commit hash in AppShelf.json\n'
                                 'Dev\tRefresh the version pin for DwarFS\n'
                                 'Dev\tfix(ui): allow updates in the background\nDev\tShow errors.\n')
        notes = self.prepare('--bump', 'minor')
        self.assertTrue(notes.startswith('Allow updates in the background. Show errors.\n\n'))
        self.assertIn('refs/tags/v1.2.3..HEAD', self.git.call_args.args[0])
        self.assertIn('version=1.3.0', Path('output').read_text())

    def test_major_without_history_has_fallback(self):
        self.git.side_effect = FileNotFoundError
        self.assertIn('AppShelf 2.0.0 is now available.', self.prepare('--bump', 'major'))
        self.assertIn('version=2.0.0', Path('output').read_text())
