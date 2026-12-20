"""Run with tests/run-ui-tests.sh to get a private Flatpak, home and display."""
import gettext
import os
import shutil
import tempfile
import threading
import time
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ISOLATED = os.environ.get('GEARLEVER_TEST_HOME') == os.environ.get('HOME', '')
if ISOLATED:
    import gi

    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Gio, GLib

    gettext.install('gearlever')
    Gio.Resource.load(str(Path.home() / 'gearlever.gresource'))._register()

    from src.lib import terminal
    from src.lib.ini_config import Config
    from src.main import GearleverApplication
    from src.models.GithubUpdater import GithubRateLimitError
    from src.models.Settings import Settings
    from src.models.StaticFileUpdater import StaticFileUpdater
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

    def open_details(self, name):
        row = next(r for r in self.apps.installed_apps_list_rows if r._app.name == name)
        self.apps.installed_apps_list.emit('row-activated', row)
        self.wait_for(lambda: self.details.title.get_text() == name, f'{name} details')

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
