"""Loopback-only download tests. Run with python3 -m unittest tests.test_download."""

import gettext
import gzip
import io
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests

gettext.install('gearlever')

from src.models.StaticFileUpdater import StaticFileUpdater
from src.models.CodebergUpdater import CodebergUpdater
from src.models.ForgejoUpdater import ForgejoUpdater
from src.models.GithubUpdater import GithubRateLimitError, GithubUpdater
from src.models.GitlabUpdater import GitlabUpdater
from src.models.Models import DownloadInterruptedException


# A binary that happens to contain a zsync-like line must still be downloaded as is.
PAYLOAD = b'\x7fELF\nURL: /wrong-target\n\n' + bytes(range(256)) * 600


class TestGithubChecks(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(GithubUpdater, '_releases', {}))
        self.enterContext(patch.object(GithubUpdater, '_retry_at', 0))
        self.now = self.enterContext(patch('src.models.GithubUpdater.time', return_value=1000))
        self.get = self.enterContext(patch('requests.get'))

    @staticmethod
    def response(status=200, **headers):
        response = requests.Response()
        response.status_code = status
        response.headers.update(headers)
        response._content = b'{"draft":false,"assets":[{"name":"App.AppImage","size":3}]}'
        response._content_consumed = True
        return response

    def test_check_reuses_release_but_compares_current_file(self):
        self.get.return_value = self.response()
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(folder) / 'App.AppImage'
        app = SimpleNamespace(file_path=str(path))
        source = 'gh-releases-zsync|owner|repo|latest|App.AppImage'
        path.write_bytes(b'v1')
        self.assertTrue(GithubUpdater(app, source).is_update_available())
        path.write_bytes(b'v2!')
        self.assertFalse(GithubUpdater(app, source).is_update_available())
        self.get.assert_called_once()
        self.now.return_value += GithubUpdater._cache_seconds
        self.assertFalse(GithubUpdater(app, source).is_update_available())
        self.assertEqual(self.get.call_count, 2)

    def test_rate_limit_shared_until_reset_with_cached_release_still_available(self):
        self.get.side_effect = [
            self.response(),
            self.response(403, **{'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': '1250'}),
            self.response(),
        ]
        latest = GithubUpdater._get_release_data('repo/releases/latest')
        with self.assertRaises(GithubRateLimitError):
            GithubUpdater._get_release_data('repo/releases')
        self.now.return_value = 1249
        with self.assertRaises(GithubRateLimitError):
            GithubUpdater._get_release_data('other/releases/latest')
        self.assertEqual(GithubUpdater._get_release_data('repo/releases/latest'), latest)
        self.assertEqual(self.get.call_count, 2)
        self.now.return_value = 1250
        GithubUpdater._get_release_data('other/releases/latest')
        self.assertEqual(self.get.call_count, 3)

    def test_forbidden_repo_does_not_block_others_and_retry_after_is_relative(self):
        self.get.side_effect = [self.response(403), self.response(429, **{'Retry-After': '12'}), self.response()]
        with self.assertRaises(requests.HTTPError):
            GithubUpdater._get_release_data('private')
        with self.assertRaises(GithubRateLimitError):
            GithubUpdater._get_release_data('public')
        self.now.return_value += 11
        with self.assertRaises(GithubRateLimitError):
            GithubUpdater._get_release_data('public')
        self.now.return_value += 1
        GithubUpdater._get_release_data('public')
        self.assertEqual(self.get.call_count, 3)

    def test_final_successful_response_is_usable(self):
        self.get.return_value = self.response(**{'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': '1200'})
        self.assertIn('assets', GithubUpdater._get_release_data('last'))
        with self.assertRaises(GithubRateLimitError):
            GithubUpdater._get_release_data('another')
        self.get.assert_called_once()


class Server(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.server.paths.append('HEAD ' + self.path)
        if self.path == '/no-head':
            self.send_error(405)
            return
        self.send_response(200)
        self.send_header('Content-Length', str(len(PAYLOAD)))
        self.end_headers()

    def do_GET(self):
        self.server.paths.append(self.path)
        data = PAYLOAD
        if self.path in ('/redirect', '/redirect.zsync'):
            self.send_response(302)
            self.send_header('Location', '/app' if self.path == '/redirect' else '/v2/metadata/app.zsync')
            self.end_headers()
            return
        if self.path == '/error':
            self.send_error(404)
            return
        if self.path in ('/metadata/app.zsync', '/v2/metadata/app.zsync'):
            data = b'zsync: 0.6.2\r\nURL: ../app\r\n\r\n\xff\xfe'
        if self.path == '/empty':
            data = b''
        if self.path == '/wait':
            self.server.waiting.set()
            self.server.release.wait(timeout=5)

        self.send_response(206 if self.path == '/partial' else 200)
        if self.path == '/compressed':
            data = gzip.compress(data)
            self.send_header('Content-Encoding', 'gzip')
        if self.path != '/unknown':
            self.send_header('Content-Length', str(len(data) + int(self.path == '/truncated')))
        self.send_header('ETag', 'test')
        self.end_headers()
        self.wfile.write(data)


class TestDownload(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Server)
        cls.url = f'http://127.0.0.1:{cls.server.server_port}'
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.server.paths = []

    def manager(self, path='/app'):
        manager = StaticFileUpdater(el=None, embedded=self.url + path)
        manager.download_folder = self.folder
        return manager

    def test_direct_and_redirect(self):
        progress = []
        path, etag = self.manager('/redirect').download(progress.append)
        self.assertEqual(self.server.paths, ['/redirect', '/app'])
        self.assertEqual(Path(path).read_bytes(), PAYLOAD)
        self.assertEqual(etag, 'test')
        self.assertEqual(progress, sorted(set(progress)))
        self.assertEqual((progress[0], progress[-1]), (0, 1))
        self.assertGreater(len(progress), 2)

    def test_unknown_or_encoded_length(self):
        for endpoint in ('/unknown', '/compressed'):
            with self.subTest(endpoint=endpoint):
                progress = []
                path, _ = self.manager(endpoint).download(progress.append)
                self.assertEqual(Path(path).read_bytes(), PAYLOAD)
                self.assertEqual(progress, [0, 1])

    def test_zsync_metadata_resolves_relative_url(self):
        manager = self.manager('/metadata/app.zsync')
        manager.embedded = 'zsync|' + manager.embedded
        path, _ = manager.download(lambda _: None)
        self.assertEqual(self.server.paths, ['/metadata/app.zsync', '/app'])
        self.assertEqual(Path(path).read_bytes(), PAYLOAD)

    def test_redirected_zsync_uses_final_location_for_check_and_download(self):
        manager = self.manager('/redirect.zsync')
        local = self.folder / 'existing.appimage'
        local.write_bytes(b'old')
        manager.el = SimpleNamespace(file_path=str(local))
        self.assertTrue(manager.is_update_available())
        path, _ = manager.download(lambda _: None)
        self.assertEqual(self.server.paths, [
            '/redirect.zsync', '/v2/metadata/app.zsync', 'HEAD /v2/app',
            '/redirect.zsync', '/v2/metadata/app.zsync', '/v2/app',
        ])
        self.assertEqual(Path(path).read_bytes(), PAYLOAD)
        manager.cleanup()

    def test_manually_configured_zsync_checks_and_downloads_the_binary(self):
        local = self.folder / 'existing.appimage'
        local.write_bytes(PAYLOAD)
        manager = StaticFileUpdater(el=SimpleNamespace(file_path=str(local)))
        manager.download_folder = self.folder
        url = self.url + '/metadata/app.zsync'
        with patch.object(manager, 'get_config', return_value={'url': url}):
            self.assertFalse(manager.is_update_available())
            self.assertEqual(self.server.paths, ['/metadata/app.zsync', 'HEAD /app'])
            path, _ = manager.download(lambda _: None)
            self.assertEqual(Path(path).read_bytes(), PAYLOAD)
            manager.cleanup()

    def test_configured_url_checks_size_and_handles_missing_head(self):
        local = self.folder / 'existing.appimage'
        local.write_bytes(b'old')
        manager = StaticFileUpdater(el=SimpleNamespace(file_path=str(local)))
        manager.download_folder = self.folder
        with patch.object(manager, 'get_config', return_value={'url': self.url + '/no-head'}):
            with self.assertLogs(level='WARNING'):
                self.assertTrue(manager.is_update_available())
            self.assertEqual(self.server.paths, ['HEAD /no-head', '/no-head'])
        local.write_bytes(PAYLOAD)
        with patch.object(manager, 'get_config', return_value={'url': self.url + '/app'}):
            self.assertFalse(manager.is_update_available())
            self.assertEqual(self.server.paths[-1], 'HEAD /app')

    def test_release_api_failure_reaches_caller(self):
        manager = GithubUpdater(el=None, embedded='gh-releases-zsync|owner|repo|latest|*.zsync')
        with patch('requests.get', side_effect=requests.Timeout) as get:
            with self.assertRaises(requests.Timeout):
                manager.fetch_target_asset()
        self.assertEqual(get.call_args.kwargs['timeout'], manager.REQUEST_TIMEOUT)

    def test_release_assets_are_downloaded_once_and_cleaned_individually(self):
        other, _ = self.manager().download(lambda _: None)
        asset = {'id': 42, 'browser_download_url': self.url + '/app', 'direct_asset_url': self.url + '/app'}
        for updater in (GithubUpdater, GitlabUpdater, CodebergUpdater, ForgejoUpdater):
            with self.subTest(updater=updater):
                self.server.paths.clear()
                manager = updater(el=None)
                manager.download_folder = self.folder
                target = {'asset': asset} if updater is GithubUpdater else asset
                with patch.object(manager, 'fetch_target_asset', return_value=target):
                    path, asset_id = manager.download(lambda _: None)
                self.assertEqual(asset_id, 42)
                self.assertEqual(self.server.paths, ['/app'])
                self.assertEqual(Path(path).read_bytes(), PAYLOAD)
                manager.cleanup()
                self.assertFalse(Path(path).exists())
                self.assertTrue(Path(other).exists())

    def test_http_errors_and_incomplete_responses_leave_no_files(self):
        for endpoint in ('/error', '/empty', '/partial', '/truncated'):
            with self.subTest(endpoint=endpoint):
                progress = []
                with self.assertRaises((requests.RequestException, OSError)):
                    self.manager(endpoint).download(progress.append)
                self.assertNotIn(1, progress)
                self.assertEqual(list(self.folder.iterdir()), [])

    def test_cancel_during_connection(self):
        manager = self.manager('/wait')
        self.server.waiting = threading.Event()
        self.server.release = threading.Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(manager.download, lambda _: None)
            self.assertTrue(self.server.waiting.wait(timeout=5))
            manager.cancel_download()
            self.server.release.set()
            with self.assertRaises(DownloadInterruptedException):
                result.result(timeout=5)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_cancel_midstream_and_retry(self):
        manager = self.manager()
        with self.assertRaises(DownloadInterruptedException):
            manager.download(lambda p: manager.cancel_download() if 0 < p < 1 else None)
        self.assertEqual(list(self.folder.iterdir()), [])
        manager.cleanup()
        path, _ = manager.download(lambda _: None)
        self.assertEqual(Path(path).read_bytes(), PAYLOAD)

    @unittest.skipUnless(find_spec('ftputil'), 'requires ftputil')
    def test_ftp_cleanup_is_scoped(self):
        from src.models.FTPUpdater import FTPUpdater
        other, _ = self.manager().download(lambda _: None)
        manager = FTPUpdater(el=None)
        manager.download_folder = self.folder
        asset = {'item_path': '/app', 'size': len(PAYLOAD)}
        with patch.object(manager, 'get_config', return_value={'url': 'ftp://example.org'}), \
                patch.object(manager, 'fetch_target_asset', return_value=asset), \
                patch('ftputil.FTPHost') as host:
            host.return_value.__enter__.return_value.open.return_value = io.BytesIO(PAYLOAD)
            path, _ = manager.download(lambda _: None)
        self.assertEqual(Path(path).read_bytes(), PAYLOAD)
        manager.cleanup()
        self.assertFalse(Path(path).exists())
        self.assertTrue(Path(other).exists())
