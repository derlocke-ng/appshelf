import logging
import subprocess
from .lib.terminal import sandbox_sh
from .lib.constants import UPDATES_AVAILABLE_LABEL, ONE_UPDATE_AVAILABLE_LABEL
from .providers.AppImageProvider import AppImageProvider
from .models.UpdateManagerChecker import UpdateManagerChecker

class BackgroudUpdatesFetcher():
    @staticmethod
    def fetch():
        logging.info('Fetching updates in the background')

        provider = AppImageProvider()
        installed = provider.list_installed()
        updates_available = 0

        for el in installed:
            try:
                manager = UpdateManagerChecker.check_url_for_app(el)
                if manager and manager.is_update_available():
                    updates_available += 1
            except Exception:
                logging.exception('Could not check for updates to %s', el.name)

        if updates_available:
            content = ''
            if updates_available == 1:
                content = ONE_UPDATE_AVAILABLE_LABEL
            else:
                content = UPDATES_AVAILABLE_LABEL.replace('{n}', str(updates_available))

            expire_time = 1000 * 60 * 10
            open_label = _('Open') + ' AppShelf'
            try:
                result = sandbox_sh(
                    ['notify-send', content, f'--action=open={open_label}', f'--expire-time={expire_time}'],
                    error_quiet=True,
                )
            except (OSError, subprocess.SubprocessError) as error:
                logging.warning('Could not send update notification: %s', error)
                print(content)
                return
            if result in ('open', '0', '1'):
                sandbox_sh(['appshelf'])
        else:
            logging.warn('No available updates found')
