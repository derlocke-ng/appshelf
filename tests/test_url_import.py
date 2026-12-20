import gettext
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gettext.install('gearlever')

from gi.repository import Adw, Gdk, GLib

from src.lib.utils import has_appimage_header
from src.UrlImport import UrlImport, parse_download_url


DEMO = str(Path(__file__).resolve().parents[1] / 'src/assets/demo.AppImage')


class TestDownloadInput(unittest.TestCase):
    def test_direct_links(self):
        self.assertEqual(parse_download_url(' HTTP://localhost:8080/download '),
                         'http://localhost:8080/download')
        url = 'https://example.org/releases/latest?file=Linux%20AppImage&key=abc'
        self.assertEqual(parse_download_url(url + '#fragment'), url)

    def test_invalid_links(self):
        for url in ('', 'app.AppImage', 'https://', 'http:///file', 'file:///tmp/app',
                    'ftp://example.org', 'https://user:pass@example.org',
                    'https://bad host', 'https://[::', 'https://example.org:65536'):
            with self.subTest(url=url):
                self.assertIsNone(parse_download_url(url))

    def test_check_download_contents(self):
        self.assertTrue(has_appimage_header(DEMO))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'download.AppImage'
            for content in (b'', b'<html>download page</html>', b'\x7fELF', b'\x7fELF' + bytes(8)):
                path.write_bytes(content)
                self.assertFalse(has_appimage_header(path))
            path.write_bytes(b'\x7fELF' + bytes(4) + b'AI\x01')
            self.assertTrue(has_appimage_header(path))


@unittest.skipUnless(Gdk.Display.get_default(), 'Requires a GTK display')
class TestUrlImport(unittest.TestCase):
    def setUp(self):
        Adw.init()
        parent = Adw.Window()
        self.addCleanup(parent.destroy)
        self.open_file = Mock(return_value=True)
        self.ui = UrlImport(parent, self.open_file)
        self.addCleanup(self.ui.cleanup)
        self.addCleanup(self.ui.cancel)
        self.ui.present()
        self.factory = self.enterContext(patch('src.UrlImport.StaticFileUpdater'))
        self.manager = self.factory.return_value
        self.manager.download.return_value = (DEMO, '')
        self.ui.entry.set_text('https://example.org/download')

    def wait_for(self, condition):
        context = GLib.MainContext.default()
        deadline = time.monotonic() + 3
        while not condition():
            if time.monotonic() > deadline:
                self.fail('Timed out waiting for the import dialog')
            context.iteration(False)
            time.sleep(0.001)

    def test_preview_kept_until_navigation(self):
        self.ui.entry.emit('entry-activated')
        self.wait_for(lambda: self.ui.dialog is None)
        self.factory.assert_called_once_with(el=None, embedded='https://example.org/download')
        self.open_file.assert_called_once_with(DEMO)
        self.manager.cleanup.assert_not_called()
        self.ui.cleanup()
        self.manager.cleanup.assert_called_once()

    def test_invalid_link_never_starts_download(self):
        self.ui.entry.set_text('file:///tmp/local.AppImage')
        self.ui.download_button.emit('clicked')
        self.assertTrue(self.ui.error.get_visible())
        self.factory.assert_not_called()

    def test_reject_invalid_content_and_retry(self):
        self.manager.download.side_effect = [(__file__, ''), (DEMO, '')]
        self.ui.download_button.emit('clicked')
        self.wait_for(lambda: self.ui.error.get_visible())
        self.open_file.assert_not_called()
        self.manager.cleanup.assert_called_once()
        self.assertTrue(self.ui.download_button.get_sensitive())
        self.ui.download_button.emit('clicked')
        self.wait_for(lambda: self.ui.dialog is None)
        self.open_file.assert_called_once_with(DEMO)

    def test_cancel_before_result_is_delivered(self):
        self.ui.download_button.emit('clicked')
        self.ui.dialog.close()
        self.ui.present()
        self.wait_for(lambda: self.manager.cleanup.called)
        self.manager.cancel_download.assert_called_once()
        self.open_file.assert_not_called()
        self.assertFalse(self.ui.error.get_visible())

    def test_error_does_not_expose_signed_link(self):
        self.manager.download.side_effect = OSError('URL contains private-parameter')
        self.ui.download_button.emit('clicked')
        self.wait_for(lambda: self.ui.error.get_visible())
        self.assertNotIn('private-parameter', self.ui.error.get_label())
        self.open_file.assert_not_called()
        self.manager.cleanup.assert_called_once()
