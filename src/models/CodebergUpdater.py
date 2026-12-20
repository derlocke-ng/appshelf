import logging
import re
import requests
from urllib.parse import urlsplit
from gi.repository import Adw

from ..lib import json_config
from ..lib.ini_config import Config
from .UpdateManager import UpdateManager
from .StaticFileUpdater import StaticFileUpdater
from ..components.AdwEntryRowDefault import AdwEntryRowDefault

# Example:
# https://codeberg.org/sonusmix/sonusmix/

class CodebergUpdater(UpdateManager):
    label = 'Codeberg'
    name = 'CodebergUpdater'

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.embedded = False
        self.repo_url_row = None
        self.repo_filename_row = None
        self.allow_prereleases_row = None

    def get_url_data(self, url: str):
        if url.startswith('https://'):
            logging.debug(f'CodebergUpdater: found http url, trying to detect codeberg data')
            urldata = urlsplit(url)

            if urldata.netloc != 'codeberg.org':
                return None

            paths = urldata.path.split('/')

            if len(paths) < 3 or not paths[1] or not paths[2]:
                return None

            return {
                'username': paths[1],
                'repo': paths[2],
            }

        return None

    def migrate_v2(self):
        app_config = json_config.read_config_for_app(self.el)
        config = None

        if 'update_url' in app_config:
            urldata = urlsplit(app_config['update_url'])
            paths = urldata.path.split('/')

            # Old download URLs have the form:
            # https://codeberg.org/username/repo/releases/download/tag/filename
            if urldata:
                config = {
                    'allow_prereleases': app_config.get('update_manager_config', {}).get('allow_prereleases', False),
                    'repo': f'{paths[1]}/{paths[2]}',
                    'repo_filename': paths[6],
                }

        if config:
            Config.set_app_update_config(self.el, self, config)

    def download(self, status_update_cb) -> tuple[str, str]:
        self._check_cancelled()
        target_asset = self.fetch_target_asset()
        if not target_asset:
            raise Exception(f'Missing target_asset for {self.name} instance')

        dwnl = target_asset['browser_download_url']
        fname, _ = self._download_url(dwnl, status_update_cb)
        return fname, target_asset['id']

    def fetch_target_asset(self):
        conf = self.get_config()
        url_data = conf.get('repo', '').split('/')

        if len(url_data) < 2:
            return

        allow_prereleases = conf.getboolean('allow_prereleases', False)

        rel_url = '/'.join([
            'https://codeberg.org/api/v1/repos',
            url_data[0],
            url_data[1],
            'releases'
        ])

        if allow_prereleases:
            rel_url += '?draft=exclude'
        else:
            rel_url += '?pre-release=exclude&draft=exclude'

        with requests.get(rel_url, timeout=self.REQUEST_TIMEOUT) as rel_data_resp:
            rel_data_resp.raise_for_status()
            rel_data = rel_data_resp.json()

        logging.debug(f'Found {len(rel_data)} releases from {rel_url}')
        if not rel_data:
            return

        release = rel_data[0]
        return self._select_asset(release['assets'], conf.get('repo_filename'), release.get('tag_name'))

    def is_update_available(self):
        config = self.get_config()
        target_asset = self.fetch_target_asset()

        if target_asset:
            return StaticFileUpdater.size_differs(
                self.el.file_path, target_asset['browser_download_url'], target_asset.get('size')
            )

        if config.get('repo_filename'):
            return None

        return False

    def load_form_rows(self, embedded=None):
        config = self.get_config()
        repo_url = config.get('repo')
        filename = config.get('repo_filename')

        self.repo_url_row = AdwEntryRowDefault(
            text=repo_url,
            icon_name='gl-git',
            sensitive=True,
            title=_('Owner/repository')
        )

        self.repo_filename_row = AdwEntryRowDefault(
            text=filename,
            icon_name='gl-paper',
            sensitive=True,
            title=_('Release file name')
        )

        self.allow_prereleases_row = Adw.SwitchRow(
            title=_('Allow pre-releases'),
            active=config.getboolean('allow_prereleases', False)
        )

        return [
            self.repo_url_row,
            self.repo_filename_row,
            self.allow_prereleases_row
        ]

    def get_config_from_form(self):
        allow_prereleases = False
        repo_url = None
        repo_filename = None

        if self.allow_prereleases_row:
            allow_prereleases = self.allow_prereleases_row.get_active()

        if self.repo_url_row:
            repo_url = self.repo_url_row.get_text().strip()

        if self.repo_filename_row:
            repo_filename = self.repo_filename_row.get_text().strip()

        return {
            'allow_prereleases': allow_prereleases,
            'repo': repo_url,
            'repo_filename': repo_filename,
        }

    def validate_config(self, config):
        if not re.fullmatch(r'[\w.-]+/[\w.-]+', config.get('repo') or ''):
            raise ValueError(_('Enter the Codeberg repository as owner/repository'))
        if not (config.get('repo_filename') or '').strip():
            raise ValueError(_('Enter a release file name or pattern, such as Tool-*.AppImage'))
