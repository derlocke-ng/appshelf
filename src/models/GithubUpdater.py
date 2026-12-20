import logging
import requests
import os
import re
from threading import Lock
from math import ceil
from time import localtime, strftime, time
from gi.repository import Adw, Gio
from urllib.parse import quote, unquote, urlsplit

from ..lib.utils import get_file_hash
from ..lib import json_config
from ..lib.ini_config import Config

from .UpdateManager import UpdateManager
from .StaticFileUpdater import StaticFileUpdater
from ..components.AdwEntryRowDefault import AdwEntryRowDefault


class GithubRateLimitError(Exception):
    def __init__(self, retry_at):
        # Round up so retrying at the displayed minute won't be too early.
        retry_time = strftime('%H:%M', localtime(ceil(retry_at / 60) * 60))
        super().__init__(_('GitHub limit · retry at {time}').format(time=retry_time))


class GithubUpdater(UpdateManager):
    handles_embedded = 'gh-releases-zsync|'
    label = 'Github'
    name = 'GithubUpdater'

    # List, details and download workers create separate updater instances.
    # Share only the release metadata, never the installed file comparison.
    _releases = {}
    _release_lock = Lock()
    _retry_at = 0
    _cache_seconds = 10 * 60

    @classmethod
    def _get_release_data(cls, url):
        with cls._release_lock:
            now = time()
            cached = cls._releases.get(url)
            if cached and now < cached[0]:
                return cached[1]
            if now < cls._retry_at:
                raise GithubRateLimitError(cls._retry_at)

            with requests.get(url, timeout=cls.REQUEST_TIMEOUT) as response:
                headers = response.headers
                exhausted = headers.get('X-RateLimit-Remaining') == '0'
                limited = response.status_code == 429 or (
                    response.status_code == 403 and
                    (exhausted or 'Retry-After' in headers or 'rate limit' in response.text.lower())
                )
                if limited or exhausted:
                    now = time()
                    delay = headers.get('Retry-After', '')
                    reset = headers.get('X-RateLimit-Reset', '')
                    retry = now + int(delay) if delay.isdigit() else 0
                    if exhausted and reset.isdigit():
                        retry = max(retry, int(reset))
                    cls._retry_at = retry if retry > now else now + 60
                    logging.info('GitHub API limit reached, retry at %s',
                                 strftime('%H:%M:%S', localtime(cls._retry_at)))
                    if limited:
                        raise GithubRateLimitError(cls._retry_at)

                response.raise_for_status()
                data = response.json()
                cls._releases[url] = (time() + cls._cache_seconds, data)
                return data

    def __init__(self, el, embedded=False) -> None:
        super().__init__(embedded=embedded, el=el)
        self.repo_url_row = None
        self.repo_filename_row = None
        self.release_tag_row = None
        self.allow_prereleases_row = None

    def migrate_v2(self):
        app_config = json_config.read_config_for_app(self.el)
        config = None

        if 'update_manager_config' in app_config:
            old_config = app_config.get('update_manager_config', {})
            url_data = urlsplit(old_config.get('repo_url', '')).path.split('/')
            repo = ''

            if len(url_data) > 2:
                repo = '/'.join([url_data[1], url_data[2]])

            config = {
                'allow_prereleases':  old_config.get('allow_prereleases', False),
                'repo': repo,
                'repo_filename': old_config.get('repo_filename', ''),
            }
        elif 'update_url' in app_config:
            url_data = self.get_url_data(app_config['update_url'])

            if url_data:
                config = {
                    'allow_prereleases': False,
                    'repo': '/'.join([url_data['username'], url_data['repo']]),
                    'repo_filename': url_data['filename'],
                }
        
        if config:
            Config.set_app_update_config(self.el, self, config)

    def get_embedded_data(self):
        # Format gh-releases-zsync|probono|AppImages|latest|Subsurface-*x86_64.AppImage.zsync
        # https://github.com/AppImage/AppImageSpec/blob/master/draft.md#github-releases
        if not self.embedded:
            return None

        url = self.embedded

        tag_name = '*'
        items = url.split('|')

        if len(items) != 5:
            return None

        return {
            'username': items[1],
            'repo': items[2],
            'release': items[3],
            'filename': items[4],
            'tag_name': tag_name
        }
    
    def get_url_data(self, url: str):
        # Format gh-releases-zsync|probono|AppImages|latest|Subsurface-*x86_64.AppImage.zsync
        # https://github.com/AppImage/AppImageSpec/blob/master/draft.md#github-releases

        tag_name = '*'
        if url.startswith('https://'):
            logging.debug(f'GithubUpdater: found http url, trying to detect github data')
            urldata = urlsplit(url)

            if urldata.netloc != 'github.com':
                return None

            paths = urldata.path.split('/')

            if len(paths) < 7:
                return None

            if paths[3] != 'releases' or paths[4] != 'download':
                return None

            rel_name = 'latest'
            tag_name = paths[5]

            url = f'|{paths[1]}|{paths[2]}|{rel_name}|{paths[6]}'
            logging.debug(f'GithubUpdater: generated appimages-like update string "{url}"')

        items = url.split('|')

        if len(items) != 5:
            return None

        return {
            'username': items[1],
            'repo': items[2],
            'release': items[3],
            'filename': items[4],
            'tag_name': tag_name
        }

    def does_allow_prereleases(self):
        allow_prereleases = False

        if self.embedded:
            embedded_data = self.get_embedded_data()
            if embedded_data:
                allow_prereleases = embedded_data['release'] in ['latest-pre', 'latest-all']
        else:
            allow_prereleases = self.get_config().getboolean('allow_prereleases', False)

        return allow_prereleases

    def download(self, status_update_cb) -> tuple[str, str]:
        self._check_cancelled()
        target_asset = self.fetch_target_asset()
        if not target_asset:
            raise Exception(f'Missing target_asset for {self.name} instance')

        dwnl = target_asset['asset']['browser_download_url']
        fname, _ = self._download_url(dwnl, status_update_cb)
        return fname, target_asset['asset']['id']

    def fetch_target_asset(self):
        update_data = None

        if self.embedded:
            update_data = self.get_embedded_data()
        else:
            config = self.get_config()
            repo = config.get('repo', '').split('/')

            if len(repo) < 2:
                return

            update_data = {
                'username': repo[0],
                'repo': repo[1], 
                'filename': config.get('repo_filename'),
                'release': config.get('release_tag'),
            }
        
        if not update_data:
            return
        
        rel_url = '/'.join([
            'https://api.github.com/repos', update_data['username'], update_data['repo'], 'releases',
        ])
        channel = update_data.get('release') or ('latest-all' if self.does_allow_prereleases() else 'latest')
        if channel in ('latest-all', 'latest-pre'):
            releases = self._get_release_data(rel_url)
        else:
            suffix = 'latest' if channel in ('latest', '*') else 'tags/' + quote(channel, safe='')
            releases = [self._get_release_data(f'{rel_url}/{suffix}')]

        for release in releases:
            if release.get('draft') or (channel == 'latest-pre' and not release.get('prerelease')):
                continue
            assets = release['assets']
            matches = self._matching_assets(assets, update_data['filename'], release.get('tag_name'))
            if not matches:
                continue
            if len(matches) > 1:
                # Falling through to an older release can offer a downgrade.
                return None
            match = matches[0]
            if not match['name'].endswith('.zsync'):
                return {'asset': match, 'zsync': None}

            # A zsync descriptor and its binary must be from the same release.
            target = match['name'].removesuffix('.zsync')
            for asset in assets:
                if asset['name'] == target:
                    return {'asset': asset, 'zsync': match if self.embedded else None}
            return None

    def is_update_available(self):
        if not self.el:
            return False

        target_asset = self.fetch_target_asset()

        if not os.path.exists(self.el.file_path):
            return False

        if target_asset:
            if target_asset['zsync']:
                logging.debug('GithubUpdated: checking zsync file at ' + target_asset['zsync']['browser_download_url'])
                zsync_file_header = StaticFileUpdater.get_zsync_header(target_asset['zsync']['browser_download_url'])
                sha_pattern = r"SHA-1:\s*([0-9a-f]{40})"
                curr_version_hash = get_file_hash(Gio.File.new_for_path(self.el.file_path), alg='sha1')

                match = re.search(sha_pattern, zsync_file_header)
                if match:
                    return match.group(1) != curr_version_hash

            else:
                digest = target_asset['asset'].get('digest', '')
                if digest and digest.startswith('sha256:'):
                    curr_version_hash = get_file_hash(Gio.File.new_for_path(self.el.file_path), alg='sha256')
                    return f'sha256:{curr_version_hash}' != digest

                old_size = os.path.getsize(self.el.file_path)
                is_size_different = target_asset['asset']['size'] != old_size
                return is_size_different

        if self.embedded or self.get_config().get('repo_filename'):
            return None

        return False

    def load_form_rows(self): 
        config = self.get_config()
        repo = config.get('repo', '')
        filename = config.get('repo_filename', '')
        tag = config.get('release_tag', '')

        if self.embedded:
            url_data = self.get_embedded_data()
            if url_data:
                repo = '/'.join([url_data['username'], url_data['repo']])
                filename = url_data['filename']
                if url_data['release'] not in ('latest', 'latest-pre', 'latest-all', '*'):
                    tag = url_data['release']

        self.repo_url_row = AdwEntryRowDefault(
            icon_name='gl-git',
            sensitive=(not self.embedded),
            title=_('Owner/repository or GitHub URL')
        )

        self.repo_filename_row = AdwEntryRowDefault(
            icon_name='gl-paper',
            sensitive=(not self.embedded),
            title=_('Release file name')
        )

        if filename:
            self.repo_filename_row.set_text(filename)
        
        if repo:
            self.repo_url_row.set_text(repo)
        
        self.release_tag_row = AdwEntryRowDefault(
            title=_('Release tag (leave blank for latest)'),
            sensitive=(not self.embedded),
            text=tag,
        )
        self.allow_prereleases_row = Adw.SwitchRow(
            title=_('Allow pre-releases'),
            sensitive=(not self.embedded and not tag),
            active=self.does_allow_prereleases()
        )
        self.release_tag_row.connect('changed', lambda row: self.allow_prereleases_row.set_sensitive(
            not self.embedded and not row.get_text().strip()))

        return [
            self.repo_url_row, 
            self.repo_filename_row,
            self.release_tag_row,
            self.allow_prereleases_row
        ]

    def get_config_from_form(self):
        allow_prereleases = False
        repo = ''
        repo_filename = ''
        tag = self.release_tag_row.get_text().strip() if self.release_tag_row else ''

        if self.allow_prereleases_row:
            allow_prereleases = self.allow_prereleases_row.get_active()

        if self.repo_url_row:
            repo = self.repo_url_row.get_text().strip()

        if self.repo_filename_row:
            repo_filename = self.repo_filename_row.get_text().strip()

        if repo.startswith('https://'):
            try:
                parsed = urlsplit(repo)
            except ValueError:
                raise ValueError(_('Enter owner/repository or a GitHub repository URL')) from None
            parts = parsed.path.removeprefix('/').rstrip('/').split('/')
            if parsed.netloc.lower() == 'github.com' and len(parts) >= 2:
                suggested_tag = ''
                download = len(parts) >= 6 and parts[2:4] == ['releases', 'download']
                if download or (len(parts) == 6 and parts[2:5] == ['releases', 'latest', 'download']):
                    # Follow moving channels like "twilight". A versioned download
                    # or a wildcard should continue to track future releases.
                    suggested_tag = unquote('/'.join(parts[4:-1])) if download else ''
                    if suggested_tag == 'latest' or re.search(r'[*?]|(?:^|[-_/])v?\d|\d+\.\d+', suggested_tag, re.I):
                        suggested_tag = ''
                    if self.repo_filename_row and not repo_filename:
                        repo_filename = unquote(parts[-1]).strip()
                        self.repo_filename_row.set_text(repo_filename)
                elif len(parts) >= 5 and parts[2:4] == ['releases', 'tag']:
                    suggested_tag = unquote('/'.join(parts[4:]))
                if not tag and suggested_tag:
                    tag = suggested_tag
                    if self.release_tag_row:
                        self.release_tag_row.set_text(tag)
                repo = '/'.join(parts[:2]).removesuffix('.git')
                self.repo_url_row.set_text(repo)

        config = {
            'allow_prereleases': allow_prereleases,
            'repo': repo,
            'repo_filename': repo_filename,
        }
        # The CLI uses the empty form to discover its required options.
        if tag:
            config['release_tag'] = tag
        return config

    def validate_config(self, config):
        if not re.fullmatch(r'[\w-]+/[\w.-]+', config.get('repo') or ''):
            raise ValueError(_('Enter owner/repository or a GitHub repository URL'))
        if not (config.get('repo_filename') or '').strip():
            raise ValueError(_('Enter a release file name or pattern, such as Tool-*.AppImage'))
