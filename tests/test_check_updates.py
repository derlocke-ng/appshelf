"""Offline tests for the repository maintenance script."""

import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib import import_module
from unittest.mock import Mock, patch


checker = import_module('build-aux.check_updates')


class CheckUpdatesTests(unittest.TestCase):
    def test_discovers_nested_sources_and_deduplicates_actions(self):
        names = [name for kind, name, pin in checker.dependencies()]
        self.assertEqual(names, sorted(set(names)))
        self.assertNotIn('derlocke-ng/appshelf', names)
        self.assertTrue({
            'dbus-python', 'pyxdg', 'ftputil', 'desktop-entry-lib', 'requests',
            'certifi', 'charset-normalizer', 'idna', 'urllib3',
            'plougher/squashfs-tools', 'ip7z/7zip', 'boostorg/boost', 'mhx/dwarfs',
            'ericniebler/range-v3', 'greg7mdp/parallel-hashmap', 'nemtrif/utfcpp',
            'nlohmann/json', 'actions/checkout', 'actions/upload-artifact',
            'actions/download-artifact',
        }.issubset(names))

    def test_action_pin_needs_version_comment(self):
        line = '  - uses: actions/checkout@' + 'a' * 40
        self.assertEqual(list(checker.actions(line + ' # v1.2.3')), [('github', 'actions/checkout', 'v1.2.3')])
        with self.assertRaises(ValueError):
            list(checker.actions(line))

    def test_git_pin_resolves_release_tag_before_comparing(self):
        tags = [{'name': '4.7.5', 'commit': {'sha': 'abc'}}]
        with patch.object(checker, 'fetch', side_effect=[tags, [{'tag_name': '5.0.0'}]]):
            row = checker.check('git', 'plougher/squashfs-tools', 'abc')
        self.assertIn('`4.7.5` | `5.0.0` | Stable', row)
        with patch.object(checker, 'fetch', side_effect=[tags, [{'tag_name': '4.7.10'}]]):
            self.assertIsNone(checker.check('git', 'plougher/squashfs-tools', 'abc'))
        with patch.object(checker, 'fetch', return_value=tags), self.assertRaises(ValueError):
            checker.check('git', 'plougher/squashfs-tools', 'unknown')

    def test_ignore_minor_patch_older_and_calendar_versions(self):
        for name, old, new in [
            ('boostorg/boost', '1.87.0', 'boost-1.93.0'),
            ('ip7z/7zip', '26.06', '27.01'),
            ('mhx/dwarfs', 'v0.15.10', 'v0.16.0'),
            ('actions/checkout', 'v7.0.1', 'v7.0.2'),
            ('nemtrif/utfcpp', 'v4.0.9', 'v3.0.1'),
        ]:
            with self.subTest(name=name), patch.object(checker, 'fetch', return_value=[{'tag_name': new}]):
                self.assertIsNone(checker.check('github', name, old))
        with patch.object(checker, 'fetch', return_value={'info': {'version': '2026.1.1'}}):
            self.assertIsNone(checker.check('pypi', 'certifi', '2025.9.9'))

    def test_lts_preferred_even_when_regular_version_is_newer(self):
        releases = [
            {'tag_name': 'v7.0.0-lts', 'draft': True},
            {'tag_name': 'v6.0.0', 'name': 'v6.0.0 LTS', 'prerelease': True},
            {'tag_name': 'v5.0.1', 'name': 'Update to Node 24 LTS'},
            {'tag_name': 'v4.0.0-lts'},
            {'tag_name': 'v4.1.0', 'name': 'v4.1.0 (LTS)'},
            {'tag_name': 'v4.2.0rc1-lts'},
        ]
        with patch.object(checker, 'fetch', return_value=releases):
            row = checker.check('github', 'test/project', 'v3.3.2')
            self.assertIn('`v4.1.0` | LTS', row)
            self.assertIn('/releases/tag/v4.1.0', row)
            self.assertIsNone(checker.check('github', 'test/project', 'v4.0.0-lts'))

    def test_lts_tag_and_stable_fallback(self):
        with patch.object(checker, 'fetch', return_value=[{'tag_name': 'v5.0.0-lts'}]):
            self.assertIn('`v5.0.0-lts` | LTS', checker.check('github', 'test/project', '4.0'))
        releases = [{'tag_name': 'v5.0.1', 'body': 'Uses Node LTS'}, {'tag_name': 'v6.0.0rc1'}]
        with patch.object(checker, 'fetch', return_value=releases):
            self.assertIn('`v5.0.1` | Stable', checker.check('github', 'test/project', '4.0'))

    def test_same_major_produces_identical_notification(self):
        def monthly(tag):
            with patch.object(checker, 'fetch', return_value=[{'tag_name': tag}]):
                return checker.check('github', 'nemtrif/utfcpp', 'v4.0.9', series_only=True)

        self.assertIn('`4.x` | `5.x` | Stable', monthly('v5.0.1'))
        self.assertEqual(monthly('v5.0.1'), monthly('v5.2.4'))
        self.assertNotEqual(monthly('v5.0.1'), monthly('v6.0.0'))

    def test_no_report_for_current_older_or_prerelease(self):
        pins = [('pypi', 'requests', '2.10.0')]
        for version in ('2.10.0', '2.9.0', '2.10.1', '2.12.0', '3.0.0rc1'):
            output = Mock()
            with patch.object(checker, 'dependencies', return_value=pins), \
                    patch.object(checker, 'fetch', return_value={'info': {'version': version}}), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(checker.main(output), 0)
            output.write_text.assert_called_once_with('', encoding='utf-8')

    def test_only_newer_versions_in_report(self):
        pins = [('github', 'actions/checkout', 'v7.0.1'), ('pypi', 'requests', '2.32.5')]
        responses = [[{'tag_name': 'v7.0.1'}], {'info': {'version': '3.0.2'}}]
        output = Mock()
        with patch.object(checker, 'dependencies', return_value=pins), \
                patch.object(checker, 'fetch', side_effect=responses), redirect_stdout(io.StringIO()):
            self.assertEqual(checker.main(output), 0)
        report = output.write_text.call_args.args[0]
        self.assertNotIn('actions/checkout', report)
        self.assertIn('| [requests](https://pypi.org/project/requests/3.0.2/) | `2.32.5` | `3.0.2` | Stable |', report)

    def test_failed_checks_do_not_publish_partial_results(self):
        pins = [('pypi', 'first', '1.0'), ('pypi', 'second', '1.0')]
        for failure in (TimeoutError(), {}, {'info': {'version': '2.0', 'yanked': True}}):
            output = Mock()
            with patch.object(checker, 'dependencies', return_value=pins), \
                    patch.object(checker, 'fetch', side_effect=[{'info': {'version': '2.0'}}, failure]), \
                    redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(checker.main(output), 1)
            self.assertIn('second', errors.getvalue())
            output.write_text.assert_not_called()

    def test_only_github_receives_token(self):
        with patch.dict(os.environ, GH_TOKEN='fixture'), \
                patch.object(checker, 'urlopen', side_effect=lambda *a, **k: io.BytesIO(b'{}')) as get:
            checker.fetch('https://pypi.org/pypi/requests/json')
            checker.fetch('https://api.github.com/repos/actions/checkout/releases/latest')
        pypi, github = [call.args[0] for call in get.call_args_list]
        self.assertIsNone(pypi.get_header('Authorization'))
        self.assertEqual(github.get_header('Authorization'), 'Bearer fixture')
        self.assertNotIn('Authorization', github.headers)  # Do not forward on redirects.
