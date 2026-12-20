"""Provider API fixtures. No remote servers or installed AppImages are used."""
import configparser
import gettext
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

gettext.install('gearlever')

from src.models.CodebergUpdater import CodebergUpdater
from src.models.ForgejoUpdater import ForgejoUpdater
from src.models.GithubUpdater import GithubUpdater
from src.models.GitlabUpdater import GitlabUpdater
from src.models.StaticFileUpdater import StaticFileUpdater


def release(*names, **extra):
    return {'draft': False, 'prerelease': False, 'assets': [{'name': n} for n in names], **extra}


class ReleaseAssetTests(unittest.TestCase):
    def setUp(self):
        config = configparser.ConfigParser(interpolation=None)
        config['update'] = {'repo': 'team/project', 'repo_filename': 'Tool-*.appimage',
                            'repo_url': 'https://example.org/team/project'}
        self.config = config['update']
        self.enterContext(patch('src.models.UpdateManager.UpdateManager.get_config',
                                return_value=self.config))
        self.github = self.enterContext(patch.object(GithubUpdater, '_get_release_data'))
        self.get = self.enterContext(patch('requests.get'))
        self.response = self.get.return_value.__enter__.return_value

    def test_explicit_tag_and_zsync_pair(self):
        self.github.return_value = release('Tool.AppImage', 'Tool.AppImage.zsync')
        manager = GithubUpdater(None, 'gh-releases-zsync|org|app|build/nightly|Tool.appimage.zsync')
        result = manager.fetch_target_asset()
        self.github.assert_called_once_with('https://api.github.com/repos/org/app/releases/tags/build%2Fnightly')
        self.assertEqual(result['asset']['name'], 'Tool.AppImage')
        self.assertEqual(result['zsync']['name'], 'Tool.AppImage.zsync')

    def test_missing_embedded_release_is_not_reported_as_up_to_date(self):
        self.config.clear()
        self.github.return_value = release('Other.AppImage')
        manager = GithubUpdater(SimpleNamespace(file_path=__file__),
                                'gh-releases-zsync|org|app|latest|Tool.AppImage.zsync')
        self.assertIsNone(manager.is_update_available())

    def test_static_source_requires_a_valid_server(self):
        manager = StaticFileUpdater(None)
        for url in ('https://', 'http:///file', 'https://bad host/a', 'https://host:bad/file'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                manager.validate_config({'url': url})
        manager.validate_config({'url': 'https://example.org:8443/path/to/file.AppImage?build=stable'})
        self.get.assert_not_called()

    def test_latest_pre_only_selects_prereleases_and_latest_all_includes_stable(self):
        self.github.return_value = [
            release('draft.AppImage', draft=True, prerelease=True),
            release('stable.AppImage'), release('beta.AppImage', prerelease=True),
        ]
        for channel, expected in [('latest-pre', 'beta.AppImage'), ('latest-all', 'stable.AppImage')]:
            with self.subTest(channel=channel):
                manager = GithubUpdater(None, f'gh-releases-zsync|org|app|{channel}|*.AppImage')
                self.assertEqual(manager.fetch_target_asset()['asset']['name'], expected)
                self.github.assert_called_with('https://api.github.com/repos/org/app/releases')
        self.github.return_value = [release('stable.AppImage')]
        self.assertIsNone(GithubUpdater(None, 'gh-releases-zsync|org|app|latest-pre|*.AppImage').fetch_target_asset())

    def test_extension_fallback_preserves_name_and_prefers_exact_case(self):
        manager = GithubUpdater(None)
        self.github.return_value = release('tool-1.appimage', 'Tool-1.AppImage', 'Tool-1.AppImage.sig')
        self.assertEqual(manager.fetch_target_asset()['asset']['name'], 'Tool-1.AppImage')
        self.github.return_value = release('Tool-1.AppImage', 'Tool-1.appimage')
        self.assertEqual(manager.fetch_target_asset()['asset']['name'], 'Tool-1.appimage')
        self.github.return_value = release('tool-1.appimage', 'Tool-1.AppImage.zsync')
        self.assertIsNone(manager.fetch_target_asset())

    def test_ambiguous_new_release_does_not_offer_an_older_build(self):
        manager = GithubUpdater(None, 'gh-releases-zsync|org|app|latest-all|Tool-*.AppImage')
        older = release('Tool-2.AppImage', tag_name='v2')
        self.github.return_value = [
            release('Tool-3-qt5.AppImage', 'Tool-3-qt6.AppImage', tag_name='v3'), older,
        ]
        self.assertIsNone(manager.fetch_target_asset())
        # A release for an unrelated project can still be skipped.
        self.github.return_value = [release('Other-3.AppImage'), older]
        self.assertEqual(manager.fetch_target_asset()['asset']['name'], 'Tool-2.AppImage')

    def test_pasted_github_repository_and_release_links(self):
        manager = GithubUpdater(None)
        manager.repo_url_row = Mock()
        manager.repo_filename_row = Mock()
        for suffix, filename, expected in [
            ('/', 'Tool-*.AppImage', 'Tool-*.AppImage'),
            ('.git', 'Tool.AppImage', 'Tool.AppImage'),
            ('/releases/download/v1/Tool%201.AppImage?via=web', '', 'Tool 1.AppImage'),
            ('/releases/latest/download/Tool.AppImage', '', 'Tool.AppImage'),
            ('/releases/download/v1/Tool-1.AppImage', 'Tool-*.AppImage', 'Tool-*.AppImage'),
            ('/releases/download/v*/Tool-*.AppImage', '', 'Tool-*.AppImage'),
        ]:
            with self.subTest(suffix=suffix):
                manager.repo_url_row.get_text.return_value = 'https://github.com/team/tool' + suffix
                manager.repo_filename_row.get_text.return_value = filename
                config = manager.get_config_from_form()
                manager.validate_config(config)
                self.assertEqual((config['repo'], config['repo_filename']), ('team/tool', expected))
                self.assertNotIn('release_tag', config)
        manager.repo_url_row.get_text.return_value = 'https://example.org/team/tool'
        with self.assertRaises(ValueError):
            manager.validate_config(manager.get_config_from_form())

    def test_release_forms_require_a_filename_or_pattern(self):
        for provider in (GithubUpdater, GitlabUpdater, ForgejoUpdater, CodebergUpdater):
            manager = provider(el=None)
            manager.repo_url_row = Mock()
            manager.repo_url_row.get_text.return_value = (
                'team/tool' if provider in (GithubUpdater, CodebergUpdater) else 'https://example.org/team/tool')
            manager.repo_filename_row = Mock()
            with self.subTest(provider=provider.name):
                for filename in ('', ' \t '):
                    manager.repo_filename_row.get_text.return_value = filename
                    with self.assertRaisesRegex(ValueError, 'release file name'):
                        manager.validate_config(manager.get_config_from_form())
                manager.repo_filename_row.get_text.return_value = ' Tool-*.AppImage '
                config = manager.get_config_from_form()
                manager.validate_config(config)
                self.assertEqual(config['repo_filename'], 'Tool-*.AppImage')
        self.get.assert_not_called()
        self.github.assert_not_called()

    def test_incomplete_repositories_report_the_repository_field(self):
        paths = ('', 'team/', '/tool', 'team//tool', 'team/ /tool')
        urls = tuple('https://example.org/' + path for path in paths) + (
            'https:///team/tool', 'https://[example/team/tool', 'https://example.org:bad/team/tool')
        for provider, invalid in [
            (GithubUpdater, (*paths, 'https://github.com/team/', 'https://github.com//tool')),
            (CodebergUpdater, paths),
            (ForgejoUpdater, urls),
            (GitlabUpdater, (*urls, 'https://example.org/team/-/releases')),
        ]:
            manager = provider(el=None)
            manager.repo_url_row = Mock()
            manager.repo_filename_row = Mock()
            manager.repo_filename_row.get_text.return_value = 'Tool-*.AppImage'
            for value in invalid:
                with self.subTest(provider=provider.name, value=value):
                    manager.repo_url_row.get_text.return_value = value
                    with self.assertRaisesRegex(ValueError, 'repository'):
                        manager.validate_config(manager.get_config_from_form())
        self.get.assert_not_called()
        self.github.assert_not_called()

    def test_pasted_github_url_keeps_explicit_tag_and_pattern(self):
        manager = GithubUpdater(None)
        manager.repo_url_row = Mock()
        manager.repo_filename_row = Mock()
        manager.repo_filename_row.get_text.return_value = 'Tool-*.AppImage'
        manager.release_tag_row = Mock()
        manager.release_tag_row.get_text.return_value = 'build/nightly'
        for suffix in ('download/v1/Tool-1.AppImage', 'download/twilight/Tool.AppImage',
                       'latest/download/Tool.AppImage', 'tag/stable'):
            with self.subTest(suffix=suffix):
                manager.repo_url_row.get_text.return_value = 'https://github.com/team/tool/releases/' + suffix
                config = manager.get_config_from_form()
                manager.validate_config(config)
                self.assertEqual(config['repo'], 'team/tool')
                self.assertEqual(config['repo_filename'], 'Tool-*.AppImage')
                self.assertEqual(config['release_tag'], 'build/nightly')
        manager.release_tag_row.set_text.assert_not_called()
        manager.repo_filename_row.set_text.assert_not_called()

    def test_pasted_moving_tag_survives_reload_and_can_be_cleared(self):
        manager = GithubUpdater(None)
        self.assertNotIn('release_tag', manager.get_config_from_form())  # Optional for the CLI.
        manager.repo_url_row = Mock()
        manager.repo_url_row.get_text.return_value = (
            'https://github.com/team/tool/releases/download/twilight/Tool.AppImage.zsync')
        manager.repo_filename_row = Mock()
        manager.repo_filename_row.get_text.return_value = ''
        manager.release_tag_row = Mock()
        manager.release_tag_row.get_text.return_value = ''
        config = manager.get_config_from_form()
        self.assertEqual(config['release_tag'], 'twilight')
        manager.release_tag_row.set_text.assert_called_once_with('twilight')
        self.config.update({k: str(v) for k, v in config.items()})

        self.github.return_value = release('Tool.AppImage', 'Tool.AppImage.zsync')
        reloaded = GithubUpdater(None)
        self.assertEqual(reloaded.fetch_target_asset()['asset']['name'], 'Tool.AppImage')
        self.github.assert_called_once_with('https://api.github.com/repos/team/tool/releases/tags/twilight')
        with patch('src.models.GithubUpdater.AdwEntryRowDefault') as entry, patch('src.models.GithubUpdater.Adw'):
            reloaded.load_form_rows()
            self.assertEqual(entry.call_args.kwargs['text'], 'twilight')
        manager.repo_url_row.get_text.return_value = 'team/tool'
        self.assertNotIn('release_tag', manager.get_config_from_form())

    def test_wildcard_selects_native_build_regardless_of_release_order(self):
        manager = GithubUpdater(None, 'gh-releases-zsync|org|app|latest|Tool-*.AppImage')
        arm, default, x64 = 'Tool-1-arm64.AppImage', 'Tool-1.AppImage', 'Tool-1-x86_64.AppImage'
        for arch, names, expected in [('x86_64', [arm, default], default),
                                      ('x86_64', [default, x64], x64),
                                      ('aarch64', [x64, arm], arm)]:
            with self.subTest(arch=arch, assets=names):
                self.github.return_value = release(*names)
                manager.system_arch = arch
                self.assertEqual(manager.fetch_target_asset()['asset']['name'], expected)
        manager.system_arch = 'x86_64'
        self.github.return_value = release(arm)
        self.assertIsNone(manager.fetch_target_asset())

    def test_reported_filename_patterns_detect_changed_content_of_equal_size(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'app.AppImage'
        manager = GithubUpdater(SimpleNamespace(file_path=str(path)))
        manager.system_arch = 'x86_64'
        digest = 'sha256:' + hashlib.sha256(b'new').hexdigest()
        for pattern, filename in [
            ('Nextcloud-*-x86_64.AppImage', 'Nextcloud-3.16.2-x86_64.AppImage'),
            ('Heroic-*-linux-x86_64.AppImage', 'Heroic-2.16.1-linux-x86_64.AppImage'),
            ('Music.Assistant.Companion_*_amd64.AppImage', 'Music.Assistant.Companion_1_amd64.AppImage'),
            ('Eden-*-ROG_ALLY-PGO-x86_64.AppImage', 'Eden-27847-ROG_ALLY-PGO-x86_64.AppImage'),
            ('pano-scrobbler-linux-x64.AppImage', 'pano-scrobbler-linux-x64.AppImage'),
            ('balenaEtcher-*-x64.AppImage', 'balenaEtcher-1-x64.AppImage'),
            ('LocalSend-*-linux-x86-64.AppImage', 'LocalSend-1-linux-x86-64.AppImage'),
        ]:
            with self.subTest(pattern=pattern):
                self.config['repo_filename'] = pattern
                self.github.return_value = release(filename, filename + '.zsync')
                self.github.return_value['assets'][0].update(size=3, digest=digest)
                path.write_bytes(b'old')
                self.assertIs(manager.is_update_available(), True)
                path.write_bytes(b'new')
                self.assertIs(manager.is_update_available(), False)

    def test_version_wildcard_does_not_pick_legacy_when_plain_build_exists(self):
        self.github.return_value = release('Tool-2_legacy.AppImage', 'Tool-2.AppImage', tag_name='v2')
        result = GithubUpdater(None).fetch_target_asset()
        self.assertEqual(result['asset']['name'], 'Tool-2.AppImage')

    def test_gitlab_package_link_uses_decoded_filename_and_preserves_url(self):
        self.config['repo_url'] = 'https://example.org/group/sub/team/project/-/releases'
        self.config['repo_filename'] = 'Mission Center-*-x86_64.appimage'
        url = 'https://example.org/packages/Mission%20Center-1-x86_64.AppImage?download=1'
        asset = {'name': 'AppImage (x86_64)', 'link_type': 'package', 'direct_asset_url': url, 'id': 42}
        self.response.json.return_value = [{'assets': {'links': [asset]}}]
        manager = GitlabUpdater(el=None)
        with patch.object(manager, '_download_url', return_value=('local', '')) as download:
            self.assertEqual(manager.download(None), ('local', 42))
            download.assert_called_once_with(url, None)
        self.assertEqual(self.get.call_args.args[0],
                         'https://example.org/api/v4/projects/group%2Fsub%2Fteam%2Fproject/releases')

    def test_gitlab_label_can_still_select_a_link(self):
        asset = {'name': 'Tool-1.appimage', 'direct_asset_url': 'https://example.org/files/42'}
        self.response.json.return_value = [{'assets': {'links': [asset]}}]
        self.assertEqual(GitlabUpdater(el=None).fetch_target_asset(), asset)

    def test_forgejo_and_codeberg_ignore_unknown_size_and_avoid_extra_requests(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / 'Tool.AppImage'
        path.write_bytes(b'old')
        for provider in (ForgejoUpdater, CodebergUpdater):
            with self.subTest(provider=provider.name):
                manager = provider(el=SimpleNamespace(file_path=str(path)))
                asset = {'name': 'Tool-1.AppImage', 'browser_download_url': 'https://example.org/file'}
                data = {'assets': [asset]}
                self.response.json.return_value = data if provider is ForgejoUpdater else [data]
                with patch.object(StaticFileUpdater, 'get_url_headers') as headers:
                    headers.return_value = {'Content-Length': '3'}
                    self.assertIs(manager.is_update_available(), False)
                    headers.assert_called_once_with(asset['browser_download_url'])
                    asset['size'] = 0
                    self.assertIs(manager.is_update_available(), False)
                    headers.return_value = {'Content-Length': '4'}
                    self.assertTrue(manager.is_update_available())
                    headers.return_value = {}
                    self.assertIs(manager.is_update_available(), False)
                    headers.reset_mock()
                    asset['size'] = 3
                    self.assertIs(manager.is_update_available(), False)
                    asset['size'] = 5
                    self.assertTrue(manager.is_update_available())
                    headers.assert_not_called()
