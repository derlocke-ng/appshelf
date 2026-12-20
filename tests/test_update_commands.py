"""Update command tests using in-memory fakes for all provider and app operations."""

import gettext
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch

gettext.install('gearlever')

from src.BackgroudUpdatesFetcher import BackgroudUpdatesFetcher
from src.Cli import Cli
from src.models.UpdateManagerChecker import UpdateManagerChecker
from src.providers.AppImageProvider import AppImageUpdateLogic


class TestUpdateCommands(unittest.TestCase):
    def setUp(self):
        self.provider = self.enterContext(patch('src.Cli.appimage_provider'))
        self.provider.is_app_running.return_value = False
        self.managers = []
        for name in ('First', 'Second', 'Third'):
            app = SimpleNamespace(name=name, file_path=f'/{name}.AppImage', external_folder=False, desktop_entry=None)
            manager = Mock(el=app, embedded=False)
            manager.name = 'test'
            manager.is_update_available.return_value = True
            self.managers.append(manager)
        self.provider.list_installed.return_value = [m.el for m in self.managers]
        self.check = self.enterContext(patch.object(UpdateManagerChecker, 'check_url_for_app',
                                                    side_effect=self.managers))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.errors = self.enterContext(redirect_stderr(io.StringIO()))

    def test_remove_all_skips_external_and_missing_apps(self):
        first, external, missing = [manager.el for manager in self.managers]
        external.external_folder = True
        self.provider.is_installed.side_effect = lambda app: app is not missing
        Cli.remove_all(['appshelf', '--remove-all', '-y'])
        self.provider.uninstall.assert_called_once_with(first, force_delete=True)

    def test_remove_refuses_external_apps_even_with_delete(self):
        external = self.managers[0].el
        external.external_folder = True
        with patch.object(Cli, '_get_file_from_args') as get_file, self.assertRaises(SystemExit) as result:
            get_file.return_value.get_path.return_value = external.file_path
            Cli.remove(['appshelf', '--remove', external.file_path, '--delete', '--yes'])
        self.assertEqual(result.exception.code, 1)
        self.assertIn('outside the default', self.errors.getvalue())
        self.provider.uninstall.assert_not_called()

    def integrate(self, name, *flags):
        candidate = SimpleNamespace(name=name, file_path='/new.AppImage', update_logic=None, updating_from=None)
        self.provider.create_list_element_from_file.return_value = candidate
        self.provider.is_installed.return_value = False
        with patch.object(Cli, '_get_file_from_args'), patch.object(Cli, 'ask') as ask:
            Cli.integrate(['appshelf', '--integrate', candidate.file_path, '--yes', *flags])
        ask.assert_not_called()
        self.provider.install_file.assert_called_once_with(candidate)
        return candidate

    def test_unattended_replace_targets_the_matching_installation(self):
        candidate = self.integrate('Second', '--replace')
        self.assertIs(candidate.update_logic, AppImageUpdateLogic.REPLACE)
        self.assertIs(candidate.updating_from, self.managers[1].el)

    def test_unattended_replace_recognizes_old_versioned_names(self):
        old = self.managers[1].el
        old.name = 'Second (1.0)'
        old.desktop_entry = {'X-AppImage-Name': 'Second'}
        self.assertIs(self.integrate('Second', '--replace').updating_from, old)

    def test_replace_refuses_external_or_ambiguous_targets(self):
        self.managers[0].el.external_folder = True
        self.managers[2].el.name = 'Second'
        for name in ('First', 'Second'):
            with self.subTest(name=name), self.assertRaises(SystemExit) as result:
                self.integrate(name, '--replace')
            self.assertEqual(result.exception.code, 1)
        self.provider.install_file.assert_not_called()

    def test_first_integration_does_not_add_version_suffix(self):
        self.assertIsNone(self.integrate('New').update_logic)

    def test_name_conflict_defaults_to_keeping_both(self):
        candidate = self.integrate('Second')
        self.assertIs(candidate.update_logic, AppImageUpdateLogic.KEEP)
        self.assertIsNone(candidate.updating_from)

    def update_single(self, *flags):
        image = Mock()
        image.get_path.return_value = self.managers[0].el.file_path
        with patch.object(Cli, '_get_file_from_args', return_value=image):
            Cli.update(['appshelf', '--update', image.get_path(), *flags])

    def test_single_current_app_skips_prompt_and_download(self):
        self.managers[0].is_update_available.return_value = False
        with patch.object(Cli, 'ask') as ask:
            self.update_single()
        ask.assert_not_called()
        self.managers[0].is_update_available.assert_called_once()
        self.provider.update_from_url.assert_not_called()
        self.assertIn('No updates available for /First.AppImage', self.output.getvalue())

    def test_single_missing_release_is_an_error(self):
        self.managers[0].is_update_available.return_value = None
        with self.assertRaises(SystemExit) as result:
            self.update_single('--yes')
        self.assertEqual(result.exception.code, 1)
        self.provider.update_from_url.assert_not_called()
        self.assertIn('No matching release file', self.errors.getvalue())

    def test_single_available_release_is_checked_and_downloaded_once(self):
        self.update_single('--yes')
        self.managers[0].is_update_available.assert_called_once()
        self.provider.update_from_url.assert_called_once()
        self.assertIn('First.AppImage updated successfully', self.output.getvalue())

    def test_force_still_allows_single_file_redownload(self):
        self.provider.is_app_running.return_value = True
        self.managers[0].is_update_available.return_value = False
        self.update_single('--force', '-y')
        self.managers[0].is_update_available.assert_not_called()
        self.provider.update_from_url.assert_called_once()

    def test_bulk_update_checks_once_and_continues_after_errors(self):
        self.managers[0].is_update_available.side_effect = OSError('check failed')
        self.provider.update_from_url.side_effect = [OSError('download failed'), self.managers[2].el]
        with self.assertRaises(SystemExit) as result:
            Cli.update(['gearlever', '--update', '--all', '-y'])
        self.assertEqual(result.exception.code, 1)
        self.assertEqual(self.check.call_count, 3)
        for manager in self.managers:
            manager.is_update_available.assert_called_once()
        self.assertEqual(self.provider.update_from_url.call_count, 2)
        self.assertIn('check failed', self.errors.getvalue())
        self.assertIn('download failed', self.errors.getvalue())
        self.assertIn('Third.AppImage updated successfully', self.output.getvalue())

    def test_cancelled_and_running_apps_are_not_reported_as_updated(self):
        self.provider.is_app_running.side_effect = [True, False, False]
        self.provider.update_from_url.side_effect = [None, self.managers[2].el]
        with self.assertRaises(SystemExit):
            Cli.update(['gearlever', '--update', '--all', '--yes'])
        self.assertIn('First.AppImage was skipped', self.output.getvalue())
        self.assertIn('Update cancelled for /Second.AppImage', self.errors.getvalue())
        self.assertEqual(self.output.getvalue().count('updated successfully'), 1)

    def test_json_stays_parseable_on_partial_failure(self):
        self.check.side_effect = [ValueError('bad source'), *self.managers[1:]]
        Cli.list_updates(['gearlever', '--list-updates', '--json'])
        data = json.loads(self.output.getvalue())
        self.assertEqual(data['schema_version'], 1)
        self.assertEqual([app['name'] for app in data['updates']], ['Second', 'Third'])
        self.assertIn('bad source', self.errors.getvalue())

    def test_background_check_continues_after_invalid_source(self):
        self.check.side_effect = [ValueError('bad source'), *self.managers[1:]]
        with patch('src.BackgroudUpdatesFetcher.AppImageProvider', return_value=self.provider), \
                patch('src.BackgroudUpdatesFetcher.sandbox_sh') as notify, self.assertLogs(level='ERROR'):
            BackgroudUpdatesFetcher.fetch()
        notify.assert_called_once()
        self.assertEqual(notify.call_args.args[0][:2], ['notify-send', '2 updates available'])
