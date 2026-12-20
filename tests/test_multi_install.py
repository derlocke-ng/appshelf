"""Batch installation with a private GTK display and an in-memory provider."""
import gettext
import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

ISOLATED = os.environ.get('GEARLEVER_TEST_HOME') == os.environ.get('HOME', '')
if ISOLATED:
    import gi

    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Gio, GLib, Gtk

    gettext.install('gearlever')
    from src.models.AppListElement import InstalledStatus
    from src.MultiInstall import MultiInstall
    from src.providers.AppImageProvider import AppImageListElement, AppImageUpdateLogic


@unittest.skipUnless(ISOLATED, 'Run tests/run-ui-tests.sh to isolate the GTK display')
class MultiInstallTests(unittest.TestCase):
    def setUp(self):
        self.worker_threads = []
        self.ui_threads = []
        self.provider = self.enterContext(patch('src.MultiInstall.appimage_provider'))
        self.provider.create_list_element_from_file.side_effect = self.create
        self.provider.refresh_data.side_effect = self.refresh
        self.provider.get_icon.side_effect = self.icon
        self.provider.install_file.side_effect = self.install
        self.view = MultiInstall()
        self.finished = Mock()
        self.back = Mock()
        self.view.connect('installation-ended', self.finished)
        self.view.connect('go-back', self.back)
        self.view.progress_bar.connect('notify::fraction', lambda *_: self.ui_threads.append(threading.get_ident()))

    def create(self, file):
        self.worker_threads.append(threading.get_ident())
        name = file.get_basename()
        if name == 'Unreadable':
            raise OSError('Cannot open file')
        status = InstalledStatus.INSTALLED if name == 'Existing' else InstalledStatus.NOT_INSTALLED
        return AppImageListElement(name, '', 'AppImage', status, file.get_path(), desktop_entry=Mock())

    def refresh(self, el):
        self.worker_threads.append(threading.get_ident())
        if el.name == 'Malformed':
            el.desktop_entry = None

    def icon(self, el):
        self.ui_threads.append(threading.get_ident())
        return Gtk.Image()

    def install(self, el):
        self.worker_threads.append(threading.get_ident())
        if el.name == 'Broken':
            el.installed_status = InstalledStatus.INSTALLING
            raise OSError('Disk full')
        el.installed_status = InstalledStatus.INSTALLED

    def wait(self, done):
        deadline = time.monotonic() + 5
        while not done():
            if time.monotonic() > deadline:
                self.fail('Batch operation stalled')
            if not GLib.MainContext.default().iteration(False):
                time.sleep(0.001)

    def load(self, *names):
        files = [Gio.File.new_for_path('/fixtures/' + name) for name in names]
        self.assertTrue(self.view.set_from_local_files(files))
        self.assertFalse(self.view.install_all_btn.get_sensitive())
        self.wait(lambda: not self.view.loading)
        self.assertFalse(self.view.progress_bar.get_visible())

    def confirm(self, response='confirm', verified=True, batch=None):
        box = Gtk.CheckButton(active=verified)
        self.view.on_dialog_response(None, response, box, batch or self.view._batch)

    def test_bad_files_do_not_block_valid_files_or_hide_failures(self):
        with self.assertLogs(level='ERROR'):
            self.load('Unreadable', 'Good', 'Malformed', 'Existing', 'Broken', 'Last')
            self.assertEqual(self.view.status.get_label(), 'Could not read 2 of 6 files')
            first = self.view.app_list_box.get_row_at_index(0)
            self.assertEqual((first.get_title(), first.get_subtitle()), ('Unreadable', 'Cannot open file'))
            self.assertTrue(self.view.install_all_btn.get_sensitive())
            self.confirm()
            self.wait(lambda: not self.view.installing)

        calls = self.provider.install_file.call_args_list
        self.assertEqual([call.args[0].name for call in calls], ['Good', 'Broken', 'Last'])
        self.assertEqual(self.view.summary, '2 installed · 3 failed')
        self.assertIn('Disk full', self.view.app_list_box_items[2].update_version.get_label())
        self.assertEqual(self.view.app_list[2].installed_status, InstalledStatus.ERROR)
        self.assertEqual(self.view.app_list_box_items[-1].update_version.get_label(), 'Installed')
        self.assertFalse(self.view.progress_bar.get_visible())
        self.assertNotIn(threading.get_ident(), self.worker_threads)
        self.assertEqual(set(self.ui_threads), {threading.get_ident()})
        self.finished.assert_called_once_with(self.view)
        self.back.assert_not_called()

    def test_all_invalid_or_already_installed_files_leave_no_pending_work(self):
        with self.assertLogs(level='ERROR'):
            self.load('Unreadable', 'Malformed')
        self.assertEqual(self.view.status.get_label(), 'Could not read 2 of 2 files')
        self.assertFalse(self.view.install_all_btn.get_sensitive())
        self.load('Existing')
        self.assertFalse(self.view.install_all_btn.get_sensitive())
        self.assertEqual(self.view.app_list_box_items[0].update_version.get_label(), 'Already installed')
        self.confirm()
        self.provider.install_file.assert_not_called()

    def test_confirmation_must_apply_to_the_current_selection(self):
        self.view.set_from_local_files([Gio.File.new_for_path('/fixtures/Old')])
        old = self.view._batch
        self.load('New')
        self.assertEqual([app.name for app in self.view.app_list], ['New'])
        self.confirm(batch=old)
        self.confirm(response='cancel')
        self.confirm(verified=False)
        self.provider.install_file.assert_not_called()

    def test_cancel_loading_discards_queued_rows(self):
        old = Gio.File.new_for_path('/fixtures/Old')
        queued = threading.Event()
        post = self.view._loaded

        def notify(*args):
            post(*args)
            queued.set()

        # Queue a result before cancellation without giving GTK a chance to draw it.
        with patch.object(self.view, '_loaded', side_effect=notify):
            self.assertTrue(self.view.set_from_local_files([old]))
            self.assertTrue(queued.wait(3))
        self.view.cancel_loading()
        self.assertFalse(self.view.loading)
        self.assertFalse(self.view.progress_bar.get_visible())
        self.assertFalse(self.view.install_all_btn.get_sensitive())
        self.load('New')
        self.assertEqual([app.name for app in self.view.app_list], ['New'])

    def test_repeated_paths_are_skipped_and_only_name_conflicts_get_a_suffix(self):
        def display_name(el):
            el.name = el.name.split('-')[0]

        self.provider.refresh_data.side_effect = display_name
        self.provider.list_installed.return_value = [SimpleNamespace(name='Old')]
        self.load('Fresh-1', 'Fresh-1', 'Fresh-2', 'Old-3')
        self.assertEqual(self.provider.create_list_element_from_file.call_count, 3)
        self.confirm()
        self.wait(lambda: not self.view.installing)
        self.provider.list_installed.assert_called_once_with()
        self.assertEqual([call.args[0].update_logic for call in self.provider.install_file.call_args_list],
                         [None, AppImageUpdateLogic.KEEP, AppImageUpdateLogic.KEEP])

    def test_slow_install_keeps_gtk_responsive_and_cannot_start_twice(self):
        started = threading.Event()
        resume = threading.Event()
        self.addCleanup(resume.set)

        def delayed_install(app):
            started.set()
            if not resume.wait(3):
                raise TimeoutError('GTK was blocked by installation')
            self.install(app)

        self.provider.install_file.side_effect = delayed_install
        self.load('First', 'Second')
        self.confirm()
        self.wait(started.is_set)
        self.assertTrue(self.view.installing)
        self.confirm()
        self.assertFalse(self.view.set_from_local_files([Gio.File.new_for_path('/fixtures/Other')]))
        GLib.idle_add(resume.set)
        self.wait(lambda: not self.view.installing)
        self.assertEqual(self.provider.install_file.call_count, 2)
        self.assertEqual(self.view.summary, '2 installed · 0 failed')
        self.finished.assert_called_once_with(self.view)
        self.back.assert_called_once_with(self.view, True)
