import sys
import os
import logging
import json
import traceback
from contextlib import redirect_stdout
from .lib.constants import APP_ID
from gi.repository import Gio # noqa
from .BackgroudUpdatesFetcher import BackgroudUpdatesFetcher
from .lib.constants import FETCH_UPDATES_ARG
from .lib.utils import make_option
from .providers.providers_list import appimage_provider
from .providers.AppImageProvider import AppImageUpdateLogic, TrashUnavailable
from .lib.ini_config import Config
from .models.UpdateManagerChecker import UpdateManagerChecker
from .models.UpdateManager import UpdateManager

class Cli():
    options = [
        make_option('integrate', description='Integrate an AppImage file'),
        make_option('update', description='Update an AppImage file'),
        make_option('remove', description='Trashes an AppImage in the default folder, its .desktop file and icons'),
        make_option('remove-all', description='Deletes all integrated AppImages in the default folder'),
        make_option('list-installed', description='List integrated apps'),
        make_option('list-updates', description='List available updates'),
        make_option('list-update-managers', description='List available update managers'),
        make_option('set-update-url', description='(DEPRECATED, use set-update-source instead) Set a custom update url'),
        make_option('set-update-source', description='Set a custom update source'),
        make_option(FETCH_UPDATES_ARG, description='Fetch updates in the background and sends a desktop notification, used on system startup'),
    ]

    @staticmethod
    def ask(message: str, options: list) -> str:
        _input = None

        message = message.strip() + ' '

        while not _input in options:
            _input = input(message)

        return _input

    @staticmethod
    def from_options(argv):
        if len(argv) < 2:
            return -1

        opt = Cli._get_invoked_option(argv)

        if opt:
            name = str(opt.long_name).replace('-', '_')
            getattr(Cli, name)(argv)
            sys.exit(0)


        if '--help' in argv:
            table = [[f'--{o.long_name}', o.description] for o in Cli.options]
            text = f'Usage: flatpak run {APP_ID} [OPTION...]'
            text += f'\nFor a better user experience, please set `alias appshelf=\'flatpak run {APP_ID}\'` in your .bashrc file'
            Cli._print_help_if_requested(argv, table, text)

        return -1

    @staticmethod
    def fetch_updates(argv):
        BackgroudUpdatesFetcher.fetch()

    @staticmethod
    def update(argv):
        Cli._print_help_if_requested(argv, [
            ['--yes | -y', 'Skips any interactive question'],
            ['--force', 'Allows updates for running apps and skips the availability check for a single file'],
            ['--all', 'Updates all AppImages'],
        ], text='Usage: --update <file_path>')

        assume_yes = ('-y' in argv) or ('--yes' in argv)
        update_all = ('--all' in argv)
        force = ('--force' in argv)

        if update_all:
            updates, failed = Cli._available_updates()
            Cli._print_updates(updates, failed)
            if updates and not assume_yes:
                ans = Cli.ask('\nDo you really want to update all AppImages? (y/N)', ['y', 'Y', 'n', 'N'])
                if ans.lower() != 'y':
                    sys.exit(0)
        else:
            g_file = Cli._get_file_from_args(argv)
            el = Cli._get_list_element_from_gfile(g_file)
            try:
                manager = UpdateManagerChecker.check_url_for_app(el)
            except Exception as error:
                print(f'Could not check {el.file_path}: {error}', file=sys.stderr)
                sys.exit(1)
            if not manager:
                print('No update method was found for this AppImage', file=sys.stderr)
                sys.exit(1)
            updates = [manager]
            failed = False

        for manager in updates:
            el = manager.el
            try:
                if not force and appimage_provider.is_app_running(el):
                    print(f'{el.file_path} was skipped because the application is running. Use --force to override.')
                    continue

                if not update_all and not force:
                    available = manager.is_update_available()
                    if available is None:
                        print(f'No matching release file found for {el.file_path}', file=sys.stderr)
                        failed = True
                        continue
                    if not available:
                        print(f'No updates available for {el.file_path}')
                        continue

                if not update_all and not assume_yes:
                    ans = Cli.ask('Do you really want to update this AppImage? (y/N)', ['y', 'Y', 'n', 'N'])
                    if ans.lower() != 'y':
                        sys.exit(0)

                print(f'Downloading update from: {manager.name}')
                result = appimage_provider.update_from_url(
                    manager, el, lambda s: print(f'\rStatus: {s:.0%}', end='', flush=True)
                )
                if result is None:
                    print(f'\nUpdate cancelled for {el.file_path}', file=sys.stderr)
                    failed = True
                else:
                    print(f'\n{el.file_path} updated successfully')
            except Exception as error:
                failed = True
                print(f'\nCould not update {el.file_path}: {getattr(error, "message", str(error))}', file=sys.stderr)

        if failed:
            sys.exit(1)

    @staticmethod
    def remove(argv):
        Cli._print_help_if_requested(argv, [
            ['Usage: --remove <file_path>'],
            ['--delete', 'Deletes the AppImage file from disk, instead of trashing it'],
            ['--yes | -y', 'Skips any interactive question'],
        ])

        g_file = Cli._get_file_from_args(argv)
        force = ('--delete' in argv)
        assume_yes = ('-y' in argv) or ('--yes' in argv)
        el = Cli._get_list_element_from_gfile(g_file)
        if el.external_folder:
            print(f'Cannot remove {el.file_path} outside the default AppImage folder', file=sys.stderr)
            sys.exit(1)

        if not appimage_provider.is_installed(el):
            print('This AppImage is not integrated')
            sys.exit(1)

        q = ('Permanently delete this AppImage? This cannot be undone.' if force
             else 'Move this AppImage to the trash?')

        ans = 'n'
        if not assume_yes:
            ans = Cli.ask(f'{q} (y/N)', ['y', 'Y', 'n', 'N'])

        if ans.lower() == 'y' or assume_yes:
            try:
                appimage_provider.uninstall(el, force_delete=force)
            except TrashUnavailable as error:
                print(f'{el.file_path}: {error} Use --delete to permanently delete it instead.', file=sys.stderr)
                sys.exit(1)
            except OSError as error:
                print(f'Could not remove {el.file_path}: {error}', file=sys.stderr)
                sys.exit(1)
            print(f'{el.file_path} was removed successfully')

    @staticmethod
    def remove_all(argv):
        Cli._print_help_if_requested(argv, [
            ['Usage: --remove-all'],
            ['--yes | -y', 'Skips any interactive question'],
        ])

        assume_yes = ('-y' in argv) or ('--yes' in argv)
        apps = appimage_provider.list_installed()

        q = 'Do you really want to permanently delete all integrated AppImages in the default folder?'

        ans = 'n'
        if not assume_yes:
            ans = Cli.ask(f'{q} (y/N)', ['y', 'Y', 'n', 'N'])

        if ans.lower() == 'y' or assume_yes:
            for el in apps:
                if not el.external_folder and appimage_provider.is_installed(el):
                    print(f'Removing {el.file_path}')
                    appimage_provider.uninstall(el, force_delete=True)

    @staticmethod
    def set_update_source(argv):
        if '--unset' in argv and '--help' not in argv:
            g_file = Cli._get_file_from_args(argv)
            el = appimage_provider.create_list_element_from_file(g_file)
            Config.delete_app_update_config(el)
            sys.exit(0)

        models = {model.name: model for model in UpdateManagerChecker.get_models()}
        manager_name = Cli._get_arg_value(argv, '--manager')
        selected_model = models.get(manager_name)

        if not selected_model:
            Cli._print_help_if_requested(argv, [
                ['--manager <manager>', 'Choose an update manager from ' + ', '.join(models)],
                ['--unset', 'Remove a custom update source'],
            ], text='Usage: --set-update-source <file_path> --manager <manager> [...OPTIONS]')

            print('Error: "%s" is not a valid update manager' % manager_name)
            sys.exit(1)

        manager: UpdateManager = selected_model(el=None)
        manager_config_template = manager.get_config_from_form()

        Cli._print_help_if_requested(argv, [
            [f'--manager {manager_name}'],
            *[[f'OPTION {k}=<value>'] for k in manager_config_template.keys()]
        ], text='Usage: --set-update-source <file_path> --manager <manager> [...OPTIONS]')

        g_file = Cli._get_file_from_args(argv)
        el = appimage_provider.create_list_element_from_file(g_file)
        manager: UpdateManager = selected_model(el=el, embedded=None) # type: ignore

        update_options = Cli._get_key_pairs(argv)

        if set(manager_config_template.keys()) != set(update_options.keys()):
            print('Missing or invalid update configuration, required keys: ' + ', '.join(manager_config_template.keys()))
            sys.exit(1)

        boolean_vals = ['0', '1', 'false', 'true']
        for k, v in manager_config_template.items():
            if type(v) == bool:
                if update_options[k] not in boolean_vals:
                    print(f'{k} is not a boolean value, allowed values: ' + '/'.join(boolean_vals))
                    sys.exit(1)

                update_options[k] = (update_options[k] in ['1', 'true'])

        try:
            manager.validate_config(update_options)
        except ValueError as error:
            print(str(error), file=sys.stderr)
            sys.exit(1)

        Config.set_app_update_config(el, manager, update_options)

        sys.exit(0)

    @staticmethod
    def integrate(argv):
        Cli._print_help_if_requested(argv, [
            ['--keep-both', 'If a name conflict occurs, keeps both files (default behaviour)'],
            ['--replace', 'If a name conflict occurs, replaces the old file with the one that you are currently integrating'],
            ['--yes | -y', 'Skips any interactive question and integrates the file'],
            ['--update-url <url>', 'Set a custom URL for updates'],
        ], text='Usage: --integrate <file_path>')

        g_file = Cli._get_file_from_args(argv)

        list_element = appimage_provider.create_list_element_from_file(g_file)
        if appimage_provider.is_installed(list_element):
            print('This AppImage is already integrated')
            sys.exit(0)

        appimage_provider.refresh_data(list_element)
        apps = appimage_provider.list_installed()
        matches = [a for a in apps if a.name == list_element.name]
        if not matches:
            # Older CLI installs added a version suffix even on first integration.
            matches = [a for a in apps if a.desktop_entry and
                       a.desktop_entry.get('X-AppImage-Name', '') == list_element.name]
        replace = '--replace' in argv

        if '--yes' not in argv and '-y' not in argv:
            manager = UpdateManagerChecker.check_url_for_app(el=list_element)
            info_table = [
                ['Name', list_element.name,],
                ['Version', list_element.version or 'Not specified',],
                ['Description', list_element.description or 'None',],
                ['Update Source', 'None' if not manager else manager.name],
            ]

            Cli._print_table(info_table)
            ans = Cli.ask(f'\nDo you really want to integrate this AppImage? (y/N) ', ['y', 'Y', 'n', 'N'])

            if ans.lower() != 'y':
                sys.exit(0)

            if matches and not replace and '--keep-both' not in argv:
                ans = Cli.ask('\nAnother version of this app is already integrated.\nHow do you want to proceed? ((K)eep both/(R)eplace): ',
                              ['k', 'r', 'K', 'R'])
                replace = ans.lower() == 'r'

        if matches and replace:
            targets = [app for app in matches if not app.external_folder]
            if len(targets) != 1:
                print('Replacement requires exactly one matching AppImage in the default folder', file=sys.stderr)
                sys.exit(1)
            list_element.update_logic = AppImageUpdateLogic.REPLACE
            list_element.updating_from = targets[0]
        elif matches:
            list_element.update_logic = AppImageUpdateLogic.KEEP

        appimage_provider.install_file(list_element)
        print(f'{list_element.file_path} was integrated successfully')

    @staticmethod
    def list_installed(argv):
        Cli._print_help_if_requested(argv, [
            ['--json', 'Prints a versioned, machine-readable JSON document'],
        ])

        apps = appimage_provider.list_installed()
        json_output = '--json' in argv

        table = []
        for a in apps:
            if json_output:
                with redirect_stdout(sys.stderr):
                    manager = UpdateManagerChecker.check_url_for_app(a)

                table.append(Cli._make_app_json(a, manager))
                continue

            manager: UpdateManager | None = UpdateManagerChecker.check_url_for_app(a)
            update_mng = 'UpdatesNotAvailable'
            if manager:
                update_mng = manager.name

                if manager.embedded:
                    update_mng += '|embedded'

            update_mng = f'[{update_mng}]'

            v = a.version or 'Not specified'
            table.append([a.name, f'[{v}]', update_mng, a.file_path])

        if json_output:
            print(json.dumps({
                'schema_version': 1,
                'installed': table,
            }, ensure_ascii=False))
            return

        Cli._print_table(table)

    @staticmethod
    def list_updates(argv):
        Cli._print_help_if_requested(argv, [
            ['--json', 'Prints a versioned, machine-readable JSON document'],
        ])

        if '--json' in argv:
            with redirect_stdout(sys.stderr):
                updates, _ = Cli._available_updates()
                rows = [Cli._make_app_json(manager.el, manager) for manager in updates]
            print(json.dumps({
                'schema_version': 1,
                'updates': rows,
            }, ensure_ascii=False))
        else:
            Cli._print_updates(*Cli._available_updates())

    @staticmethod
    def _available_updates() -> tuple[list[UpdateManager], bool]:
        updates = []
        failed = False
        for el in appimage_provider.list_installed():
            try:
                manager = UpdateManagerChecker.check_url_for_app(el)
                if not manager:
                    continue
                available = manager.is_update_available()
                if available is None:
                    failed = True
                    print(f'No matching release file found for {el.file_path}', file=sys.stderr)
                elif available:
                    updates.append(manager)
            except Exception as error:
                failed = True
                print(f'Could not check {el.file_path}: {error}', file=sys.stderr)
        return updates, failed

    @staticmethod
    def _print_updates(updates, failed):
        if not updates and not failed:
            print('No updates available')
            return

        table = []
        for manager in updates:
            source = manager.name + ('|embedded' if manager.embedded else '')
            table.append([manager.el.name, f'[Update available, {source}]', manager.el.file_path])
        Cli._print_table(table)

    @staticmethod
    def _make_app_json(el, manager):
        try:
            with redirect_stdout(sys.stderr):
                running = appimage_provider.is_app_running(el)
        except Exception:
            running = None
            logging.error(traceback.format_exc())

        desktop_file_path = getattr(el, 'desktop_file_path', None)
        return {
            'name': el.name,
            'path': el.file_path,
            'desktop_id': os.path.basename(desktop_file_path) if desktop_file_path else None,
            'current_version': getattr(el, 'version', None),
            'available_version': None,
            'download_size': None,
            'manager': manager.name if manager else None,
            'embedded_source': bool(manager and manager.embedded),
            'running': running,
        }

    @staticmethod
    def list_update_managers(argv):
        models = UpdateManagerChecker.get_models()
        table = []

        for m in models:
            table.append([m.label, m.name])

        Cli._print_table(table)

    @staticmethod
    def _get_key_pairs(argv: list[str]) -> dict:
        result = {}
        for pair in argv:
            if '=' in pair:
                key, value = pair.split('=', 1)
                result[key] = value

        return result

    @staticmethod
    def _get_arg_value(argv: list[str], arg_name: str):
        if not arg_name in argv:
            return None

        i = argv.index(arg_name)

        if len(argv) < (i + 2):
            print(f'Error: {arg_name} requires a value')
            sys.exit(1)

        val = argv[i + 1]
        return val

    @staticmethod
    def _print_table(table):
        if (not table):
            return

        longst_row = 0

        for r in table:
            if len(r) > longst_row:
                longst_row = len(r)

        
        for r in table:
            if len(r) < longst_row:
                while len(r) < longst_row:
                    r.append('')

        longest_cols = [
            (max([len(str(row[i])) for row in table]) + 3)
            for i in range(len(table[0]))
        ]

        row_format = "".join(["{:<" + str(longest_col) + "}" for longest_col in longest_cols])
        for row in table:
            print(row_format.format(*row))

    @staticmethod
    def _get_invoked_option(argv):
        for opt in Cli.options:
            long_name = str(opt.long_name)
            if f'--{long_name}' == argv[1]:
                return opt

        return None

    @staticmethod
    def _print_help_if_requested(argv, help: list, text=''):
        if '--help' in argv:
            opt = Cli._get_invoked_option(argv)
            if opt:
                print(str(opt.description))

            if text:
                print(text)

            Cli._print_table(help)
            print('\nUpstream Gear Lever documentation at https://gearlever.mijorus.it')
            sys.exit(0)

    @staticmethod
    def _get_file_from_args(args):
        for a in args:
            if not a.startswith('-'):
                g_file = Gio.File.new_for_path(a)

                if os.path.exists(g_file.get_path()) \
                    and os.path.isfile(g_file.get_path()) \
                    and appimage_provider.can_install_file(g_file):
                    return g_file

        print('Error: please specify a valid AppImage file')
        sys.exit(1)

    @staticmethod
    def _get_list_element_from_gfile(g_file: Gio.File):
        el = None

        for a in appimage_provider.list_installed():
            if a.file_path == g_file.get_path():
                el = a
                break

        if not el:
            print('Error: AppImage not integrated')
            sys.exit(1)
    
        return el
