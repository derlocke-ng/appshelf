import atexit
import os
import platform
import re
import tempfile
from abc import ABC, abstractmethod
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, Optional, Callable

import requests
from gi.repository import GLib

from ..lib.constants import APP_NAME
from ..lib.ini_config import Config
from .Models import DownloadInterruptedException

if TYPE_CHECKING:
    from ..providers.AppImageProvider import AppImageListElement


class UpdateManager(ABC):
    REQUEST_TIMEOUT = (10, 30)  # Connect and read timeouts, in seconds
    CHUNK_SIZE = 64 * 1024
    name = ''
    label = ''
    handles_embedded: Optional[str] = None
    el: 'AppImageListElement | None' = None
    system_arch = platform.machine()
    is_x86 = re.compile(r'(\-|\_|\.)x86(\-|\_|\.)')
    is_arm = re.compile(r'(\-|\_|\.)(arm64|aarch64|armv7l)(\-|\_|\.)')

    def __init__(self, el, embedded: Optional[str]=None) -> None:
        self.el = el
        # A preview can be launched on the host. Flatpak's private /tmp is
        # invisible there and may be too small for a large AppImage update.
        self.download_folder = os.path.join(GLib.get_user_cache_dir(), APP_NAME, 'downloads')
        self.embedded = embedded
        self._cancelled = Event()
        self._download_path = None

    def cleanup(self):
        if self._download_path:
            self._download_path.unlink(missing_ok=True)
            atexit.unregister(self._download_path.unlink)
            self._download_path = None
        self._cancelled.clear()

    def cancel_download(self):
        # Closing the response from GTK can block it on an in-progress read.
        self._cancelled.set()

    def _check_cancelled(self):
        if self._cancelled.is_set():
            raise DownloadInterruptedException()

    def _save_download(self, chunks, total_size, status_update_cb):
        self._check_cancelled()
        os.makedirs(self.download_folder, mode=0o700, exist_ok=True)
        downloaded = 0
        last_percent = 0
        file = tempfile.NamedTemporaryFile(dir=self.download_folder, suffix='.appimage', delete=False)
        self._download_path = Path(file.name)
        # A cancelled preview can still be waiting for network data when
        # the GUI exits, before the download thread gets to clean up.
        atexit.register(self._download_path.unlink, missing_ok=True)
        try:
            with file:
                for chunk in chunks:
                    self._check_cancelled()
                    file.write(chunk)
                    downloaded += len(chunk)
                    if total_size:
                        percent = downloaded * 100 // total_size
                        if last_percent < percent < 100:
                            status_update_cb(downloaded / total_size)
                            self._check_cancelled()
                            last_percent = percent

            self._check_cancelled()
            if not downloaded or (total_size is not None and downloaded != total_size):
                raise OSError(_('Incomplete download'))
            status_update_cb(1.0)
            self._check_cancelled()
            return file.name
        except Exception:
            self.cleanup()
            raise

    def _download_url(self, url, status_update_cb):
        status_update_cb(0.0)
        self._check_cancelled()
        try:
            with requests.get(url, stream=True, timeout=self.REQUEST_TIMEOUT,
                              headers={'Accept-Encoding': 'identity'}) as response:
                self._check_cancelled()
                response.raise_for_status()
                if response.status_code != 200:
                    raise requests.HTTPError(_('Unexpected HTTP status: %s') % response.status_code)

                # iter_content decodes compressed responses, so their wire size
                # cannot be used to measure the number of bytes saved.
                length = response.headers.get('Content-Length')
                size = None
                if length and response.headers.get('Content-Encoding', 'identity') == 'identity':
                    size = int(length)
                path = self._save_download(response.iter_content(self.CHUNK_SIZE), size, status_update_cb)
                return path, response.headers.get('ETag', '')
        except requests.RequestException:
            self._check_cancelled()
            raise

    @abstractmethod
    def is_update_available(self) -> 'bool | None':
        pass

    @abstractmethod
    def download(self, status_update_cb: Callable[[float], None]) -> tuple[str, str]:
        pass

    @abstractmethod
    def load_form_rows(self) -> list:
        pass

    @abstractmethod
    def get_config_from_form(self) -> dict:
        pass

    def get_config(self):
        return Config.get_app_update_config(self.el)
    
    def validate_config(self, config: dict):
        """Validates the configuration or raises an exception"""
        pass
    
    def migrate_v2(self):
        pass
