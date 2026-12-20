import logging
import os
import re
from urllib.parse import urljoin, urlsplit

import requests
from gi.repository import Gio

from ..lib.utils import get_file_hash
from ..lib import json_config
from ..lib.ini_config import Config
from ..components.AdwEntryRowDefault import AdwEntryRowDefault
from .UpdateManager import UpdateManager


class StaticFileUpdater(UpdateManager):
    label = _('Static URL')
    handles_embedded = 'zsync|'
    name = 'StaticFileUpdater'

    def __init__(self, el, embedded=False) -> None:
        super().__init__(embedded=embedded, el=el)
        self.form_row = None

    @classmethod
    def get_url_headers(cls, url):
        headers = {'Accept-Encoding': 'identity'}
        try:
            with requests.head(url, headers=headers, allow_redirects=True, timeout=cls.REQUEST_TIMEOUT) as response:
                response.raise_for_status()
                if response.headers.get('Content-Length'):
                    return response.headers
        except requests.RequestException as e:
            logging.warning('HEAD request failed, trying a streamed GET: %s', e)

        with requests.get(url, headers=headers, stream=True, timeout=cls.REQUEST_TIMEOUT) as response:
            response.raise_for_status()
            return response.headers

    @classmethod
    def size_differs(cls, local_path, url, reported_size=None):
        # Some Forgejo releases report zero even for complete, nonempty files.
        # Only make an extra request when the release API has no usable size.
        if not isinstance(reported_size, int) or reported_size <= 0:
            headers = cls.get_url_headers(url)
            if headers.get('Content-Encoding', 'identity').lower() != 'identity':
                return False
            length = headers.get('Content-Length', '')
            if not length.isdecimal():
                return False
            reported_size = int(length)
        return reported_size > 0 and reported_size != os.path.getsize(local_path)

    @classmethod
    def get_zsync_header(cls, url):
        return cls._zsync_metadata(url)[0]

    @classmethod
    def _zsync_metadata(cls, url):
        # Only the initial text section is needed, not the binary block checksums.
        with requests.get(url, stream=True, timeout=cls.REQUEST_TIMEOUT) as response:
            response.raise_for_status()
            header = bytearray()
            for chunk in response.iter_content(4096):
                header.extend(chunk)
                if b'\n\n' in header or b'\r\n\r\n' in header:
                    break
                if len(header) >= 65536:
                    raise ValueError(_('Invalid zsync header'))

        text = bytes(header).replace(b'\r\n', b'\n').split(b'\n\n', 1)[0].decode('utf-8', errors='replace')
        # Relative URLs belong to the descriptor's location after redirects.
        return text, cls._zsync_target(url, text, response.url)

    @staticmethod
    def _zsync_target(url, header, base_url=None):
        match = re.search(r'^URL:[ \t]*(.+)$', header, re.MULTILINE)
        if match:
            return urljoin(base_url or url, match.group(1).strip())
        parsed = urlsplit(url)
        return parsed._replace(path=parsed.path.removesuffix('.zsync')).geturl()

    def download(self, status_update_cb) -> tuple[str, str]:
        self._check_cancelled()
        url = self.get_embedded_url() or self.get_config().get('url')
        if not url:
            raise ValueError(_('Missing download URL'))

        if self._is_zsync(url):
            url = self._zsync_metadata(url)[1]
        return self._download_url(url, status_update_cb)

    def _is_zsync(self, url):
        return (urlsplit(url).path.endswith('.zsync') or
                bool(self.embedded and self.embedded.startswith(self.handles_embedded)))

    def get_embedded_url(self):
        if self.embedded:
            return self.embedded.removeprefix(self.handles_embedded)
        return None

    def is_update_available(self):
        if not self.el or not self.el.file_path:
            return False

        url = self.get_embedded_url() or self.get_config().get('url')
        if not url:
            return False

        if self._is_zsync(url):
            header, url = self._zsync_metadata(url)
            match = re.search(r'SHA-1:\s*([0-9a-f]{40})', header)
            if match:
                curr_version_hash = get_file_hash(Gio.File.new_for_path(self.el.file_path), alg='sha1')
                return match.group(1) != curr_version_hash

        return self.size_differs(self.el.file_path, url)

    def load_form_rows(self):
        url = self.get_config().get('url', '')

        if self.get_embedded_url():
            url = self.get_embedded_url()

        self.form_row = AdwEntryRowDefault(
            text=url,
            icon_name='gl-earth',
            title=_('Update URL'),
            sensitive=(not self.embedded)
        )

        return [self.form_row]

    def get_config_from_form(self):
        url = ''

        if self.form_row:
            url = self.form_row.get_text()

        return {
            'url': url.strip()
        }

    def migrate_v2(self):
        app_config = json_config.read_config_for_app(self.el)

        if app_config.get('update_url'):
            logging.info('Performing config migration from v1 to v2 for ' + self.el.file_path)
            Config.set_app_update_config(self.el, self, {
                'url':  app_config.get('update_url')
            })

    def validate_config(self, config):
        url = config.get('url', '')
        if (not url.startswith('http://')) and (not url.startswith('https://')):
            raise Exception('Enter a valid HTTP url')
