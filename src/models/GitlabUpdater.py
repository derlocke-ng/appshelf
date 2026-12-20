import logging
import requests
from urllib.parse import urlsplit, quote, unquote

from ..lib import json_config
from ..lib.ini_config import Config
from .UpdateManager import UpdateManager
from .StaticFileUpdater import StaticFileUpdater
from ..components.AdwEntryRowDefault import AdwEntryRowDefault


# Example:
# https://gitlab.com/librewolf-community/browser/appimage/-/releases

class GitlabUpdater(UpdateManager):
    label = 'Gitlab'
    name = 'GitlabUpdater'
    repo_url_row = None
    repo_filename_row = None

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.embedded = False

    def get_url_data(self, url):
        if not url or not url.startswith('https://') or any(c.isspace() for c in url):
            return None

        try:
            urldata = urlsplit(url)
            if not urldata.hostname or urldata.port == 0:
                return None
        except ValueError:
            return None

        project = urldata.path.partition('/-/')[0].removeprefix('/').rstrip('/').removesuffix('.git')
        if '/' not in project or not all(project.split('/')):
            return None

        return {
            'netloc': urldata.netloc,
            'repo': project
        }

    def migrate_v2(self):
        app_config = json_config.read_config_for_app(self.el)
        config = None

        if 'update_manager_config' in app_config:
            config = app_config.get('update_manager_config', {})
        elif 'update_url' in app_config:
            urldata = urlsplit(app_config['update_url'])
            paths = urldata.path.split('/')

            # Old download URLs have the form:
            # https://gitlab.com/username/repo/-/releases/download/tag/filename
            if urldata.netloc == 'gitlab.com' and len(paths) >= 8:
                config = {
                    'repo_url': f'https://gitlab.com/{paths[1]}/{paths[2]}',
                    'repo_filename': paths[7],
                }

        if config:
            Config.set_app_update_config(self.el, self, config)

    def download(self, status_update_cb) -> tuple[str, str]:
        self._check_cancelled()
        target_asset = self.fetch_target_asset()
        if not target_asset:
            raise Exception(f'Missing target_asset for {self.name} instance')

        dwnl = target_asset['direct_asset_url']
        fname, _ = self._download_url(dwnl, status_update_cb)
        return fname, target_asset['id']

    def fetch_target_asset(self):
        conf = self.get_config()
        url_data = self.get_url_data(conf.get('repo_url', ''))

        if not url_data:
            return

        rel_url = '/'.join([
            ('https://' + url_data['netloc']),
            'api/v4/projects',
            quote(url_data['repo'], safe=''),
            'releases'
        ])

        with requests.get(rel_url, timeout=self.REQUEST_TIMEOUT) as rel_data_resp:
            rel_data_resp.raise_for_status()
            rel_data = rel_data_resp.json()

        logging.debug(f'Found {len(rel_data)} assets from {rel_url}')

        if not rel_data:
            return

        release = rel_data[0]
        links = [link for link in release['assets']['links'] if link.get('direct_asset_url')]
        pattern = conf.get('repo_filename')
        tag = release.get('tag_name')
        match = self._select_asset(links, pattern, tag)
        if match:
            return match

        # A GitLab package link's label may be e.g. "AppImage (x86_64)".
        # Match the decoded filename but keep the original download URL intact.
        files = [dict(link, name=unquote(urlsplit(link['direct_asset_url']).path.rsplit('/', 1)[-1]))
                 for link in links]
        return self._select_asset(files, pattern, tag)

    def is_update_available(self):
        target_asset = self.fetch_target_asset()
        if target_asset:
            return StaticFileUpdater.size_differs(self.el.file_path, target_asset['direct_asset_url'])

        if self.get_config().get('repo_filename'):
            return None

        return False

    def load_form_rows(self, embedded=None):
        config = self.get_config()
        repo_url = config.get('repo_url')
        filename = config.get('repo_filename')

        self.repo_url_row = AdwEntryRowDefault(
            text=repo_url,
            icon_name='gl-git',
            sensitive=(not embedded),
            title=_('Repo URL')
        )

        self.repo_filename_row = AdwEntryRowDefault(
            text=filename,
            icon_name='gl-paper',
            sensitive=(not embedded),
            title=_('Release file name')
        )

        return [self.repo_url_row, self.repo_filename_row]

    def get_config_from_form(self):
        repo_url = None
        repo_filename = None

        if self.repo_url_row:
            repo_url = self.repo_url_row.get_text().strip()

        if self.repo_filename_row:
            repo_filename = self.repo_filename_row.get_text().strip()

        return {
            'repo_url': repo_url,
            'repo_filename': repo_filename,
        }

    def validate_config(self, config):
        if not self.get_url_data(config.get('repo_url')):
            raise ValueError(_('Enter the full HTTPS URL of the GitLab repository'))
        if not (config.get('repo_filename') or '').strip():
            raise ValueError(_('Enter a release file name or pattern, such as Tool-*.AppImage'))
