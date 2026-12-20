"""First-run settings and background checks with no real desktop notifications."""
import configparser
import gettext
import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

gettext.install('gearlever')

from src.Cli import Cli
from src.WelcomeScreen import WelcomeScreen
from src.lib.ini_config import Config
from src.models.AppListElement import InstalledStatus
from src.models.Settings import Settings
from src.models.UpdateManagerChecker import UpdateManagerChecker
from src.preferences import Preferences
from src.providers.AppImageProvider import AppImageListElement, AppImageProvider, TrashUnavailable
from gi.repository import Gio, GLib, Gtk


class FirstRunTests(unittest.TestCase):
    def test_write_creates_missing_config_directory_and_allows_later_writes(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / 'missing' / 'config' / 'appshelf.conf'
        self.enterContext(patch.object(Config, 'path', str(path)))
        self.enterContext(patch.object(Config, 'parser', configparser.ConfigParser()))
        self.assertFalse(Config.exists())
        Config.write()
        self.assertTrue(path.is_file())
        Config.parser['DEFAULT']['fetch-updates-in-background'] = 'yes'
        Config.write()
        saved = configparser.ConfigParser()
        saved.read(path)
        self.assertTrue(saved.getboolean('DEFAULT', 'fetch-updates-in-background'))


class AppImageFolderTests(unittest.TestCase):
    def setUp(self):
        self.settings = self.enterContext(patch.object(Settings, 'settings'))
        self.alert = self.enterContext(patch('src.preferences.Adw.AlertDialog'))
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'Apps & Games'
        self.folder.mkdir()
        self.dialog = Mock()
        self.dialog.select_folder_finish.return_value = Gio.File.new_for_path(str(self.folder))

    def test_welcome_accepts_writable_location_outside_home(self):
        screen = Mock(location_template='<b>{location}</b>')
        screen.update_location_label.side_effect = lambda path: WelcomeScreen.update_location_label(screen, path)
        WelcomeScreen.on_select_default_location_response(screen, self.dialog, None)
        self.settings.set_string.assert_called_once_with('appimages-default-folder', str(self.folder))
        screen.location_label.set_label.assert_called_once_with(f'<b>{self.folder.parent}/Apps &amp; Games</b>')
        self.alert.assert_not_called()

    def test_unwritable_location_shows_feedback_and_keeps_settings(self):
        for view in (WelcomeScreen, Preferences):
            with self.subTest(view=view), patch('src.preferences.os.access', return_value=False):
                screen = Mock(settings=self.settings)
                self.alert.reset_mock()
                view.on_select_default_location_response(screen, self.dialog, None)
                self.alert.return_value.present.assert_called_once_with(screen)
                self.settings.set_string.assert_not_called()

    def test_cancellation_keeps_settings_without_an_alert(self):
        self.dialog.select_folder_finish.side_effect = GLib.Error.new_literal(
            Gtk.DialogError.quark(), 'Cancelled', Gtk.DialogError.DISMISSED)
        Preferences.on_select_default_location_response(Mock(settings=self.settings), self.dialog, None)
        self.settings.set_string.assert_not_called()
        self.alert.assert_not_called()


class RemovalTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.image = self.root / 'Tool.AppImage'
        self.launcher = self.root / 'tool.desktop'
        self.icon = self.root / '.icons' / 'tool.png'
        self.icon.parent.mkdir()
        for path in (self.image, self.launcher, self.icon):
            path.touch()
        entry = Mock()
        entry.getFileName.return_value = str(self.launcher)
        entry.getIcon.return_value = str(self.icon)
        entry.get.return_value = 'Tool'
        self.app = AppImageListElement(
            name='Tool', description='', provider='AppImage', installed_status=InstalledStatus.INSTALLED,
            file_path=str(self.image), desktop_file_path=str(self.launcher), desktop_entry=entry)
        self.provider = AppImageProvider()
        self.delete_config = self.enterContext(patch.object(Config, 'delete_app_config'))
        gio = self.enterContext(patch('src.providers.AppImageProvider.Gio'))
        self.trash = gio.File.new_for_path.return_value.trash

    def test_unavailable_trash_preserves_the_entire_installation(self):
        self.trash.side_effect = [OSError('Trash unavailable'), False]
        for failure in ('exception', 'false return'):
            with self.subTest(failure=failure), self.assertLogs(level='ERROR'), \
                    self.assertRaisesRegex(TrashUnavailable, 'trash'):
                self.provider.uninstall(self.app)
            self.assertTrue(all(path.is_file() for path in (self.image, self.launcher, self.icon)))
            self.assertIs(self.app.installed_status, InstalledStatus.INSTALLED)
            self.delete_config.assert_not_called()

    def test_explicit_delete_removes_the_installation_and_its_own_icon(self):
        self.provider.uninstall(self.app, force_delete=True)
        self.trash.assert_not_called()
        self.assertFalse(any(path.exists() for path in (self.image, self.launcher, self.icon)))
        self.assertIs(self.app.installed_status, InstalledStatus.NOT_INSTALLED)
        self.delete_config.assert_called_once_with(self.app)

    def test_successful_trash_leaves_custom_icon_alone(self):
        custom = self.root / 'tool.png'
        custom.touch()
        self.app.desktop_entry.getIcon.return_value = str(custom)
        trashed = self.root / 'trashed'
        self.trash.side_effect = lambda _: self.image.rename(trashed)
        self.provider.uninstall(self.app, remove_configuration=False)
        self.assertTrue(trashed.exists())
        self.assertFalse(self.launcher.exists())
        self.assertTrue(custom.is_file())
        self.delete_config.assert_not_called()

    def test_icon_owned_by_another_app_is_preserved(self):
        other = self.icon.with_name('other.svg')
        other.touch()
        self.app.desktop_entry.getIcon.return_value = str(other)
        self.provider.uninstall(self.app, force_delete=True)
        self.assertTrue(other.is_file())


class NixOSLaunchTests(unittest.TestCase):
    def setUp(self):
        self.osinfo = self.enterContext(patch('src.providers.AppImageProvider.get_osinfo', return_value='ID="nixos"'))
        self.which = self.enterContext(patch('src.lib.terminal.host_sh'))
        self.launch = self.enterContext(patch('src.lib.terminal.host_threaded_sh'))
        self.provider = AppImageProvider()
        self.app = AppImageListElement(
            name='Tool', description='', provider='AppImage', trusted=True,
            installed_status=InstalledStatus.INSTALLED, file_path='/My Apps/Tool.AppImage',
            desktop_file_path='/applications/tool.desktop', desktop_entry=Mock())
        self.app.desktop_entry.getExec.return_value = (
            'env DESKTOPINTEGRATION=1 MODE="two words" "/My Apps/Tool.AppImage" --profile "My profile" %U')

    def test_installed_launch_uses_runner_and_preserves_arguments(self):
        self.provider.run(self.app)
        self.which.assert_called_once_with(['which', 'appimage-run'])
        self.launch.assert_called_once_with(
            ['env', 'DESKTOPINTEGRATION=1', 'MODE=two words', 'appimage-run', self.app.file_path,
             '--profile', 'My profile'], callback=self.provider._check_launch_output, return_stderr=True)

    def test_preview_uses_actual_file_and_preserves_arguments(self):
        self.osinfo.return_value = 'NAME=NixOS'
        self.app.installed_status = InstalledStatus.NOT_INSTALLED
        self.app.desktop_entry.getExec.return_value = 'AppRun --flag %u'
        self.provider.run(self.app)
        self.assertEqual(self.launch.call_args.args[0], ['appimage-run', self.app.file_path, '--flag'])

    def test_native_preview_keeps_environment_before_the_executable(self):
        self.osinfo.return_value = 'ID=fedora'
        self.app.installed_status = InstalledStatus.NOT_INSTALLED
        self.app.desktop_entry.getExec.return_value = 'env PROFILE="two words" AppRun --one key=value %U'
        self.provider.run(self.app)
        self.assertEqual(self.launch.call_args.args[0],
                         ['env', 'PROFILE=two words', self.app.file_path, '--one', 'key=value'])

    def test_manually_wrapped_launcher_only_uses_one_runner(self):
        self.app.desktop_entry.getExec.return_value = 'env VAR=test /bin/appimage-run "/My Apps/Tool.AppImage" %F'
        self.provider.run(self.app)
        self.assertEqual(self.launch.call_args.args[0], ['env', 'VAR=test', '/bin/appimage-run', self.app.file_path])

    def test_missing_runner_keeps_native_desktop_launch_available(self):
        self.which.side_effect = [FileNotFoundError(), '/bin/gtk-launch']
        self.provider.run(self.app)
        self.assertEqual(self.launch.call_args.args[0], ['gtk-launch', 'tool.desktop'])

    def test_other_desktops_retain_direct_fallback_without_gtk_launch(self):
        self.osinfo.return_value = 'ID=fedora'
        self.which.side_effect = FileNotFoundError()
        with self.assertLogs(level='WARNING'):
            self.provider.run(self.app)
        self.assertEqual(self.launch.call_args.args[0],
                         ['env', 'DESKTOPINTEGRATION=1', 'MODE=two words', self.app.file_path,
                          '--profile', 'My profile'])

    def test_untrusted_files_do_not_trigger_host_commands(self):
        self.app.trusted = False
        self.provider.run(self.app)
        self.which.assert_not_called()
        self.launch.assert_not_called()


class BackgroundNotificationTests(unittest.TestCase):
    def setUp(self):
        provider = self.enterContext(patch('src.BackgroudUpdatesFetcher.AppImageProvider'))
        provider.return_value.list_installed.return_value = [object()]
        check = self.enterContext(patch.object(UpdateManagerChecker, 'check_url_for_app'))
        check.return_value.is_update_available.return_value = True
        self.run = self.enterContext(patch('src.lib.terminal.subprocess.run'))

    def fetch(self):
        with self.assertRaises(SystemExit) as result:
            Cli.from_options(['appshelf', '--fetch-updates'])
        self.assertEqual(result.exception.code, 0)

    def test_unavailable_notifications_fall_back_to_the_update_count(self):
        for failure in (FileNotFoundError('notify-send'), subprocess.CompletedProcess(
                ['notify-send'], 1, b'', b'Could not connect: Permission denied')):
            with self.subTest(failure=failure), redirect_stdout(io.StringIO()) as output, \
                    self.assertLogs(level='WARNING'):
                self.run.reset_mock()
                self.run.side_effect = [failure]
                self.fetch()
                self.run.assert_called_once()
                self.assertEqual(self.run.call_args.args[0][0], 'notify-send')
                self.assertEqual(output.getvalue().strip(), '1 update available')

    def test_open_action_still_launches_appshelf(self):
        for action in (b'open\n', b'0\n', b'1\n'):
            with self.subTest(action=action):
                self.run.reset_mock()
                self.run.side_effect = [
                    subprocess.CompletedProcess(['notify-send'], 0, action, b''),
                    subprocess.CompletedProcess(['appshelf'], 0, b'', b''),
                ]
                self.fetch()
                self.assertIn('--action=open=Open AppShelf', self.run.call_args_list[0].args[0])
                self.assertEqual([call.args[0][0] for call in self.run.call_args_list], ['notify-send', 'appshelf'])

    def test_dismissal_does_not_open_appshelf(self):
        self.run.return_value = subprocess.CompletedProcess(['notify-send'], 0, b'', b'')
        self.fetch()
        self.run.assert_called_once()
