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


class TestUpdateCommands(unittest.TestCase):
    def setUp(self):
        self.provider = self.enterContext(patch('src.Cli.appimage_provider'))
        self.provider.is_app_running.return_value = False
        self.managers = []
        for name in ('First', 'Second', 'Third'):
            app = SimpleNamespace(name=name, file_path=f'/{name}.AppImage')
            manager = Mock(el=app, embedded=False)
            manager.name = 'test'
            manager.is_update_available.return_value = True
            self.managers.append(manager)
        self.provider.list_installed.return_value = [m.el for m in self.managers]
        self.check = self.enterContext(patch.object(UpdateManagerChecker, 'check_url_for_app',
                                                    side_effect=self.managers))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.errors = self.enterContext(redirect_stderr(io.StringIO()))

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
