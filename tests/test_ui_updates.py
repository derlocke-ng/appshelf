"""Run with tests/run-ui-tests.sh to get a private Flatpak, home and display."""
import gettext
import os
import shlex
import shutil
import tempfile
import threading
import time
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

ISOLATED = os.environ.get('GEARLEVER_TEST_HOME') == os.environ.get('HOME', '')
if ISOLATED:
    import gi

    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Gio, GLib, Gtk

    gettext.install('gearlever')
    Gio.Resource.load(str(Path.home() / 'gearlever.gresource'))._register()

    from src.lib import terminal
    from src.lib.ini_config import Config
    from src.main import GearleverApplication
    from src.models.GithubUpdater import GithubRateLimitError, GithubUpdater
    from src.models.Models import InternalError
    from src.models.Settings import Settings
    from src.models.StaticFileUpdater import StaticFileUpdater
    from src.providers.AppImageProvider import TrashUnavailable
    from src.providers.providers_list import appimage_provider


@unittest.skipUnless(ISOLATED, 'Run tests/run-ui-tests.sh to generate the AppImages')
class ExtractionTests(unittest.TestCase):
    def check_extraction(self, filename, magic, helpers):
        image = Path('releases', filename).resolve()
        offset = int(terminal.sandbox_sh(['get_appimage_offset', str(image)]))
        with image.open('rb') as file:
            self.assertEqual(file.read(4), b'\x7fELF')
            file.seek(offset)
            self.assertEqual(file.read(len(magic)), magic)

        app = appimage_provider.create_list_element_from_file(Gio.File.new_for_path(str(image)))
        # Run the actual helpers. A successful unsquashfs fallback would
        # otherwise hide a broken or missing 7zz binary.
        with patch.object(terminal, 'sandbox_sh', wraps=terminal.sandbox_sh) as run:
            appimage_provider.refresh_data(app)
        self.assertEqual([call.args[0][0] for call in run.call_args_list], helpers)
        self.assertEqual((app.name, app.version), ('Beta', '2.0.0'))
        self.assertEqual(Path(app.extracted.icon_file.get_path()).read_bytes(),
                         Path('AppDir/fixture.png').read_bytes())

    def test_squashfs_with_7zz(self):
        self.check_extraction('Beta-2.0.0.AppImage', b'hsqs', ['dwarfsck', '7zz', '7zz'])

    @unittest.skipUnless(Path('releases/DwarFS.AppImage').is_file(), 'Requires mkdwarfs on the host')
    def test_dwarfs_with_elf_offset(self):
        self.check_extraction('DwarFS.AppImage', b'DWARFS', ['dwarfsck', 'dwarfsextract'])

    def test_multiple_launchers_match_image_and_have_a_stable_fallback(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ('showfoto', 'digikam'):
            (root / f'org.kde.{name}.desktop').write_text(
                f'[Desktop Entry]\nType=Application\nName={name}\nExec={name}\n')
        for filename, expected in [('digiKam-8.8.0-Qt6.AppImage', 'digikam'),
                                   ('ShowFoto.appimage', 'showfoto'), ('unknown.AppImage', 'digikam')]:
            with self.subTest(filename=filename):
                entry = appimage_provider._select_desktop_entry(str(root), filename)
                self.assertEqual(entry.getName(), expected)

    def test_diricon_extension_and_supplied_window_class_survive_install(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        bundle = root / 'metadata'
        bundle.mkdir()
        self.enterContext(patch.object(terminal, 'host_sh', return_value=''))
        self.enterContext(patch.object(appimage_provider, 'user_desktop_files_path', str(root / 'applications')))
        self.enterContext(patch.object(appimage_provider, '_get_appimages_default_destination_path',
                                       return_value=str(root / 'AppImages')))
        self.enterContext(patch.object(appimage_provider, '_extract_appimage', return_value=str(bundle)))
        for ext, icon, wm_class in [('png', 'AppDir/fixture.png', 'example-window'),
                                    ('svg', 'src/assets/App-image-logo-bw.svg', '')]:
            with self.subTest(ext=ext):
                shutil.copyfile(icon, bundle / '.DirIcon')
                desktop = (f'[Desktop Entry]\nType=Application\nName=Example-{ext}\n'
                           'Exec=/usr/bin/env PROFILE="two words" AppRun --one key=value %U\nIcon=fixture\n')
                if wm_class:
                    desktop += f'StartupWMClass={wm_class}\n'
                (bundle / 'fixture.desktop').write_text(desktop)
                path = shutil.copy('releases/Alpha-1.0.AppImage', root)
                app = appimage_provider.create_list_element_from_file(Gio.File.new_for_path(path), return_new_el=True)
                appimage_provider.install_file(app)
                installed = Path(app.desktop_entry.getIcon())
                self.assertEqual(installed.suffix, '.' + ext)
                self.assertEqual(installed.read_bytes(), Path(icon).read_bytes())
                self.assertEqual(app.desktop_entry.get('StartupWMClass'), wm_class)
                self.assertEqual(shlex.split(app.desktop_entry.getExec()),
                                 ['env', 'PROFILE=two words', 'DESKTOPINTEGRATION=1', app.file_path,
                                  '--one', 'key=value', '%U'])

    def test_desktop_with_flags_and_url_placeholder_and_malformed_file(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        bundle = root / 'metadata'
        bundle.mkdir()
        self.enterContext(patch.object(terminal, 'host_sh', return_value=''))
        self.enterContext(patch.object(appimage_provider, 'user_desktop_files_path', str(root / 'applications')))
        self.enterContext(patch.object(appimage_provider, '_get_appimages_default_destination_path',
                                       return_value=str(root / 'AppImages')))
        self.enterContext(patch.object(appimage_provider, '_extract_appimage', return_value=str(bundle)))
        desktop = bundle / 'ai.opencode.desktop.desktop'
        desktop.write_text('[Desktop Entry]\nName=OpenCode\nExec=AppRun --no-sandbox %U\nTerminal=false\n'
                           'Type=Application\nIcon=ai.opencode.desktop\nStartupWMClass=ai.opencode.desktop\n'
                           'X-AppImage-Version=1.18.2\nMimeType=x-scheme-handler/opencode;\nCategories=Development;\n')
        path = shutil.copy('releases/Alpha-1.0.AppImage', root)
        app = appimage_provider.create_list_element_from_file(Gio.File.new_for_path(path), return_new_el=True)
        appimage_provider.install_file(app)
        self.assertEqual(app.exec_arguments, '--no-sandbox %U')
        self.assertEqual(app.version, '1.18.2')
        original = Path(app.desktop_file_path).read_bytes()
        desktop.write_text('Exec=AppRun\n')
        with self.assertLogs(level='ERROR'), self.assertRaisesRegex(InternalError, 'valid desktop entry'):
            appimage_provider.reload_metadata(app)
        self.assertEqual(Path(app.desktop_file_path).read_bytes(), original)
        self.assertTrue(Path(app.file_path).exists())


class Releases(SimpleHTTPRequestHandler):
    """Hold GET requests so navigation tests never depend on download speed."""

    def do_GET(self):
        self.server.downloads.append(self.path)
        if not self.server.resume.wait(timeout=15):
            self.send_error(504)
            return
        if self.server.fail_first and len(self.server.downloads) == 1:
            self.send_error(503)
            return
        try:
            super().do_GET()
        except (BrokenPipeError, ConnectionResetError):
            # The cancellation test closes the socket before the body is sent.
            pass

    def log_message(self, *args):
        pass


@unittest.skipUnless(ISOLATED, 'Run tests/run-ui-tests.sh to isolate the test installation')
class UpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # No host processes or desktop database to refresh in this sandbox.
        cls.enterClassContext(patch('src.lib.terminal.host_sh', return_value=''))
        cls.app = GearleverApplication('test', str(Path.cwd()))
        cls.app.register(None)

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(appimage_provider, 'user_desktop_files_path',
                                       str(self.root / 'applications')))
        Settings.settings.set_string('appimages-default-folder', str(self.root / 'AppImages'))
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Releases, directory='releases'))
        self.server.downloads = []
        self.server.resume = threading.Event()
        self.server.fail_first = False
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.resume.set)
        self.app.activate()
        self.win = self.app.win
        self.addCleanup(self.win.destroy)
        self.apps = self.win.installed_apps_list
        self.details = self.win.app_details

    def wait_for(self, condition, description):
        deadline = time.monotonic() + 10
        while not condition():
            if time.monotonic() >= deadline:
                self.fail(f'Timed out waiting for {description}')
            if not GLib.MainContext.default().iteration(False):
                time.sleep(0.005)

    def click(self, button):
        self.assertTrue(button.get_visible())
        self.assertTrue(button.is_sensitive())
        button.emit('clicked')

    def prepare_updates(self):
        for name in ('Alpha', 'Beta'):
            path = shutil.copy(Path('releases') / f'{name}-1.0.AppImage', self.root)
            app = appimage_provider.create_list_element_from_file(Gio.File.new_for_path(str(path)))
            appimage_provider.install_file(app)
            Config.set_app_update_config(app, StaticFileUpdater, {'url': f'{self.url}/{name}-2.0.0.AppImage'})
        self.apps.refresh_list()
        self.assertEqual(self.versions(), {'Alpha': '1.0', 'Beta': '1.0'})

    def versions(self):
        return {app.name: app.version for app in appimage_provider.list_installed()}

    def test_in_place_integration_and_update_preserve_paths_with_spaces(self):
        destination = self.root / 'Apps and Games'
        destination.mkdir()
        Settings.settings.set_string('appimages-default-folder', str(destination))
        launchers = self.root / 'Menu Entries'
        appimage_provider.user_desktop_files_path = str(launchers)
        path = destination / 'Keep This Name.AppImage'
        shutil.copy('releases/Alpha-1.0.AppImage', path)
        original_inode = path.stat().st_ino
        image = Gio.File.new_for_path(str(path))
        app = appimage_provider.create_list_element_from_file(image)
        self.assertFalse(appimage_provider.is_installed(app))
        appimage_provider.install_file(app)
        self.assertEqual(app.file_path, str(path))
        self.assertEqual(path.stat().st_ino, original_inode)
        self.assertEqual([p for p in destination.iterdir() if p.is_file()], [path])
        launcher = Path(app.desktop_file_path)
        self.assertEqual(launcher.parent, launchers)
        self.assertTrue(appimage_provider.is_installed(appimage_provider.create_list_element_from_file(image)))
        self.assertIn(str(path), shlex.split(app.desktop_entry.getExec()))
        Settings.settings.set_string('appimages-default-folder', str(self.root / 'Other'))
        new_file = shutil.copy('releases/Alpha-2.0.0.AppImage', self.root)
        updated = appimage_provider.install_update(app, new_file)
        self.assertEqual((updated.file_path, updated.desktop_file_path), (str(path), str(launcher)))
        self.assertEqual(self.versions(), {'Alpha': '2.0.0'})

    def test_same_executable_in_two_launchers_appears_once(self):
        self.prepare_updates()
        app = next(a for a in appimage_provider.list_installed() if a.name == 'Alpha')
        original = Path(app.desktop_file_path)
        other = original.with_name('ZZZ Extra Launcher.desktop')
        other.write_text('\n'.join(line for line in original.read_text().splitlines()
                                    if not line.startswith('X-AppImage-Name=')))
        original.with_name('Malformed.desktop').write_text('[Desktop Entry]\nName=Bad\nTryExec=/tmp/missing\nExec="bad\n')
        with self.assertLogs(level='WARNING'):
            apps = appimage_provider.list_installed()
        self.assertEqual(len(apps), 2)
        self.assertIn(str(original), [a.desktop_file_path for a in apps])
        self.assertTrue(other.is_file())

    def test_launcher_without_tryexec_is_skipped_quietly(self):
        self.prepare_updates()
        folder = Path(appimage_provider.user_desktop_files_path)
        (folder / 'File With A Space.desktop').write_text('[Desktop Entry]\nType=Application\nName=Other\nExec=true\n')
        with self.assertNoLogs(level='DEBUG'):
            self.assertEqual(self.versions(), {'Alpha': '1.0', 'Beta': '1.0'})

    def test_missing_installed_icon_never_unpackages_on_list_refresh(self):
        self.prepare_updates()
        app = appimage_provider.list_installed()[0]
        Path(app.desktop_entry.getIcon()).unlink()
        with patch.object(appimage_provider, '_load_appimage_metadata') as extract:
            self.apps.refresh_list()
            self.assertEqual(len(self.apps.installed_apps_list_rows), 2)
            self.assertEqual(appimage_provider.get_icon(app).get_icon_name(), 'gl-application-x-executable-symbolic')
            extract.assert_not_called()

    def test_identical_copies_prefer_the_selected_installation(self):
        self.prepare_updates()
        alpha, beta = sorted(appimage_provider.list_installed(), key=lambda app: app.name)
        shutil.copyfile(alpha.file_path, beta.file_path)
        with patch('src.providers.AppImageProvider.filecmp.cmp') as compare:
            selected = appimage_provider.create_list_element_from_file(Gio.File.new_for_path(beta.file_path))
            compare.assert_not_called()
        self.assertEqual(selected.file_path, beta.file_path)
        self.assertEqual(selected.desktop_file_path, beta.desktop_file_path)
        self.assertEqual(Config.get_app_update_config(selected)['url'], f'{self.url}/Beta-2.0.0.AppImage')

    def test_external_folder_filter_compares_paths_not_just_filenames(self):
        self.prepare_updates()
        destination = self.root / 'Other'
        destination.mkdir()
        for app in appimage_provider.list_installed():
            shutil.copy(app.file_path, destination)
        Settings.settings.set_string('appimages-default-folder', str(destination))
        Settings.settings.set_boolean('manage-files-outside-default-folder', False)
        self.addCleanup(Settings.settings.reset, 'manage-files-outside-default-folder')
        self.assertEqual(appimage_provider.list_installed(), [])

    def test_file_names_avoid_hidden_files_and_duplicate_extensions(self):
        entry = Mock()
        entry.getName.return_value = 'Tool.AppImage'
        filename = appimage_provider._new_filename
        self.assertEqual(filename(entry, 'local.appimage', '1.0', self.root), 'Tool.AppImage')
        (self.root / 'Tool.AppImage').touch()
        self.assertEqual(filename(entry, 'local.appimage', '1.0', self.root), 'Tool_1_0.AppImage')
        entry.getName.return_value = '!!!'
        self.assertEqual(filename(entry, 'Example.AppImage', None, self.root), 'Example.AppImage')
        entry.getName.return_value = 'Neovim'
        entry.getTerminal.return_value = True
        entry.getExec.return_value = '/usr/bin/nvim %F'
        Settings.settings.set_boolean('exec-as-name-for-terminal-apps', True)
        self.addCleanup(Settings.settings.reset, 'exec-as-name-for-terminal-apps')
        self.assertEqual(filename(entry, 'local.appimage', None, self.root), 'nvim')

    def test_update_keeps_cleared_arguments_and_quoted_environment(self):
        self.prepare_updates()
        app = next(a for a in appimage_provider.list_installed() if a.name == 'Alpha')
        Config.set_app_config(app, {'default_exec_arguments': '--previous-default'})
        app.exec_arguments = ''
        app.env_variables.append('MY_PROFILE=two words')
        appimage_provider.update_desktop_file(app)
        app = next(a for a in appimage_provider.list_installed() if a.name == 'Alpha')
        new_file = shutil.copy('releases/Alpha-2.0.0.AppImage', self.root)
        updated = appimage_provider.install_update(app, new_file)
        self.assertEqual(updated.exec_arguments, '')
        self.assertIn('MY_PROFILE=two words', shlex.split(updated.desktop_entry.getExec()))
        self.assertIn('DESKTOPINTEGRATION=1', shlex.split(updated.desktop_entry.getExec()))

    def test_external_replacement_updates_version_without_rewriting_launcher(self):
        self.prepare_updates()
        app = next(a for a in appimage_provider.list_installed() if a.name == 'Alpha')
        launcher = Path(app.desktop_file_path)
        original = launcher.read_bytes()
        appimage_provider.refresh_data(app)
        with patch.object(terminal, 'sandbox_sh', wraps=terminal.sandbox_sh) as run:
            with patch('os.chmod') as chmod:
                app.set_trusted()
                chmod.assert_not_called()
            self.assertEqual(self.versions()['Alpha'], '1.0')
            run.assert_not_called()
            shutil.copyfile('releases/Alpha-2.0.0.AppImage', app.file_path)
            self.assertEqual(self.versions(), {'Alpha': '2.0.0', 'Beta': '1.0'})
            run.reset_mock()
            self.assertEqual(self.versions()['Alpha'], '2.0.0')
            run.assert_not_called()
        appimage_provider.refresh_data(app)
        self.assertEqual(app.version, '2.0.0')
        self.assertEqual(app.desktop_entry.getTryExec(), app.file_path)
        self.assertEqual(launcher.read_bytes(), original)

    @unittest.skipUnless(Path('releases/DwarFS.AppImage').is_file(), 'Requires mkdwarfs on the host')
    def test_external_replacement_reads_dwarfs_version(self):
        self.prepare_updates()
        app = next(a for a in appimage_provider.list_installed() if a.name == 'Beta')
        shutil.copyfile('releases/DwarFS.AppImage', app.file_path)
        self.assertEqual(self.versions(), {'Alpha': '1.0', 'Beta': '2.0.0'})

    def test_reload_preserves_launch_options_and_source_after_replacement(self):
        self.prepare_updates()
        app = next(a for a in appimage_provider.list_installed() if a.name == 'Alpha')
        app.exec_arguments = "--ozone-platform=wayland --profile 'two words' %U"
        app.env_variables.append('MY_DISPLAY=wayland-1')
        appimage_provider.update_desktop_file(app)
        source = dict(Config.get_app_update_config(app))
        Config.set_app_config(app, {'website': self.url})
        image, launcher = Path(app.file_path), Path(app.desktop_file_path)
        shutil.copyfile('releases/Alpha-2.0.0.AppImage', image)
        before = image.stat()
        # A change of default folder must not move an already integrated app.
        Settings.settings.set_string('appimages-default-folder', str(self.root / 'New'))
        appimage_provider.reload_metadata(app)
        appimage_provider.refresh_data(app)
        self.assertEqual((app.file_path, app.desktop_file_path), (str(image), str(launcher)))
        self.assertEqual(image.stat().st_ino, before.st_ino)
        self.assertEqual(app.version, '2.0.0')
        self.assertEqual(app.size, before.st_size)
        self.assertEqual(app.desktop_entry.getTryExec(), str(image))
        reloaded = next(a for a in appimage_provider.list_installed() if a.name == 'Alpha')
        self.assertEqual(reloaded.desktop_entry.get('X-AppImage-Version'), '2.0.0')
        self.assertEqual(reloaded.exec_arguments, "--ozone-platform=wayland --profile 'two words' %U")
        self.assertIn('MY_DISPLAY=wayland-1', reloaded.env_variables)
        self.assertEqual(dict(Config.get_app_update_config(reloaded)), source)
        self.assertEqual(Config.get_app_config(reloaded)['website'], self.url)

    def test_metadata_extraction_failure_keeps_installation_and_settings(self):
        self.prepare_updates()
        app = appimage_provider.list_installed()[0]
        source = dict(Config.get_app_update_config(app))
        image, launcher = Path(app.file_path), Path(app.desktop_file_path)
        original = launcher.read_bytes()
        with patch.object(appimage_provider, '_extract_appimage', side_effect=OSError('bad metadata')), \
                self.assertLogs(level='ERROR'), self.assertRaises(OSError):
            appimage_provider.reload_metadata(app)
        self.assertEqual(app.file_path, str(image))
        self.assertTrue(image.is_file())
        self.assertEqual(launcher.read_bytes(), original)
        self.assertEqual(dict(Config.get_app_update_config(app)), source)

    def open_details(self, name):
        row = next(r for r in self.apps.installed_apps_list_rows if r._app.name == name)
        self.apps.installed_apps_list.emit('row-activated', row)
        self.wait_for(lambda: self.details.title.get_text() == name, f'{name} details')

    def test_selecting_default_requires_explicit_save_to_remove_source(self):
        self.prepare_updates()
        self.open_details('Alpha')
        self.wait_for(self.details.update_action_button.is_sensitive, 'first check')
        app = self.details.app_list_element
        selector = self.details.update_url_source
        initial = selector.get_selected()
        saved = dict(Config.get_app_update_config(app))
        selector.set_selected(0)
        self.assertEqual(dict(Config.get_app_update_config(app)), saved)
        self.assertTrue(self.details.update_url_save_btn.is_sensitive())
        self.assertFalse(self.details.update_action_button.get_visible())
        selector.set_selected(initial)
        self.assertEqual(self.details.update_manager.form_row.get_text(), saved['url'])
        self.assertFalse(self.details.update_url_save_btn.is_sensitive())
        selector.set_selected(0)
        self.click(self.details.update_url_save_btn)
        self.assertNotIn('manager', Config.get_app_update_config(app))
        self.assertFalse(self.details.update_url_save_btn.is_sensitive())
        self.assertNotIn(app.file_path, self.apps.available)

    def test_invalid_source_keeps_working_settings_and_hides_stale_update(self):
        self.prepare_updates()
        self.open_details('Alpha')
        self.wait_for(self.details.update_action_button.is_sensitive, 'first check')
        app = self.details.app_list_element
        saved = dict(Config.get_app_update_config(app))
        self.details.update_manager.form_row.set_text('wrong')
        self.assertFalse(self.details.update_action_button.get_visible())
        with patch.object(self.details, 'show_update_error_dialog') as alert:
            self.click(self.details.update_url_save_btn)
            alert.assert_called_once()
        self.assertEqual(dict(Config.get_app_update_config(app)), saved)
        self.assertTrue(self.details.update_url_save_btn.is_sensitive())

    def test_no_match_does_not_hide_other_updates_and_can_recover(self):
        self.prepare_updates()
        with patch.object(StaticFileUpdater, 'is_update_available', side_effect=[None, True, True]):
            self.click(self.apps.updates_btn)
            self.wait_for(lambda: not self.apps.checking, 'bulk check')
            self.assertEqual(self.apps.updates_btn.get_label(), self.apps.CHECK_FAILED_LABEL)
            self.assertEqual([m.el.name for m in self.apps.available.values()], ['Beta'])
            alpha = next(r for r in self.apps.installed_apps_list_rows if r._app.name == 'Alpha')
            self.assertIn('Release file not found', alpha.update_version.get_label())
            self.assertEqual(alpha.get_tooltip_text(), 'Release file not found')
            self.open_details('Alpha')
            self.wait_for(self.details.update_action_button.is_sensitive, 'recovered release')
            self.click(self.win.left_button)
            self.assertFalse(self.apps.check_failures)
            self.assertEqual(len(self.apps.available), 2)
            self.assertTrue(all(not r.get_tooltip_text() for r in self.apps.installed_apps_list_rows))

    def test_dismissing_remove_and_failed_trash_never_assume_deletion(self):
        self.prepare_updates()
        self.open_details('Alpha')
        app = self.details.app_list_element
        with patch('src.AppDetails.Adw.MessageDialog') as dialog, \
                patch.object(appimage_provider, 'uninstall') as uninstall:
            self.click(self.details.primary_action_button)
            self.wait_for(lambda: dialog.return_value.present.called, 'remove confirmation')
            prompt = dialog.return_value
            prompt.set_close_response.assert_called_once_with('cancel')
            prompt.set_default_response.assert_called_once_with('cancel')
            _, respond, target, permanent = prompt.connect.call_args.args
            self.assertIs(target, app)
            self.assertFalse(permanent)
            respond(prompt, 'cancel', target, permanent)
            uninstall.assert_not_called()
            with self.assertLogs(level='ERROR'):
                uninstall.side_effect = TrashUnavailable('No trash')
                respond(prompt, 'remove', target, permanent)
            self.wait_for(lambda: dialog.call_count == 2, 'permanent deletion confirmation')
            uninstall.assert_called_once_with(app, force_delete=False)
            _, respond, target, permanent = prompt.connect.call_args.args
            self.assertTrue(permanent)
            respond(prompt, 'cancel', target, permanent)
            self.assertEqual(uninstall.call_count, 1)
            self.assertTrue(self.details.primary_action_button.is_sensitive())
            self.assertTrue(Path(app.file_path).exists())
            uninstall.side_effect = None
            respond(prompt, 'remove', target, permanent)
            uninstall.assert_called_with(app, force_delete=True)

    def test_installing_one_from_a_batch_prevents_overlap_and_duplicate_installs(self):
        files = [Gio.File.new_for_path(shutil.copy(f'releases/{name}-1.0.AppImage', self.root))
                 for name in ('Alpha', 'Beta')]
        self.assertTrue(self.win.on_selected_local_file(files))
        batch = self.win.multi_install
        self.wait_for(lambda: not batch.loading, 'batch previews')
        row = batch.app_list_box_items[0]
        self.click(row.details_btn)
        self.wait_for(lambda: self.details.title.get_text() == 'Alpha', 'Alpha preview')
        install = appimage_provider.install_file
        resume = threading.Event()
        self.addCleanup(resume.set)

        def delayed(app):
            self.assertTrue(resume.wait(10))
            install(app)

        with patch.object(appimage_provider, 'install_file', side_effect=delayed) as calls:
            self.click(self.details.primary_action_button)
            self.click(self.win.left_button)
            self.assertFalse(batch.install_all_btn.is_sensitive())
            resume.set()
            self.wait_for(batch.install_all_btn.is_sensitive, 'first installation')
            self.assertEqual(row.update_version.get_label(), 'Installed')
            batch.on_dialog_response(None, 'confirm', Gtk.CheckButton(active=True), batch._batch)
            self.wait_for(lambda: not batch.installing, 'remaining installation')
            self.assertEqual([call.args[0].name for call in calls.call_args_list], ['Alpha', 'Beta'])
        self.assertEqual(self.versions(), {'Alpha': '1.0', 'Beta': '1.0'})

    def test_batch_continues_after_close_without_using_real_apps(self):
        files = [Gio.File.new_for_path(shutil.copy(f'releases/{name}-1.0.AppImage', self.root))
                 for name in ('Alpha', 'Beta')]
        self.assertTrue(self.win.on_selected_local_file(files))
        batch = self.win.multi_install
        self.wait_for(lambda: not batch.loading, 'batch previews')
        install = appimage_provider.install_file
        started = threading.Event()
        resume = threading.Event()
        self.addCleanup(resume.set)

        def delayed(app):
            started.set()
            self.assertTrue(resume.wait(10))
            install(app)

        with patch.object(appimage_provider, 'install_file', side_effect=delayed), \
                patch('src.lib.utils.send_notification') as notify:
            batch.on_dialog_response(None, 'confirm', Gtk.CheckButton(active=True), batch._batch)
            self.wait_for(started.is_set, 'batch launch')
            self.click(self.win.left_button)
            self.assertFalse(self.win.open_url_button.is_sensitive())
            self.win.close()
            self.assertFalse(self.win.get_visible())
            self.assertIn(self.win, self.app.get_windows())
            resume.set()
            self.wait_for(lambda: self.win not in self.app.get_windows(), 'batch completion')
            notify.assert_called_once()
        self.assertEqual(self.versions(), {'Alpha': '1.0', 'Beta': '1.0'})

    def test_rate_limit_shows_retry_time_without_hiding_other_updates(self):
        self.prepare_updates()
        limit = GithubRateLimitError(time.time() + 120)
        with patch.object(StaticFileUpdater, 'is_update_available', side_effect=[limit, True, limit]), \
                patch.object(self.details, 'show_update_error_dialog') as dialog:
            self.click(self.apps.updates_btn)
            self.wait_for(lambda: not self.apps.checking, 'bulk check')
            self.assertEqual(self.apps.updates_btn.get_label(), str(limit))
            self.assertTrue(self.apps.update_all_btn.get_visible())
            self.assertEqual([m.el.name for m in self.apps.available.values()], ['Beta'])
            self.open_details('Alpha')
            update = self.details.update_action_button
            self.wait_for(lambda: update.get_label() == str(limit), 'GitHub retry time')
            self.assertFalse(update.is_sensitive())
            dialog.assert_not_called()

    def test_details_check_removes_a_stale_bulk_update(self):
        self.prepare_updates()
        with patch.object(StaticFileUpdater, 'is_update_available', side_effect=[True, True, False]):
            self.click(self.apps.updates_btn)
            self.wait_for(lambda: not self.apps.checking, 'bulk check')
            self.assertEqual(len(self.apps.available), 2)
            self.open_details('Alpha')
            self.wait_for(lambda: self.details.update_action_button.get_label() ==
                          self.details.UPDATE_NOT_AVAIL_BTN_LABEL, 'newer result')
            self.click(self.win.left_button)
            self.assertEqual([m.el.name for m in self.apps.available.values()], ['Beta'])

    def test_github_channel_and_filename_survive_metadata_reload(self):
        self.prepare_updates()
        self.open_details('Alpha')
        self.wait_for(self.details.update_action_button.is_sensitive, 'first check')
        selector = self.details.update_url_source
        model = selector.get_model()
        with patch.object(GithubUpdater, 'is_update_available', return_value=True) as check:
            selector.set_selected(next(i for i in range(model.get_n_items())
                                       if model.get_string(i) == GithubUpdater.label))
            self.assertFalse(self.details.update_action_button.get_visible())
            check.assert_not_called()
            manager = self.details.update_manager
            manager.repo_url_row.set_text('https://github.com/team/tool/releases/download/twilight/Tool.AppImage')
            self.click(self.details.update_url_save_btn)
            self.wait_for(self.details.update_action_button.is_sensitive, 'channel check')
            self.details._refresh_metadata(self.details.app_list_element)
            self.wait_for(lambda: self.details.update_manager is not manager and
                          self.details.update_action_button.is_sensitive(), 'metadata reload')
            reloaded = self.details.update_manager
            self.assertIsInstance(reloaded, GithubUpdater)
            self.assertEqual(reloaded.repo_url_row.get_text(), 'team/tool')
            self.assertEqual(reloaded.repo_filename_row.get_text(), 'Tool.AppImage')
            self.assertEqual(reloaded.release_tag_row.get_text(), 'twilight')
            self.assertFalse(reloaded.allow_prereleases_row.is_sensitive())
            self.assertEqual(check.call_count, 2)

    def test_single_update_does_not_replace_another_apps_details(self):
        self.prepare_updates()
        self.open_details('Alpha')
        update = self.details.update_action_button
        self.wait_for(lambda: update.get_visible() and update.is_sensitive(), 'Update button')
        self.click(update)
        self.wait_for(lambda: self.server.downloads, 'first download')
        self.click(self.win.left_button)
        self.assertIs(self.win.container_stack.get_visible_child(), self.win.app_lists_stack)
        self.open_details('Beta')
        self.server.resume.set()
        self.wait_for(lambda: not self.win.update_queue.busy, 'single update')
        self.assertEqual(self.versions(), {'Alpha': '2.0.0', 'Beta': '1.0'})
        self.assertIs(self.win.container_stack.get_visible_child(), self.details)
        self.assertEqual(self.details.title.get_text(), 'Beta')
        self.assertEqual(self.details.app_list_element.name, 'Beta')

    def start_bulk_update(self):
        self.prepare_updates()
        self.click(self.apps.updates_btn)
        self.wait_for(self.apps.update_all_btn.get_visible, 'Update all')
        self.click(self.apps.update_all_btn)
        self.wait_for(lambda: self.server.downloads, 'first download')

    def test_update_all_can_be_reopened_without_duplicate_downloads(self):
        self.start_bulk_update()
        self.click(self.win.left_button)
        self.assertIs(self.win.container_stack.get_visible_child(), self.win.app_lists_stack)
        self.click(self.apps.update_all_btn)
        self.assertIs(self.win.container_stack.get_visible_child(), self.win.multi_update)
        self.server.resume.set()
        self.wait_for(lambda: not self.win.update_queue.busy, 'bulk updates')
        self.assertCountEqual(self.server.downloads, ['/Alpha-2.0.0.AppImage', '/Beta-2.0.0.AppImage'])
        self.assertEqual(self.versions(), {'Alpha': '2.0.0', 'Beta': '2.0.0'})
        self.click(self.win.left_button)
        self.assertFalse(self.apps.update_all_btn.get_visible())

    def test_close_reopen_and_finish_in_background(self):
        self.start_bulk_update()
        self.win.close()
        self.assertFalse(self.win.get_visible())
        self.assertIn(self.win, self.app.get_windows())
        self.app.activate()
        self.assertIs(self.app.win, self.win)
        self.assertTrue(self.win.get_visible())
        self.assertTrue(self.win.update_queue.busy)
        with patch('src.lib.utils.send_notification') as notify:
            self.win.close()
            self.server.resume.set()
            self.wait_for(lambda: self.win not in self.app.get_windows(), 'background completion')
            notify.assert_called_once()
        self.assertEqual(self.versions(), {'Alpha': '2.0.0', 'Beta': '2.0.0'})

    def test_failed_download_does_not_stop_batch_and_can_be_retried(self):
        self.server.fail_first = True
        self.start_bulk_update()
        with self.assertLogs(level='ERROR'):
            self.server.resume.set()
            self.wait_for(lambda: not self.win.update_queue.busy, 'remaining update')
        first, second = self.server.downloads
        self.assertEqual(self.versions(), {
            Path(first).name.split('-')[0]: '1.0',
            Path(second).name.split('-')[0]: '2.0.0',
        })
        self.click(self.win.left_button)
        self.click(self.apps.update_all_btn)
        self.wait_for(lambda: not self.win.update_queue.busy, 'retry')
        self.assertEqual(self.server.downloads, [first, second, first])
        self.assertEqual(self.versions(), {'Alpha': '2.0.0', 'Beta': '2.0.0'})

    def test_cancel_all_keeps_originals_and_permits_retry(self):
        self.start_bulk_update()
        self.click(self.win.multi_update.cancel_update_btn)
        self.server.resume.set()
        self.wait_for(lambda: not self.win.update_queue.busy, 'cancelled downloads')
        self.assertEqual(len(self.server.downloads), 1)
        self.assertEqual(self.versions(), {'Alpha': '1.0', 'Beta': '1.0'})
        self.click(self.win.left_button)
        self.click(self.apps.update_all_btn)
        self.wait_for(lambda: not self.win.update_queue.busy, 'retry after cancellation')
        self.assertEqual(self.versions(), {'Alpha': '2.0.0', 'Beta': '2.0.0'})

    def test_failed_copy_does_not_replace_installed_executable(self):
        self.prepare_updates()
        app = appimage_provider.list_installed()[0]
        installed = Path(app.file_path)
        original = installed.read_bytes()
        source = str(Path('releases') / f'{app.name}-2.0.0.AppImage')
        with patch('src.providers.AppImageProvider.shutil.copyfile', side_effect=OSError('disk full')), \
                self.assertLogs(level='ERROR'), self.assertRaises(OSError):
            appimage_provider.install_update(app, source)
        self.assertEqual(installed.read_bytes(), original)
        self.assertEqual(self.versions(), {'Alpha': '1.0', 'Beta': '1.0'})

    def open_url_preview(self):
        self.server.resume.set()
        self.click(self.win.open_url_button)
        importer = self.win.url_import
        importer.entry.set_text(f'{self.url}/Alpha-1.0.AppImage')
        self.click(importer.download_button)
        self.wait_for(self.details.window_banner.get_revealed, 'source verification')
        return Path(self.details.app_list_element.file_path)

    def test_preview_discarded_on_back(self):
        path = self.open_url_preview()
        self.assertTrue(path.exists())
        self.click(self.win.left_button)
        self.assertFalse(path.exists())
        self.assertEqual(self.versions(), {})

    def test_launch_before_install_uses_host_visible_cache(self):
        path = self.open_url_preview()
        self.details.window_banner.emit('button-clicked')
        self.wait_for(lambda: self.details.title.get_text() == 'Alpha', 'preview metadata')
        with patch.object(terminal, 'host_threaded_sh') as launch:
            self.click(self.details.secondary_action_button)
            launch.assert_called_once()
            self.assertIn(str(path), launch.call_args.args[0])
        self.assertTrue(path.is_relative_to(GLib.get_user_cache_dir()))
        self.assertEqual(path.parent.stat().st_mode & 0o077, 0)
        self.assertTrue(os.access(path, os.X_OK))
        self.assertEqual(path.read_bytes(), Path('releases/Alpha-1.0.AppImage').read_bytes())
        self.assertEqual(self.versions(), {})
        self.click(self.win.left_button)
        self.assertFalse(path.exists())

    def test_url_import_requires_unlock_and_confirmation(self):
        path = self.open_url_preview()
        self.assertFalse(self.details.app_list_element.trusted)
        self.assertFalse(self.details.primary_action_button.is_sensitive())
        self.details.window_banner.emit('button-clicked')
        self.wait_for(lambda: self.details.title.get_text() == 'Alpha', 'extracted app name')
        self.assertEqual(self.versions(), {})
        self.click(self.details.primary_action_button)
        self.wait_for(lambda: self.details.update_url_group is not None, 'integration')
        self.assertFalse(path.exists())
        self.assertEqual(self.versions(), {'Alpha': '1.0'})
        self.assertEqual(self.server.downloads, ['/Alpha-1.0.AppImage'])


if __name__ == '__main__':
    unittest.main()
