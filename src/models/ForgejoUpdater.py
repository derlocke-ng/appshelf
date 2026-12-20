import logging
import requests
from gi.repository import Adw
from urllib.parse import urlsplit

from ..lib import json_config
from ..lib.ini_config import Config
from .UpdateManager import UpdateManager
from .StaticFileUpdater import StaticFileUpdater
from ..components.AdwEntryRowDefault import AdwEntryRowDefault

class ForgejoUpdater(UpdateManager):
    # Example https://git.citron-emu.org/Citron/Emulator

    label = 'Forgejo'
    name = 'ForgejoUpdater'

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.embedded = False
        self.repo_url_row = None
        self.repo_filename_row = None
        self.allow_prereleases_row = None

    def get_url_data(self, url: str):
        if not url or not url.startswith('https://') or any(c.isspace() for c in url):
            return None

        try:
            urldata = urlsplit(url)
            if not urldata.hostname or urldata.port == 0:
                return None
        except ValueError:
            return None

        paths = urldata.path.split('/')
        if len(paths) < 3 or not paths[1] or not paths[2]:
            return None
        return {
            'netloc': urldata.netloc,
            'username': paths[1],
            'repo': paths[2],
        }

    def migrate_v2(self):
        app_config = json_config.read_config_for_app(self.el)
        config = None

        if 'update_manager_config' in app_config:
            url_data = self.get_url_data(app_config['update_url'])
            urldata = urlsplit(app_config['update_url'])
            paths = urldata.path.split('/')

            if url_data and len(paths) >= 7:
                config = {
                    'allow_prereleases': app_config.get('update_manager_config', {}).get('allow_prereleases', False),
                    'repo_url': '/'.join(['https://', url_data['netloc'], url_data['username'], url_data['repo']]),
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
        url_data = self.get_url_data(conf.get('repo_url', ''))

        if not url_data:
            return

        api_version = 'v1'
        allow_prereleases = conf.getboolean('allow_prereleases', False)

        rel_url = '/'.join([
            f'https://{url_data["netloc"]}',
            'api', 
            api_version,
            'repos',
            url_data["username"],
            url_data["repo"],
            'releases'
        ])

        if not allow_prereleases:
            rel_url += '/latest'

        with requests.get(rel_url, timeout=self.REQUEST_TIMEOUT) as rel_data_resp:
            rel_data_resp.raise_for_status()
            rel_data = rel_data_resp.json()

        release = None

        if allow_prereleases:
            for r in rel_data:
                if r['draft'] == False:
                    release = r
                    break
        else:
            release = rel_data

        if not release:
            logging.error('Empty release list')
            return

        logging.debug(f'Found {len(release["assets"])} assets from {rel_url}')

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
        repo_url = config.get('repo_url')
        filename = config.get('repo_filename')

        self.repo_url_row = AdwEntryRowDefault(
            text=repo_url,
            icon_name='gl-git',
            sensitive=True,
            title=_('Repo URL')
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
            'repo_url': repo_url,
            'repo_filename': repo_filename,
        }
    
    def validate_config(self, config):
        if not self.get_url_data(config.get('repo_url')):
            raise ValueError(_('Enter the full HTTPS URL of the Forgejo repository'))
        if not (config.get('repo_filename') or '').strip():
            raise ValueError(_('Enter a release file name or pattern, such as Tool-*.AppImage'))
